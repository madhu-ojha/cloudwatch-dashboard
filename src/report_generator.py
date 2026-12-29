"""Write the requested report formats to the output directory."""

import logging
from pathlib import Path

from src.html_report import render_html
from src.pdf_report import render_pdf
from src.report_model import Report
from src.widget_loader import slugify

logger = logging.getLogger(__name__)


def write_reports(report: Report, output_dir: Path) -> list[Path]:
    """Create PNG, HTML and PDF files without overwriting anything already there."""
    output_dir.mkdir(parents=True, exist_ok=True)
    run_id = slugify(report.run_id)
    formats = report.settings.formats
    files = []

    if "png" in formats:
        for result in report.exported:
            parts = [result.name, result.region, run_id]
            path = _write_new(
                output_dir, "-".join(filter(None, parts)), ".png", result.image or b""
            )
            files.append(path)
    if "html" in formats:
        content = render_html(report).encode("utf-8")
        files.append(_write_new(output_dir, f"report-{run_id}", ".html", content))
    if "pdf" in formats:
        files.append(_write_new(output_dir, f"report-{run_id}", ".pdf", render_pdf(report)))

    logger.info("wrote %d file(s) to %s", len(files), output_dir)
    return files


def _write_new(directory: Path, stem: str, suffix: str, content: bytes) -> Path:
    """Write to ``stem.suffix``, or ``stem-2.suffix`` and so on if that name is taken."""
    number = 1
    while True:
        path = directory / f"{stem}{'' if number == 1 else f'-{number}'}{suffix}"
        try:
            with path.open("xb") as file:
                file.write(content)
            return path
        except FileExistsError:
            number += 1
