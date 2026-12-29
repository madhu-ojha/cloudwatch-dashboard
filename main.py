"""Command-line entry point. ``python main.py`` exports every widget in Source/."""

import argparse
import logging
import sys
from collections.abc import Sequence
from datetime import datetime, timezone
from typing import Any

from src import __version__
from src.aws_client import AwsAuthError, AwsClients
from src.config import FORMATS, ConfigError, Settings, load_settings, parse_duration, parse_list
from src.demo import DemoClients
from src.logger import LOG_LEVELS, setup_logging
from src.metric_exporter import plan_jobs
from src.report_model import FAILURE, PARTIAL, SUCCESS
from src.runner import run_report
from src.s3_uploader import run_prefix
from src.widget_loader import load_widgets

logger = logging.getLogger("cloudwatch-dashboard")

EXIT_SUCCESS = 0
EXIT_FAILURE = 1
EXIT_USAGE = 2
EXIT_PARTIAL = 3
_EXIT_CODES = {SUCCESS: EXIT_SUCCESS, PARTIAL: EXIT_PARTIAL, FAILURE: EXIT_FAILURE}


def _duration(value: str) -> str:
    try:
        parse_duration(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    return value


def _format_list(value: str) -> list[str]:
    formats = [item.lower() for item in parse_list(value)]
    if not formats or set(formats) - set(FORMATS):
        raise argparse.ArgumentTypeError(f"'{value}' is not one of {', '.join(FORMATS)}")
    return formats


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python main.py",
        description="Export Amazon CloudWatch graphs and build PNG, HTML and PDF reports.",
        epilog="Exit codes: 0 success, 1 failure, 2 invalid usage or configuration, "
        "3 partial success. Options override environment variables, which override the "
        "configuration file.",
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--config", metavar="FILE", help="YAML configuration file")

    aws = parser.add_argument_group("AWS")
    aws.add_argument(
        "--region", action="append", metavar="REGION", help="AWS Region; repeat for several"
    )
    aws.add_argument("--profile", metavar="NAME", help="named AWS CLI profile")

    report = parser.add_argument_group("report")
    report.add_argument(
        "--duration", type=_duration, metavar="TIME", help="time range up to now: 90m, 24h, 7d, 2w"
    )
    report.add_argument(
        "--period", type=int, metavar="SECONDS", help="seconds per datapoint, e.g. 60 or 300"
    )
    report.add_argument("--timezone", metavar="ZONE", help="IANA time zone, e.g. Asia/Kathmandu")
    report.add_argument(
        "--service", action="append", metavar="NAME", help="only this service, e.g. ec2; repeatable"
    )
    report.add_argument(
        "--format", action="append", type=_format_list, metavar="FORMAT",
        help="png, html or pdf; repeatable (default: all three)",
    )  # fmt: skip
    report.add_argument(
        "--no-statistics", action="store_true", help="export graphs only; do not call GetMetricData"
    )
    report.add_argument("--source-dir", metavar="DIR", help="widget files (default: Source)")
    report.add_argument("--output-dir", metavar="DIR", help="report files (default: Output)")

    delivery = parser.add_argument_group("delivery (off by default)")
    delivery.add_argument(
        "--upload-s3", action="store_true", help="upload to the configured bucket"
    )
    delivery.add_argument(
        "--send-email", action="store_true", help="send the summary with Amazon SES"
    )

    modes = parser.add_argument_group("modes that never call AWS").add_mutually_exclusive_group()
    modes.add_argument(
        "--validate", action="store_true", help="check configuration and widget files"
    )
    modes.add_argument("--dry-run", action="store_true", help="show what would be requested")
    modes.add_argument(
        "--demo", action="store_true", help="build a sample report from synthetic data"
    )

    parser.add_argument("--log-level", type=str.upper, choices=LOG_LEVELS, help="default: INFO")
    return parser


def _overrides(args: argparse.Namespace) -> dict[str, Any]:
    """Map options to settings. ``None`` means the option was not given."""
    return {
        "regions": args.region,
        "profile": args.profile,
        "duration_hours": args.duration,
        "period": args.period,
        "timezone": args.timezone,
        "services": args.service,
        "formats": [item for group in args.format for item in group] if args.format else None,
        "include_statistics": False if args.no_statistics else None,
        "source_dir": args.source_dir,
        "output_dir": args.output_dir,
        "upload_to_s3": True if args.upload_s3 else None,
        "notification_enabled": True if args.send_email else None,
        "log_level": args.log_level,
    }


def validate(settings: Settings) -> int:
    widgets, invalid = load_widgets(settings.source_dir, settings.services)
    for widget in widgets:
        notes = list(widget.warnings)
        if widget.placeholders:
            notes.append(f"replace {', '.join(widget.placeholders)} before a live run")
        print(f"OK       {widget.path}" + (f"  ({'; '.join(notes)})" if notes else ""))
    for item in invalid:
        print(f"INVALID  {item.path}  ({'; '.join(item.errors)})")
    print(f"\nConfiguration is valid. Widget files: {len(widgets)} valid, {len(invalid)} invalid.")
    return EXIT_USAGE if invalid else EXIT_SUCCESS


def dry_run(settings: Settings) -> int:
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    widgets, invalid = load_widgets(settings.source_dir, settings.services)
    jobs, skipped = plan_jobs(widgets, settings, AwsClients(settings).default_region, now)

    print("Dry run: no AWS API calls are made.\n")
    for job in jobs:
        print(
            f"EXPORT   {job.widget.name}  region={job.region or 'NOT SET'}  "
            f"{job.start:%Y-%m-%d %H:%M} to {job.end:%Y-%m-%d %H:%M} UTC  "
            f"period={job.definition['period']}s"
        )
    for result in skipped:
        print(f"SKIP     {result.name}  ({result.message})")
    for item in invalid:
        print(f"INVALID  {item.path}  ({'; '.join(item.errors)})")

    print(
        f"\nGraphs to export: {len(jobs)}. Widgets: {len(skipped)} skipped, {len(invalid)} invalid."
    )
    print(f"Formats: {', '.join(settings.formats)} in {settings.output_dir}")
    if settings.upload_to_s3:
        print(f"S3: s3://{settings.bucket_name}/{run_prefix(settings, '<run-id>', now)}")
    if settings.notification_enabled:
        print(f"Email: {len(settings.recipients)} recipient(s)")
    if any(not job.region for job in jobs):
        print("A live run would stop: no AWS Region is set. Use --region.")
    if not jobs:
        print("A live run would stop: there is nothing to export.")
    return EXIT_USAGE if invalid else EXIT_SUCCESS


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.demo and (args.upload_s3 or args.send_email):
        parser.error("--demo works offline and cannot be combined with --upload-s3 or --send-email")

    setup_logging(args.log_level or "INFO")
    overrides = _overrides(args)
    if args.demo:
        overrides.update(upload_to_s3=False, notification_enabled=False)
    try:
        settings = load_settings(args.config, overrides=overrides)
        logging.getLogger().setLevel(settings.log_level)
        if args.validate:
            return validate(settings)
        if args.dry_run:
            return dry_run(settings)
        clients = DemoClients() if args.demo else AwsClients(settings)
        report = run_report(settings, clients, synthetic=args.demo)
    except ConfigError as error:
        logger.error("%s", error)
        return EXIT_USAGE
    except AwsAuthError as error:
        logger.error("AWS credentials are not usable: %s", error)
        return EXIT_FAILURE
    except OSError as error:
        logger.error("cannot read or write files: %s", error)
        return EXIT_FAILURE

    for name, url in report.links.items():
        print(f"Temporary link for {name}:\n{url}")
    return _EXIT_CODES[report.status]


if __name__ == "__main__":
    sys.exit(main())
