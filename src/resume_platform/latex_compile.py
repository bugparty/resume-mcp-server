"""Compiling a staged LaTeX project with the remote compile service."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import requests

DEFAULT_LATEX_COMPILE_API_URL = "https://latex-compile.k.0x1f0c.dev"

logger = logging.getLogger(__name__)


def compile_tex_remote(
    tex_path: Path,
    output_path: Path | None = None,
    api_base_url: str | None = None,
    timeout: float = 120.0,
) -> Path:
    """
    Compile LaTeX to PDF using the remote latex_compile_api service.

    This function sends the tex file and assets directly via HTTP multipart upload
    to the remote API, which compiles and returns the PDF immediately.

    Args:
        tex_path: Path to the .tex file to compile
        output_path: Path where to save the PDF (default: same as tex_path with .pdf extension)
        api_base_url: Override for API base URL (default: from env or docker-compose)
        timeout: Request timeout in seconds (default: 120.0)

    Returns:
        Path to the generated PDF file

    Raises:
        RuntimeError: If compilation fails
        requests.RequestException: If API communication fails
    """
    if api_base_url is None:
        api_base_url = os.getenv("LATEX_COMPILE_API_URL", DEFAULT_LATEX_COMPILE_API_URL)
    api_base_url = api_base_url.rstrip("/")

    # Determine output path
    if output_path is None:
        output_path = tex_path.with_suffix(".pdf")

    # Build files list for multipart upload
    files = []
    tex_dir = tex_path.parent

    # Iterate to find all files in the directory recursively
    for item in tex_dir.rglob("*"):
        if item.is_file():
            # Calculate relative path to preserve directory structure (e.g. fonts/foo.ttf)
            rel_path = item.relative_to(tex_dir).as_posix()

            # Read content
            content = item.read_bytes()

            # Add to files list: ('files', (filename, content))
            files.append(("files", (rel_path, content)))

    # Submit compile request via multipart upload
    compile_url = f"{api_base_url}/v1/compile"
    data = {"main": tex_path.name}

    try:
        response = requests.post(compile_url, files=files, data=data, timeout=timeout)
        response.raise_for_status()

        output_path.write_bytes(response.content)
        return output_path

    except requests.RequestException as e:
        logger.error(f"Remote compilation failed: {e}")
        if hasattr(e, "response") and e.response is not None:
            logger.error(f"Response: {e.response.text}")
        raise RuntimeError(f"Remote compilation failed: {e}") from e
