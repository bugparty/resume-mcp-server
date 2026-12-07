"""PDF / Overleaf export. Only the network edges (LaTeX compile service, S3)
are faked; rendering, asset staging and output storage are real."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path
from urllib.parse import quote

import boto3
import pytest
import requests

from resume_platform import latex_compile, latex_renderer, publishing
from resume_platform.infrastructure.filesystem import get_output_fs
from resume_platform.resume import document, repository

FAKE_PDF = b"%PDF-1.4\n% fake\n"


class FakeS3:
    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, Bucket, Key, Body, ContentType=None):  # noqa: N803
        self.objects[(Bucket, Key)] = Body

    def head_object(self, Bucket, Key):  # noqa: N803
        assert (Bucket, Key) in self.objects, "checked before upload"
        return {}


@pytest.fixture
def s3(monkeypatch) -> FakeS3:
    fake = FakeS3()
    monkeypatch.setenv("RESUME_S3_BUCKET_NAME", "bucket")
    monkeypatch.setenv("RESUME_S3_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("RESUME_S3_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("RESUME_S3_KEY_PREFIX", "resumes")
    monkeypatch.setenv("RESUME_S3_PUBLIC_BASE_URL", "https://cdn.example.com/base")
    monkeypatch.setattr(boto3, "client", lambda *a, **k: fake)
    return fake


@pytest.fixture
def frozen_time(monkeypatch) -> str:
    monkeypatch.setattr(publishing, "_timestamp", lambda: "20250101_120000")
    return "20250101_120000"


@pytest.fixture
def compile_calls(monkeypatch) -> list[set[str]]:
    """Fake the remote compiler; record which files it was sent."""
    calls: list[set[str]] = []

    def fake_compile(tex_path: Path) -> Path:
        calls.append(
            {
                p.relative_to(tex_path.parent).as_posix()
                for p in tex_path.parent.rglob("*")
            }
        )
        pdf = tex_path.with_suffix(".pdf")
        pdf.write_bytes(FAKE_PDF)
        return pdf

    monkeypatch.setattr(publishing, "compile_tex_remote", fake_compile)
    return calls


def test_publish_pdf(s3, frozen_time, compile_calls) -> None:
    result = publishing.publish_pdf("resume")

    filename = f"resume_{frozen_time}.pdf"
    assert result == {
        "public_url": f"https://cdn.example.com/base/resumes/{filename}",
        "filename": filename,
        "output_path": f"data://resumes/output/{filename}",
        "latex_assets_dir": f"data://resumes/output/resume_{frozen_time}_latex",
        "warnings": [],
    }
    assert s3.objects[("bucket", f"resumes/{filename}")] == FAKE_PDF

    output_fs = get_output_fs()
    assert output_fs.readbytes(filename) == FAKE_PDF
    assets = f"resume_{frozen_time}_latex"
    assert output_fs.exists(f"{assets}/main.tex")
    assert output_fs.exists(f"{assets}/awesome-cv.cls")
    assert not output_fs.exists(f"{assets}/main.pdf")

    [sent] = compile_calls
    assert {"main.tex", "awesome-cv.cls"} <= sent
    assert any(name.startswith("fonts/") for name in sent)


def test_publish_overleaf(s3, frozen_time) -> None:
    result = publishing.publish_overleaf("resume")

    filename = f"resume_{frozen_time}_overleaf.zip"
    public_url = f"https://cdn.example.com/base/resumes/{filename}"
    assert result == {
        "overleaf_url": f"https://www.overleaf.com/docs?snip_uri={quote(public_url, safe='')}",
        "public_url": public_url,
        "filename": filename,
        "output_path": f"data://resumes/output/{filename}",
        "latex_assets_dir": f"data://resumes/output/resume_{frozen_time}_latex",
        "warnings": [],
    }
    zip_bytes = s3.objects[("bucket", f"resumes/{filename}")]
    assert zip_bytes == get_output_fs().readbytes(filename)

    with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
        names = archive.namelist()
        assert "awesome-cv.cls" in names
        assert any(name.startswith("fonts/") for name in names)
        rendered = latex_renderer.render(repository.load_model("resume")).latex
        assert archive.read("main.tex").decode() == rendered


def add_unprinted_content() -> None:
    root = repository.load_document("resume")
    entry = root.find("experience/entry")
    url = document.parse_fragment("<url>https://x.test</url>")[0]
    entry.find("start").addprevious(url)
    meta = document.parse_fragment(
        "<meta><company>Secret Corp</company><jd>Secret JD</jd></meta>"
    )[0]
    root.insert(0, meta)
    repository.save_document("resume", root)


def test_exports_report_what_the_template_does_not_print(
    s3, frozen_time, compile_calls
) -> None:
    add_unprinted_content()
    expected = ["awesome-cv does not print experience/url"]
    assert publishing.publish("resume", "pdf")["warnings"] == expected
    assert publishing.publish("resume", "overleaf")["warnings"] == expected


def test_export_xml_omits_meta(s3, frozen_time) -> None:
    add_unprinted_content()
    result = publishing.publish("resume", "xml")

    filename = f"resume_{frozen_time}.xml"
    assert result == {
        "public_url": f"https://cdn.example.com/base/resumes/{filename}",
        "filename": filename,
        "output_path": f"data://resumes/output/{filename}",
    }
    uploaded = s3.objects[("bucket", f"resumes/{filename}")]
    assert uploaded == get_output_fs().readbytes(filename)
    assert b"Secret" not in uploaded
    root = document.parse(uploaded)
    assert root.find("meta") is None
    assert root.findtext("experience/entry/url") == "https://x.test"


def test_publish_unknown_format() -> None:
    with pytest.raises(ValueError, match="xml"):
        publishing.publish("resume", "docx")


def test_publish_unknown_version_fails_before_any_upload(s3) -> None:
    with pytest.raises(FileNotFoundError):
        publishing.publish_overleaf("missing")
    assert s3.objects == {}


# --- compile_tex_remote ---------------------------------------------------------


class _Response:
    def __init__(self, content: bytes, status: int = 200) -> None:
        self.content = content
        self.status_code = status
        self.text = content.decode(errors="replace")

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.HTTPError(f"{self.status_code} error", response=self)


def test_compile_tex_remote_uploads_project_and_writes_pdf(tmp_path, monkeypatch):
    tex = publishing.stage_latex_project(
        r"\documentclass{article}", tmp_path, "awesome-cv"
    )
    captured = {}

    def fake_post(url, files, data, timeout):
        captured.update(url=url, names={name for _, (name, _) in files}, data=data)
        return _Response(FAKE_PDF)

    monkeypatch.setattr(requests, "post", fake_post)
    pdf = latex_compile.compile_tex_remote(tex, api_base_url="https://latex.test/")

    assert pdf.read_bytes() == FAKE_PDF
    assert captured["url"] == "https://latex.test/v1/compile"
    assert captured["data"] == {"main": "main.tex"}
    assert "main.tex" in captured["names"] and "awesome-cv.cls" in captured["names"]


def test_compile_tex_remote_wraps_http_errors(tmp_path, monkeypatch):
    tex = publishing.stage_latex_project("x", tmp_path, "awesome-cv")
    monkeypatch.setattr(requests, "post", lambda *a, **k: _Response(b"bad tex", 422))
    with pytest.raises(RuntimeError, match="Remote compilation failed"):
        latex_compile.compile_tex_remote(tex, api_base_url="https://latex.test")


def test_section_title_stays_with_its_first_entry() -> None:
    # The layout itself is only visible in a compiled PDF; this guards the
    # pieces that keep a title from being stranded at the foot of a page.
    from resume_platform.paths import template_dir

    cls = (template_dir("awesome-cv") / "awesome-cv.cls").read_text(encoding="utf-8")
    section = cls.split("\\newcommand{\\cvsection}[1]{", 1)[1].split("\n}\n", 1)[0]

    assert "\\RequirePackage{needspace}" in cls
    assert section.index("\\Needspace{\\acvSectionNeedSpace}") < section.index(
        "\\vspace"
    )


def test_template_colours_links_but_not_the_header() -> None:
    from resume_platform.paths import template_dir

    cls = (template_dir("awesome-cv") / "awesome-cv.cls").read_text(encoding="utf-8")

    assert "hidelinks" not in cls
    assert "colorlinks=true" in cls and "urlcolor=acvLinkColor" in cls
    header = cls.split("\\newcommand*{\\headersocialstyle}", 1)[1].split("\n", 1)[0]
    assert "\\hypersetup{urlcolor=text}" in header
