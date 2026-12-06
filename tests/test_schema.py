"""Every resume document shipped in the repo must be valid."""

from __future__ import annotations

from pathlib import Path

import pytest

from resume_platform.paths import EXAMPLE_RESUME_PATH, RESUME_TEMPLATE_PATH
from resume_platform.resume import document

ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = sorted(
    [
        EXAMPLE_RESUME_PATH,
        RESUME_TEMPLATE_PATH,
        *(ROOT / "tests" / "fixtures").rglob("*.xml"),
    ]
)


@pytest.mark.parametrize("path", DOCUMENTS, ids=lambda p: str(p.relative_to(ROOT)))
def test_fixtures_and_template_validate(path: Path) -> None:
    document.parse(path.read_bytes())
