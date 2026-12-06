"""Turning a resume version into deliverables: a compiled PDF, an Overleaf
project archive, or the XML itself. Each is saved to the output filesystem and
uploaded to S3-compatible storage.
"""

from __future__ import annotations

import io
import shutil
import tempfile
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fs.copy import copy_fs
from fs.osfs import OSFS

from resume_platform import latex_renderer
from resume_platform.infrastructure.filesystem import get_output_fs
from resume_platform.infrastructure.s3_utils import upload_bytes_to_s3
from resume_platform.latex_compile import compile_tex_remote
from resume_platform.page_preview import parse_margins, render_pages
from resume_platform.paths import LATEX_ASSET_DIRS, LATEX_ASSET_FILES, template_dir
from resume_platform.resume import document, repository

OUTPUT_URI_PREFIX = "data://resumes/output/"
MAIN_TEX = "main.tex"
ExportFormat = Literal["pdf", "overleaf", "xml"]


@dataclass(frozen=True)
class Artifact:
    filename: str
    content: bytes
    uri: str
    latex_assets_uri: str
    warnings: list[str]


@dataclass(frozen=True)
class Rendered:
    latex: str
    template: str
    #: content the template does not print
    warnings: list[str]


def render(version_name: str) -> Rendered:
    """A stored version as a LaTeX document."""
    model = repository.load_model(version_name)
    result = latex_renderer.render(model)
    return Rendered(result.latex, model.layout.template, result.warnings)


def _timestamp() -> str:
    return time.strftime("%Y%m%d_%H%M%S")


def stage_latex_project(
    latex: str, directory: Path, template: str, tex_name: str = MAIN_TEX
) -> Path:
    """Write ``latex`` plus the class file and fonts it needs into ``directory``."""
    assets = template_dir(template)
    tex_path = directory / tex_name
    tex_path.write_text(latex, encoding="utf-8")
    for name in LATEX_ASSET_FILES:
        if (assets / name).exists():
            shutil.copy(assets / name, directory / name)
    for name in LATEX_ASSET_DIRS:
        if (assets / name).is_dir():
            shutil.copytree(assets / name, directory / name)
    return tex_path


def _export_directory(source: Path, name: str) -> str:
    """Copy a local directory into the output filesystem; return its URI."""
    output_fs = get_output_fs()
    if output_fs.exists(name):
        output_fs.removetree(name)
    target = output_fs.makedir(name, recreate=True)
    try:
        with OSFS(str(source)) as source_fs:
            copy_fs(source_fs, target)
    finally:
        target.close()
    return OUTPUT_URI_PREFIX + name


def _zip_directory(directory: Path) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(directory.rglob("*")):
            if path.is_file():
                archive.write(path, arcname=path.relative_to(directory).as_posix())
    return buffer.getvalue()


def _compile(rendered: Rendered, directory: Path) -> bytes:
    """Compile in ``directory``; leave only the sources behind."""
    tex_path = stage_latex_project(rendered.latex, directory, rendered.template)
    pdf_path = Path(compile_tex_remote(tex_path))
    pdf_bytes = pdf_path.read_bytes()
    pdf_path.unlink(missing_ok=True)
    return pdf_bytes


def build_preview(version_name: str) -> tuple[int, list[bytes], list[str]]:
    """Compile a version and rasterise it with page boundaries marked.

    Returns ``(total pages, PNGs, warnings)``. Nothing is saved or uploaded.
    """
    rendered = render(version_name)
    margins = parse_margins(rendered.latex)
    with tempfile.TemporaryDirectory() as tmp:
        total, images = render_pages(_compile(rendered, Path(tmp)), margins)
    return total, images, rendered.warnings


def build_pdf(version_name: str) -> Artifact:
    """Render and compile a version; save PDF + LaTeX sources to output storage."""
    version_name = repository.validate_version_name(version_name)
    rendered = render(version_name)
    stem = f"{version_name}_{_timestamp()}"
    filename = f"{stem}.pdf"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        pdf_bytes = _compile(rendered, tmp_path)
        assets_uri = _export_directory(tmp_path, f"{stem}_latex")

    get_output_fs().writebytes(filename, pdf_bytes)
    return Artifact(
        filename, pdf_bytes, OUTPUT_URI_PREFIX + filename, assets_uri, rendered.warnings
    )


def build_overleaf_package(version_name: str) -> Artifact:
    """Render a version to an uncompiled LaTeX project zipped for Overleaf."""
    version_name = repository.validate_version_name(version_name)
    rendered = render(version_name)
    stem = f"{version_name}_{_timestamp()}"
    filename = f"{stem}_overleaf.zip"

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        stage_latex_project(rendered.latex, tmp_path, rendered.template)
        zip_bytes = _zip_directory(tmp_path)
        assets_uri = _export_directory(tmp_path, f"{stem}_latex")

    get_output_fs().writebytes(filename, zip_bytes)
    return Artifact(
        filename, zip_bytes, OUTPUT_URI_PREFIX + filename, assets_uri, rendered.warnings
    )


def _published(artifact: Artifact, public_url: str) -> dict[str, Any]:
    return {
        "public_url": public_url,
        "filename": artifact.filename,
        "output_path": artifact.uri,
        "latex_assets_dir": artifact.latex_assets_uri,
        "warnings": artifact.warnings,
    }


def publish_pdf(version_name: str) -> dict[str, Any]:
    artifact = build_pdf(version_name)
    public_url, _ = upload_bytes_to_s3(
        artifact.content, artifact.filename, "application/pdf", "resume PDF"
    )
    return _published(artifact, public_url)


def publish_overleaf(version_name: str) -> dict[str, Any]:
    artifact = build_overleaf_package(version_name)
    public_url, _ = upload_bytes_to_s3(
        artifact.content,
        artifact.filename,
        "application/zip",
        "resume Overleaf package",
    )
    return {
        "overleaf_url": f"https://www.overleaf.com/docs?snip_uri={quote(public_url, safe='')}",
        **_published(artifact, public_url),
    }


def publish_xml(version_name: str) -> dict[str, Any]:
    """Upload the stored document without ``meta``: the link is public, and
    meta holds the job description, contacts and notes."""
    version_name = repository.validate_version_name(version_name)
    root = repository.load_document(version_name)
    for meta in root.findall("meta"):
        root.remove(meta)
    data = document.serialize(root, declaration=True).encode("utf-8")
    filename = f"{version_name}_{_timestamp()}.xml"
    get_output_fs().writebytes(filename, data)
    public_url, _ = upload_bytes_to_s3(data, filename, "application/xml", "resume XML")
    return {
        "public_url": public_url,
        "filename": filename,
        "output_path": OUTPUT_URI_PREFIX + filename,
    }


def publish(version_name: str, format: ExportFormat) -> dict[str, Any]:
    """Build and upload a version in the requested format."""
    if format == "pdf":
        return publish_pdf(version_name)
    if format == "overleaf":
        return publish_overleaf(version_name)
    if format == "xml":
        return publish_xml(version_name)
    raise ValueError(
        f"Unknown export format '{format}'. Use 'pdf', 'overleaf' or 'xml'."
    )
