"""Optional report summary by email through Amazon SES (API version 2)."""

import logging
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from src.report_model import REPORT_TITLE, STATUS_LABELS, Report

logger = logging.getLogger(__name__)

_SUBJECT_STATUS = {"success": "complete", "partial": "partial", "failure": "FAILED"}


def send_report(client: Any, report: Report) -> None:
    """Send one message to all recipients. AWS errors are left to the caller."""
    settings = report.settings
    message = build_message(report)
    client.send_email(
        FromEmailAddress=settings.sender,
        Destination={"ToAddresses": list(settings.recipients)},
        Content={"Raw": {"Data": message.as_bytes()}},
    )
    logger.info("email accepted by SES for %d recipient(s)", len(settings.recipients))


def build_message(report: Report) -> EmailMessage:
    settings = report.settings
    attachment, note = _choose_attachment(report)

    message = EmailMessage()
    subject = (
        f"[{settings.environment}] {settings.project_name}: "
        f"monitoring report {_SUBJECT_STATUS[report.status]}"
    )
    message["Subject"] = " ".join(subject.split())
    message["From"] = settings.sender
    message["To"] = ", ".join(settings.recipients)
    message.set_content(_body(report, note))
    if attachment:
        message.add_attachment(
            attachment.read_bytes(),
            maintype="application",
            subtype="pdf",
            filename=attachment.name,
        )
    return message


def _choose_attachment(report: Report) -> tuple[Path | None, str]:
    if not report.settings.attach_pdf:
        return None, ""
    pdf = next((path for path in report.files if path.suffix == ".pdf"), None)
    if pdf is None:
        return None, "No PDF was attached because the PDF format is not enabled."
    size_mb = pdf.stat().st_size / 1_000_000
    if size_mb > report.settings.max_attachment_mb:
        note = (
            f"The PDF was not attached: it is {size_mb:.1f} MB and the limit is "
            f"{report.settings.max_attachment_mb:g} MB."
        )
        logger.warning(note)
        return None, note
    return pdf, "The PDF report is attached."


def _body(report: Report, attachment_note: str) -> str:
    lines = [REPORT_TITLE, f"Status: {STATUS_LABELS[report.status]}", ""]
    lines += [f"{name}: {value}" for name, value in report.details()]
    lines += ["", *report.summary(), ""]
    lines += [f"{name}: {value}" for name, value in report.figures()]
    if report.failed:
        lines += ["", "Failed widgets:"]
        lines += [f"- {r.name} {r.region}: {r.message}".replace("  ", " ") for r in report.failed]
    if report.delivery_errors:
        lines += ["", "Delivery problems:", *(f"- {error}" for error in report.delivery_errors)]
    if attachment_note:
        lines += ["", attachment_note]
    if report.s3_location:
        lines += ["", f"Stored in: {report.s3_location}"]
    if report.links:
        minutes = report.settings.presigned_url_expiry_seconds // 60
        lines += [
            "",
            f"Download links. They expire after {minutes} minutes at the latest, and anyone "
            "who has a link can open the report until then:",
            *(f"{name}:\n{url}" for name, url in report.links.items()),
        ]
    return "\n".join(lines) + "\n"
