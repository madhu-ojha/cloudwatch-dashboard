"""AWS Lambda entry point. Runs the same pipeline as the command line."""

import dataclasses
import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from src.aws_client import AwsClients
from src.config import ConfigError, load_settings
from src.logger import setup_logging
from src.report_model import FAILURE, utc_stamp
from src.runner import run_report
from src.s3_uploader import is_run_complete, mark_run_complete, run_prefix
from src.widget_loader import slugify

logger = logging.getLogger("cloudwatch-dashboard")

# Time kept back for building the PDF, uploading and sending email.
RESERVED_SECONDS = 45


def lambda_handler(event: dict[str, Any] | None, context: Any) -> dict[str, Any]:
    """Create one report.

    Optional event fields: ``schedule_name``, ``scheduled_time`` (ISO 8601), ``duration``
    and ``services``. Raises when no report was delivered, so that Lambda retries the
    event and then sends it to the failure queue.
    """
    event = event or {}
    overrides = {"duration_hours": event.get("duration"), "services": event.get("services")}
    settings = load_settings(overrides=overrides)
    setup_logging(settings.log_level)
    if not (settings.upload_to_s3 or settings.notification_enabled):
        raise ConfigError(
            "enable S3 upload or email; Lambda deletes its local files after each run"
        )

    window_end = _scheduled_time(event)
    run_id = f"{slugify(event.get('schedule_name', 'manual'))}-{utc_stamp(window_end)}"
    clients = AwsClients(settings)
    prefix = run_prefix(settings, run_id, window_end)
    s3 = clients.client("s3", settings.bucket_region) if settings.upload_to_s3 else None

    # Scheduler and asynchronous Lambda invocations are delivered at least once.
    if s3 and is_run_complete(s3, settings, prefix):
        logger.info("run %s was already delivered; ignoring the duplicate event", run_id)
        return {"run_id": run_id, "status": "duplicate"}

    with tempfile.TemporaryDirectory(prefix="cloudwatch-report-") as directory:
        report = run_report(
            dataclasses.replace(settings, output_dir=Path(directory)),
            clients,
            window_end=window_end,
            run_id=run_id,
            should_stop=lambda: context.get_remaining_time_in_millis() < RESERVED_SECONDS * 1000,
        )

    if report.status == FAILURE:
        raise RuntimeError(f"run {run_id} collected no graphs; see the log for details")
    delivered = report.s3_location if s3 else not report.delivery_errors
    if not delivered:
        raise RuntimeError(f"run {run_id} could not be delivered; see the log for details")
    if s3:
        mark_run_complete(s3, settings, prefix)
    return {
        "run_id": run_id,
        "status": report.status,
        "exported": len(report.exported),
        "failed": len(report.failed),
        "skipped": len(report.skipped),
        "delivery_errors": len(report.delivery_errors),
        "s3_location": report.s3_location,
    }


def _scheduled_time(event: dict[str, Any]) -> datetime:
    value = event.get("scheduled_time")
    if not value:
        return datetime.now(timezone.utc)
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as error:
        raise ConfigError(f"scheduled_time '{value}' is not an ISO 8601 time") from error
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)
