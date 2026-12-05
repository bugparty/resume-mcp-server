"""The template-neutral data model and template manifests."""

from __future__ import annotations

import pytest

from resume_platform import template_manifest
from resume_platform.paths import EXAMPLE_RESUME_PATH
from resume_platform.resume import document, model
from resume_platform.resume.model import PRESENT, Link, PartialDate, Styled, Text


@pytest.fixture(scope="module")
def example() -> model.Resume:
    return model.from_xml(document.parse(EXAMPLE_RESUME_PATH.read_bytes()))


def section(resume: model.Resume, section_id: str) -> model.Section:
    return next(s for s in resume.sections if s.id == section_id)


def test_sections_follow_the_order_list(example) -> None:
    assert tuple(s.id for s in example.sections) == example.layout.order
    assert example.layout.order[:3] == ("summary", "experience", "projects")
    assert section(example, "talks").hidden
    assert not section(example, "summary").hidden


def test_example_round_trips_into_model(example) -> None:
    job = section(example, "experience").records[0]
    assert (job.tag, job.id) == ("entry", "k7")
    assert job.fields["start"] == PartialDate(2020, 3, None)
    assert job.fields["end"] is PRESENT
    assert job.fields["location"] == "Remote"
    assert job.fields["position"] == (Text("Engineer — Infra"),)
    assert job.fields["company"] == (
        Link("https://acme.example.com", (Text("Acme (Labs)"),)),
    )
    assert job.lists["stack"] == ("Go", "Kubernetes")
    assert Styled("b", (Text("40%"),)) in job.bullets[0]


def test_other_section_shapes(example) -> None:
    skills = section(example, "skills")
    assert [g.kind for g in skills.groups][:3] == [
        "programming_languages",
        "frameworks",
        "cloud",
    ]
    assert skills.groups[2].label == "DevOps & Cloud"
    assert skills.groups[-1].category == "Domain"
    assert skills.groups[0].items[1] == (Styled("b", (Text("C++"),)),)

    english = section(example, "languages").records[0]
    assert (english.tag, english.id) == ("language", None)
    assert english.fields["name"] == "English"
    assert english.attrs["fluency"] == "native"

    assert section(example, "interests").items == ("Cycling", "Film photography")
    assert len(section(example, "highlights").bullets) == 1
    degree = section(example, "education").records[0]
    assert degree.lists["course"] == (
        "Operating Systems",
        "High Performance Computing",
    )
    paper = section(example, "publications").records[0]
    assert paper.lists["author"] == ("T. User", "J. Roe")


def test_header_layout_and_meta(example) -> None:
    header = example.header
    assert (header.first_name, header.last_name) == ("Test", "User")
    assert header.fields["label"] == "Software Engineer"
    assert header.location["city"] == "San Francisco"
    assert header.profiles[0].network == "github"
    assert header.profiles[0].username == "testuser"
    assert example.layout.template == "awesome-cv"
    assert example.layout.options == {"show_stack": "true"}
    assert example.meta.fields["status"] == "applied"
    assert example.meta.contact["name"] == "Jane Roe"
    assert example.lang == "en"


def test_plain_strips_markup() -> None:
    root = document.parse(
        '<resume lang="en"><header><first_name>a</first_name><last_name>b</last_name>'
        '</header><layout template="awesome-cv"><order><ref id="summary"/></order>'
        '</layout><summary id="summary" title="S">'
        '<bullet>Cut <b>40%</b> via <a href="u">x</a></bullet></summary></resume>'
    )
    bullet = model.from_xml(root).sections[0].bullets[0]
    assert model.plain(bullet) == "Cut 40% via x"
    assert model.plain("already text") == "already text"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("2020", PartialDate(2020, None, None)),
        ("2020-03", PartialDate(2020, 3, None)),
        ("2020-03-05", PartialDate(2020, 3, 5)),
        ("present", PRESENT),
    ],
)
def test_parse_date(text, expected) -> None:
    assert model.parse_date(text) == expected


def test_record_path(example) -> None:
    job = section(example, "experience").records[0]
    assert model.record_path("experience", job) == "experience/entry[@id='k7']"


def test_manifest() -> None:
    manifest = template_manifest.load("awesome-cv")
    assert "awesome-cv" in template_manifest.names()
    assert manifest.options == {"show_stack": "true"}
    assert manifest.headings_for("en")["programming_languages"] == (
        "Programming Languages"
    )
    assert manifest.headings_for("zh-CN")["programming_languages"] == "编程语言"
    assert manifest.headings_for("zh")["present"] == "至今"
    assert manifest.headings_for("fr")["present"] == "Present"
    assert not {"url", "description"} & manifest.printed["experience"]
    assert "image" not in manifest.header_fields
    assert manifest.layouts["certifications"] == "honors"
    assert set(manifest.layouts) == document.SEMANTIC_TYPES | {"list", "entries"}


@pytest.mark.parametrize("name", ["nope", "../latex", ""])
def test_unknown_template(name) -> None:
    with pytest.raises(ValueError, match="awesome-cv"):
        template_manifest.load(name)
