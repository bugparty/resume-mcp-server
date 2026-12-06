"""scripts/convert_latex_resumes.py imports legacy awesome-cv LaTeX resumes.

The samples in fixtures/latex_samples are anonymised single-file resumes.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

from resume_platform.paths import PROJECT_ROOT
from resume_platform.resume import document

SAMPLES = sorted((Path(__file__).parent / "fixtures" / "latex_samples").glob("*.tex"))


@pytest.fixture(scope="module")
def converter():
    path = PROJECT_ROOT / "scripts" / "convert_latex_resumes.py"
    spec = importlib.util.spec_from_file_location("convert_latex_resumes", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_samples_exist() -> None:
    assert len(SAMPLES) == 3


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.name)
def test_header_metadata_is_extracted(converter, sample: Path) -> None:
    data = converter.convert_resume(sample)
    assert data["source"] == sample.name
    metadata = data["metadata"]
    assert {"first_name", "last_name", "position"} <= set(metadata)
    assert all(isinstance(value, str) and value for value in metadata.values())


def test_latex_inline_markup_becomes_markdown(converter) -> None:
    assert converter.latex_inline_to_markdown(r"\textbf{Go} \& Rust") == "**Go** & Rust"


@pytest.mark.parametrize("sample", SAMPLES, ids=lambda p: p.name)
def test_samples_import_to_valid_xml(converter, sample: Path, tmp_path) -> None:
    assert converter.main([str(sample), "--output", str(tmp_path)]) == 0

    root = document.parse((tmp_path / f"{sample.stem}.xml").read_bytes())
    assert root.findtext("header/first_name")


def modules(tmp_path: Path, **bodies: str) -> Path:
    inputs = "".join(f"\\input{{{name}}}\n" for name in bodies)
    main = tmp_path / "cv.tex"
    main.write_text(f"\\name{{A}}{{B}}\n{inputs}", encoding="utf-8")
    for name, body in bodies.items():
        (tmp_path / f"{name}.tex").write_text(body, encoding="utf-8")
    return main


def entries(period: str) -> str:
    return (
        "\\cvsection{Work}\n\\begin{cventries}\n"
        f"\\cventry{{Engineer}}{{Acme}}{{SF}}{{{period}}}"
        "{\\begin{cvitems}\\item {Did \\textbf{it}}\\end{cvitems}}\n"
        "\\end{cventries}\n"
    )


def test_modules_named_after_a_section_get_that_type(converter, tmp_path) -> None:
    main = modules(tmp_path, experience=entries("2020 - 2021"), side=entries("2019"))

    assert converter.main([str(main), "--output", str(tmp_path / "out")]) == 0

    root = document.parse((tmp_path / "out" / "cv.xml").read_bytes())
    assert root.findtext("experience/entry/company") == "Acme"
    assert root.findtext("entries[@id='side']/entry/organization") == "Acme"
    assert root.find("experience/entry/bullet/b").text == "it"


def test_unreadable_source_writes_nothing(converter, tmp_path, capsys) -> None:
    main = modules(tmp_path, experience=entries("Summer 2021"))

    assert converter.main([str(main), "--output", str(tmp_path / "out")]) == 1

    assert "Summer 2021" in capsys.readouterr().out
    assert not (tmp_path / "out" / "cv.xml").exists()


def test_existing_resume_is_not_overwritten(converter, tmp_path, capsys) -> None:
    main = modules(tmp_path, experience=entries("2020 - 2021"))
    (tmp_path / "cv.xml").write_text("mine", encoding="utf-8")

    assert converter.main([str(main), "--output", str(tmp_path)]) == 1

    assert "already exists" in capsys.readouterr().out
    assert (tmp_path / "cv.xml").read_text(encoding="utf-8") == "mine"


@pytest.mark.parametrize("escape", ["../secret", "{root}/secret", "sub/../../secret"])
def test_modules_outside_the_resume_directory_are_refused(
    converter, tmp_path, capsys, escape
) -> None:
    (tmp_path / "secret.tex").write_text(
        r"\cvsection{S}\begin{cvparagraph}PRIVATE\end{cvparagraph}", encoding="utf-8"
    )
    project = tmp_path / "project"
    (project / "sub").mkdir(parents=True)
    main_tex = project / "mine.tex"
    main_tex.write_text(
        "\\name{A}{B}\n\\input{" + escape.format(root=tmp_path) + "}\n",
        encoding="utf-8",
    )
    good = SAMPLES[0]
    output = tmp_path / "out"

    assert converter.main([str(main_tex), str(good), "--output", str(output)]) == 1

    assert "outside" in capsys.readouterr().out
    assert not (output / "mine.xml").exists()
    assert (output / f"{good.stem}.xml").exists()
