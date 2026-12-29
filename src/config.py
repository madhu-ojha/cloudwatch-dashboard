"""Settings: defaults < YAML file < environment variables < command-line arguments."""

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import yaml

from src.logger import LOG_LEVELS

DEFAULT_CONFIG_PATH = Path("config/config.yaml")
CONFIG_ENV_VAR = "CWREPORT_CONFIG"
FORMATS = ("png", "html", "pdf")
MAX_DURATION_HOURS = 455 * 24  # CloudWatch keeps metrics for 455 days.
SUB_MINUTE_PERIODS = (1, 5, 10, 30)
MAX_RECIPIENTS = 50  # Amazon SES limit per message.
MAX_PRESIGNED_SECONDS = 7 * 24 * 3600  # Signature Version 4 limit.

_DURATION = re.compile(r"(\d+(?:\.\d+)?)\s*([mhdw]?)", re.IGNORECASE)
_HOURS_PER_UNIT = {"m": 1 / 60, "h": 1.0, "": 1.0, "d": 24.0, "w": 168.0}
_REGION = re.compile(r"[a-z]{2,}(-[a-z]+)+-\d+")
_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
_EMAIL = re.compile(r"[^@\s<>,;]+@[^@\s<>,;]+\.[^@\s<>,;]+")


class ConfigError(ValueError):
    """The configuration, a command-line argument or a widget file is not usable."""


@dataclass(frozen=True)
class Settings:
    """Resolved settings. ``None`` means "not set": the widget's own value is kept."""

    project_name: str = "AWS Infrastructure Monitoring"
    environment: str = "default"

    regions: tuple[str, ...] = ()
    profile: str | None = None
    max_attempts: int = 5

    duration_hours: float | None = None
    timezone: str | None = None
    period: int | None = None
    width: int | None = None
    height: int | None = None
    default_statistic: str = "Average"
    formats: tuple[str, ...] = FORMATS
    include_statistics: bool = True
    services: tuple[str, ...] = ()

    source_dir: Path = Path("Source")
    output_dir: Path = Path("Output")

    upload_to_s3: bool = False
    bucket_name: str = ""
    prefix: str = "reports/"
    bucket_region: str | None = None
    kms_key_id: str | None = None
    presigned_urls: bool = False
    presigned_url_expiry_seconds: int = 3600

    notification_enabled: bool = False
    sender: str = ""
    recipients: tuple[str, ...] = ()
    ses_region: str | None = None
    attach_pdf: bool = True
    max_attachment_mb: float = 10

    log_level: str = "INFO"

    @property
    def display_timezone(self) -> str:
        return self.timezone or "UTC"


def parse_duration(value: Any) -> float:
    """Convert ``24h``, ``7d``, ``90m``, ``2w`` or a plain number of hours to hours."""
    match = _DURATION.fullmatch(str(value).strip())
    if not match:
        raise ValueError(f"'{value}' is not a duration; use a form such as 90m, 24h, 7d or 2w")
    hours = float(match[1]) * _HOURS_PER_UNIT[match[2].lower()]
    if not 1 / 60 <= hours <= MAX_DURATION_HOURS:
        raise ValueError(f"duration '{value}' must be between 1 minute and 455 days")
    return hours


def _text(value: Any) -> str:
    if isinstance(value, (dict, list)):
        raise ValueError("expected a single value")
    return str(value).strip()


def _integer(value: Any) -> int:
    if isinstance(value, bool) or not re.fullmatch(r"\d+", str(value).strip()):
        raise ValueError(f"'{value}' is not a whole number")
    return int(value)


