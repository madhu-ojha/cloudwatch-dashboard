"""The reporting pipeline shared by the command line, demo mode and AWS Lambda."""

import logging
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from src.aws_client import AWS_ERRORS, describe_error
from src.config import ConfigError, Settings
from src.email_notifier import send_report
from src.metric_exporter import export_widgets, failed_files, plan_jobs
from src.report_generator import write_reports
from src.report_model import FAILURE, SUCCESS, Report, utc_stamp
from src.s3_uploader import presign_reports, run_prefix, upload_files
from src.widget_loader import load_widgets

logger = logging.getLogger(__name__)


def run_report(
    settings: Settings,
    clients: Any,
    window_end: datetime | None = None,
    run_id: str | None = None,
    synthetic: bool = False,
    should_stop: Callable[[], bool] = lambda: False,
) -> Report:
    """Collect graphs, write the reports and deliver them. Raises only if nothing can start."""
    generated_at = datetime.now(timezone.utc)
    window_end = (window_end or generated_at).replace(second=0, microsecond=0)

    widgets, invalid = load_widgets(settings.source_dir, settings.services)
    for widget in widgets:
        for warning in widget.warnings:
            logger.warning("%s: %s", widget.path, warning)
    jobs, skipped = plan_jobs(
        widgets, settings, clients.default_region, window_end, allow_placeholders=synthetic
    )
    for result in skipped:
        logger.warning("skipping %s: %s", result.name, result.message)
    if not jobs and not invalid:
        raise ConfigError(
            f"nothing to export: all {len(skipped)} widgets were skipped. Replace the "
            "placeholders in the widget files, or use --demo to see a sample report"
        )
    if any(not job.region for job in jobs):
        raise ConfigError(
            "no AWS Region is set; use --region, aws.regions in the configuration file, "
            "AWS_DEFAULT_REGION or a profile with a region"
        )

    results = export_widgets(jobs, clients, settings.include_statistics, should_stop)
    report = Report(
        settings=settings,
        run_id=run_id or utc_stamp(generated_at),
        generated_at=generated_at,
        results=[*results, *failed_files(invalid), *skipped],
        synthetic=synthetic,
    )
    report.files = write_reports(report, settings.output_dir)
    if settings.upload_to_s3:
        _upload(report, clients, window_end)
    if settings.notification_enabled:
        _notify(report, clients)
    _log_summary(report)
    return report


def _upload(report: Report, clients: Any, window_end: datetime) -> None:
    settings = report.settings
    # The run ID and window are fixed for a scheduled run, so a retry overwrites its own files.
    prefix = run_prefix(settings, report.run_id, window_end)
    try:
        client = clients.client("s3", settings.bucket_region)
        uploaded, errors = upload_files(client, report.files, settings, prefix)
        report.delivery_errors += errors
        if uploaded:
            report.s3_location = f"s3://{settings.bucket_name}/{prefix}"
        if settings.presigned_urls:
            report.links = presign_reports(client, uploaded, settings)
    except AWS_ERRORS as error:
        report.delivery_errors.append(f"S3 upload failed: {describe_error(error)}")
        logger.error(report.delivery_errors[-1])


def _notify(report: Report, clients: Any) -> None:
    try:
        send_report(clients.client("sesv2", report.settings.ses_region), report)
    except AWS_ERRORS as error:
        report.delivery_errors.append(f"SES email failed: {describe_error(error)}")
        logger.error(report.delivery_errors[-1])


def _log_summary(report: Report) -> None:
    level = {SUCCESS: logging.INFO, FAILURE: logging.ERROR}.get(report.status, logging.WARNING)
    logger.log(
        level,
        "run %s finished: %s (%d exported, %d failed, %d skipped, %d delivery errors)",
        report.run_id,
        report.status,
        len(report.exported),
        len(report.failed),
        len(report.skipped),
        len(report.delivery_errors),
    )
