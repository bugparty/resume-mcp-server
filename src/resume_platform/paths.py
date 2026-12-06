"""Well-known locations inside the repository.

Centralised so modules don't compute ``Path(__file__).parents[N]`` themselves;
that pattern silently broke whenever a module moved (e.g. the MCP server
looked for ``schemas/`` under ``src/``).
"""

from __future__ import annotations

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
TEMPLATES_DIR = PROJECT_ROOT / "templates"
LATEX_TEMPLATE_DIR = TEMPLATES_DIR / "latex"
RESUME_TEMPLATE_PATH = TEMPLATES_DIR / "resume_template.yaml"
SCHEMAS_DIR = PROJECT_ROOT / "schemas"
RESUME_SCHEMA_PATH = SCHEMAS_DIR / "resume_schema.json"
RESUME_XSD_PATH = SCHEMAS_DIR / "resume.xsd"
EXAMPLE_RESUME_PATH = SCHEMAS_DIR / "example_resume.xml"

# Copied from a template's directory next to the generated .tex, for
# compilation and Overleaf export.
LATEX_ASSET_FILES = ("awesome-cv.cls",)
LATEX_ASSET_DIRS = ("fonts",)


def template_dir(name: str) -> Path:
    """The directory of one template package."""
    return TEMPLATES_DIR / name