def _number(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError(f"'{value}' is not a number")
    return float(value)


def _boolean(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if text in ("true", "yes", "on", "1"):
        return True
    if text in ("false", "no", "off", "0"):
        return False
    raise ValueError(f"'{value}' is not true or false")


def parse_list(value: Any) -> tuple[str, ...]:
    """Accept a YAML list, a list of CLI values or comma-separated text."""
    if isinstance(value, dict):
        raise ValueError("expected a list")
    items = value if isinstance(value, (list, tuple)) else [value]
    parts = [part.strip() for item in items for part in str(item).split(",")]
    return tuple(dict.fromkeys(part for part in parts if part))


def _lower_list(value: Any) -> tuple[str, ...]:
    return tuple(dict.fromkeys(item.lower() for item in parse_list(value)))


# One row per setting: field name -> (YAML section, YAML key, converter).
# The environment variable is always CWREPORT_ + the upper-case field name.
_FIELDS: dict[str, tuple[str, str, Callable[[Any], Any]]] = {
    "project_name": ("project", "name", _text),
    "environment": ("project", "environment", _text),
    "regions": ("aws", "regions", parse_list),
    "profile": ("aws", "profile", _text),
    "max_attempts": ("aws", "max_attempts", _integer),
    "duration_hours": ("report", "duration_hours", parse_duration),
    "timezone": ("report", "timezone", _text),
    "period": ("report", "period", _integer),
    "width": ("report", "width", _integer),
    "height": ("report", "height", _integer),
    "default_statistic": ("report", "default_statistic", _text),
    "formats": ("report", "formats", _lower_list),
    "include_statistics": ("report", "include_statistics", _boolean),
    "services": ("report", "services", _lower_list),
    "source_dir": ("paths", "source_dir", lambda value: Path(_text(value))),
    "output_dir": ("paths", "output_dir", lambda value: Path(_text(value))),
    "upload_to_s3": ("storage", "upload_to_s3", _boolean),
    "bucket_name": ("storage", "bucket_name", _text),
    "prefix": ("storage", "prefix", _text),
    "bucket_region": ("storage", "bucket_region", _text),
    "kms_key_id": ("storage", "kms_key_id", _text),
    "presigned_urls": ("storage", "presigned_urls", _boolean),
    "presigned_url_expiry_seconds": ("storage", "presigned_url_expiry_seconds", _integer),
    "notification_enabled": ("notification", "enabled", _boolean),
    "sender": ("notification", "sender", _text),
    "recipients": ("notification", "recipients", parse_list),
    "ses_region": ("notification", "ses_region", _text),
    "attach_pdf": ("notification", "attach_pdf", _boolean),
    "max_attachment_mb": ("notification", "max_attachment_mb", _number),
    "log_level": ("logging", "level", lambda value: _text(value).upper()),
}
_YAML_KEYS = {(section, key): field for field, (section, key, _) in _FIELDS.items()}
_SECRET_KEY = re.compile(r"access_?key|secret|session_?token|password", re.IGNORECASE)


def _convert(field: str, value: Any, origin: str) -> Any:
    try:
        return _FIELDS[field][2](value)
    except ValueError as error:
        raise ConfigError(f"{origin}: {error}") from error


def _from_yaml(path: Path) -> dict[str, Any]:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError as error:
        raise ConfigError(f"configuration file not found: {path}") from error
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ConfigError(f"cannot read configuration file {path}: {error}") from error

    if document is None:
        return {}
    if not isinstance(document, dict):
        raise ConfigError(f"{path}: the top level must be a mapping of sections")

    values: dict[str, Any] = {}
    for section, content in document.items():
        if content is None:
            continue
        if not isinstance(content, dict):
            raise ConfigError(f"{path}: '{section}' must be a section containing settings")
        for key, value in content.items():
            origin = f"{path}: {section}.{key}"
            if _SECRET_KEY.search(str(key)):
                raise ConfigError(
                    f"{origin}: credentials do not belong in configuration files; "
                    "use an AWS profile or an IAM role"
                )
            field = _YAML_KEYS.get((section, key))
            if field is None:
                raise ConfigError(f"{origin}: unknown setting")
            # An empty value ("", null) leaves the default in place.
            if value is not None and value != "":
                values[field] = _convert(field, value, origin)
    return values


def _from_environment(env: Mapping[str, str]) -> dict[str, Any]:
    values = {}
    for field in _FIELDS:
        name = f"CWREPORT_{field.upper()}"
        if env.get(name, "").strip():
            values[field] = _convert(field, env[name], name)
    return values


def load_settings(
    config_path: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    overrides: Mapping[str, Any] | None = None,
) -> Settings:
    """Build validated settings. ``overrides`` (CLI or Lambda event) win over everything."""
    env = os.environ if env is None else env
    path = config_path or env.get(CONFIG_ENV_VAR)
    if path is None and DEFAULT_CONFIG_PATH.is_file():
        path = DEFAULT_CONFIG_PATH

    values = _from_yaml(Path(path)) if path else {}
    values.update(_from_environment(env))
    for field, value in (overrides or {}).items():
        if value is not None:
            values[field] = _convert(field, value, field.replace("_", " "))

    settings = replace(Settings(), **values)
    _validate(settings)
    return settings


def is_valid_period(period: Any) -> bool:
    """CloudWatch accepts 1, 5, 10, 30 seconds or any multiple of 60."""
    if not isinstance(period, int) or isinstance(period, bool):
        return False
    return period in SUB_MINUTE_PERIODS or (period >= 60 and period % 60 == 0)


def _validate(settings: Settings) -> None:
    problems = []

    def check(ok: bool, message: str) -> None:
        if not ok:
            problems.append(message)

    for region in settings.regions:
        check(bool(_REGION.fullmatch(region)), f"'{region}' is not an AWS region name")
    check(1 <= settings.max_attempts <= 10, "max_attempts must be between 1 and 10")
    try:
        ZoneInfo(settings.display_timezone)
    except (KeyError, ValueError, OSError):
        problems.append(f"'{settings.timezone}' is not an IANA time zone (e.g. Asia/Kathmandu)")
    check(
        settings.period is None or is_valid_period(settings.period),
        "period must be 1, 5, 10, 30 or a multiple of 60 seconds",
    )
    for name in ("width", "height"):
        value = getattr(settings, name)
        check(value is None or 1 <= value <= 2000, f"{name} must be between 1 and 2000 pixels")
    unknown = sorted(set(settings.formats) - set(FORMATS))
    check(not unknown, f"unknown report format: {', '.join(unknown)} (use png, html or pdf)")
    check(bool(settings.formats), "at least one report format is required")
    check(settings.log_level in LOG_LEVELS, f"log level must be one of {', '.join(LOG_LEVELS)}")

    if settings.upload_to_s3:
        check(
            bool(_BUCKET.fullmatch(settings.bucket_name)),
            "S3 upload needs a valid storage.bucket_name",
        )
        check(".." not in settings.prefix.split("/"), "storage.prefix must not contain '..'")
        check(
            1 <= settings.presigned_url_expiry_seconds <= MAX_PRESIGNED_SECONDS,
            "presigned_url_expiry_seconds must be between 1 and 604800 (7 days)",
        )
    if settings.notification_enabled:
        check(bool(_EMAIL.fullmatch(settings.sender)), "email needs a valid notification.sender")
        check(bool(settings.recipients), "email needs at least one notification.recipients entry")
        for recipient in settings.recipients:
            check(bool(_EMAIL.fullmatch(recipient)), f"'{recipient}' is not an email address")
        check(
            len(settings.recipients) <= MAX_RECIPIENTS,
            f"Amazon SES accepts at most {MAX_RECIPIENTS} recipients per message",
        )
        # SES v2 allows 40 MB after base64 encoding, which is roughly 29 MB of PDF.
        check(0 < settings.max_attachment_mb <= 25, "max_attachment_mb must be between 0 and 25")

    if problems:
        raise ConfigError("; ".join(problems))
