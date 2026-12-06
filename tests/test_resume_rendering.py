"""Stored versions rendered to LaTeX, and profile addresses."""

import pytest

from resume_platform import latex_renderer
from resume_platform.resume import repository
from resume_platform.resume.model import profile_handle, profile_url


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("bugparty", "bugparty"),
        ("github.com/bugparty", "bugparty"),
        ("https://github.com/bugparty", "bugparty"),
        ("https://github.com/bugparty/", "bugparty"),
        ("https://github.com/bugparty/awesome", "bugparty"),
        ("HTTP://github.com/BugParty", "BugParty"),
    ],
)
def test_github_handle(raw, expected):
    assert profile_handle("github", raw) == expected


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("bowmanhan", "bowmanhan"),
        ("linkedin.com/in/bowmanhan", "bowmanhan"),
        ("https://www.linkedin.com/in/bowmanhan", "bowmanhan"),
        ("https://linkedin.com/in/bowmanhan/", "bowmanhan"),
        ("https://linkedin.com/company/example", "example"),
        ("LINKEDIN.COM/in/BowManHan", "BowManHan"),
    ],
)
def test_linkedin_slug(raw, expected):
    assert profile_handle("linkedin", raw) == expected


@pytest.mark.parametrize(
    "network,raw,expected",
    [
        ("github", "octo", "https://github.com/octo"),
        ("linkedin", "slug", "https://linkedin.com/in/slug"),
        ("github", "github.com/octo", "https://github.com/octo"),
        ("github", "https://github.com/octo/", "https://github.com/octo/"),
        ("mastodon", "me", None),
    ],
)
def test_profile_url(network, raw, expected):
    assert profile_url(network, raw) == expected


def test_render_stored_resume_produces_full_document():
    latex = latex_renderer.render(repository.load_model("resume")).latex
    assert "\\documentclass" in latex
    assert "\\begin{document}" in latex and "\\end{document}" in latex
    assert "\\github{github-user}" in latex
    assert "2023 -- Present" in latex
