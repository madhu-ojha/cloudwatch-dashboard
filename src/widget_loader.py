"""Find, parse and validate CloudWatch metric widget JSON files."""

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from src.config import ConfigError, is_valid_period

MAX_METRICS = 100  # GetMetricWidgetImage: "As many as 100 metrics in the graph."
MAX_PAYLOAD_BYTES = 100 * 1024  # GetMetricWidgetImage: "Up to 100 KB uncompressed payload."
MAX_DIMENSIONS = 30
DOCUMENTED_VIEWS = ("timeSeries", "bar", "pie")

# The example files use exactly these tokens. Widgets that still contain one are
# skipped in live runs because AWS could only return an empty graph for them.
_PLACEHOLDER = re.compile(
    r"your-(?:region|instance-id|db-instance-id|function-name|cluster-name|service-name"
    r"|load-balancer|target-group)\b"
)
_METRIC_ID = re.compile(r"[a-z][A-Za-z0-9_]*")
_TIMEZONE_OFFSET = re.compile(r"[+-]\d{4}")
_STATISTIC = re.compile(
    r"SampleCount|Average|Sum|Minimum|Maximum|IQM|p\d{1,3}(\.\d+)?"
    r"|(tm|tc|ts|wm)\d{1,3}(\.\d+)?|(TM|TC|TS|WM|PR)\([^()]*\)"
)
_RELATIVE_TIME = re.compile(
    r"(?P<sign>-?)P(?:(?P<years>\d+)Y)?(?:(?P<months>\d+)M)?(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+)S)?)?"
)
_SERVICE_BY_NAMESPACE = {
    "AWS/EC2": "ec2",
    "AWS/EBS": "ebs",
    "AWS/RDS": "rds",
    "AWS/Lambda": "lambda",
    "AWS/ECS": "ecs",
    "ECS/ContainerInsights": "ecs",
    "AWS/ApplicationELB": "alb",
}


@dataclass(frozen=True)
class Metric:
    """One entry of a widget's ``metrics`` array with shorthand expanded."""

    namespace: str = ""
    name: str = ""
    dimensions: tuple[tuple[str, str], ...] = ()
    options: dict[str, Any] = field(default_factory=dict)

    @property
    def expression(self) -> str | None:
        return self.options.get("expression")


@dataclass(frozen=True)
class Widget:
    name: str
    title: str
    service: str
    description: str
    path: Path
    definition: dict[str, Any]
    metrics: tuple[Metric, ...]
    placeholders: tuple[str, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True)
class InvalidWidget:
    name: str
    service: str
    path: Path
    errors: tuple[str, ...]


def slugify(text: str) -> str:
    """Make text safe to use in a file name on Linux, macOS and Windows."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-.") or "unnamed"


def parse_time(value: str, now: datetime) -> datetime:
    """Parse the absolute or relative time formats used by metric widgets.

    Relative months and years are treated as 30 and 365 days.
    """
    match = _RELATIVE_TIME.fullmatch(value)
    if match:
        parts = {
            name: int(number)
            for name, number in match.groupdict().items()
            if name != "sign" and number
        }
        if not parts:
            raise ValueError(f"'{value}' is not a valid relative time")
        delta = timedelta(
            days=parts.get("days", 0) + 30 * parts.get("months", 0) + 365 * parts.get("years", 0),
            weeks=parts.get("weeks", 0),
            hours=parts.get("hours", 0),
            minutes=parts.get("minutes", 0),
            seconds=parts.get("seconds", 0),
        )
        return now - delta if match["sign"] else now + delta
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise ValueError(f"'{value}' is neither ISO 8601 nor relative (e.g. -PT3H)") from error
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def parse_metrics(entries: Any) -> tuple[Metric, ...]:
    """Expand the ``.`` and ``...`` shorthand and check each entry."""
    if not isinstance(entries, list) or not entries:
        raise ValueError("'metrics' must be a non-empty list")
    if len(entries) > MAX_METRICS:
        raise ValueError(f"{len(entries)} metrics exceed the CloudWatch limit of {MAX_METRICS}")

    metrics: list[Metric] = []
    previous: list[str] = []
    for number, entry in enumerate(entries, start=1):
        where = f"metrics entry {number}"
        if not isinstance(entry, list) or not entry:
            raise ValueError(f"{where} must be a non-empty list")
        options = entry[-1] if isinstance(entry[-1], dict) else {}
        parts = entry[:-1] if isinstance(entry[-1], dict) else entry
        _check_options(options, where)

        if not parts:
            if not options.get("expression"):
                raise ValueError(f"{where} has neither a metric nor an 'expression'")
            metrics.append(Metric(options=options))
            continue
        if not all(isinstance(part, str) and part for part in parts):
            raise ValueError(f"{where}: namespace, metric name and dimensions must be text")

        if parts[0] == "...":
            tail = parts[1:]
            if len(previous) < len(tail) + 2:
                raise ValueError(f"{where} uses '...' without a matching earlier metric")
            parts = previous[: len(previous) - len(tail)] + tail
        if "." in parts:
            if len(previous) < len(parts) and "." in parts[len(previous) :]:
                raise ValueError(f"{where} uses '.' without a matching earlier metric")
            parts = [previous[i] if part == "." else part for i, part in enumerate(parts)]

        if len(parts) < 2 or len(parts) % 2:
            raise ValueError(
                f"{where} needs a namespace, a metric name and dimension name/value pairs"
            )
        dimensions = tuple(zip(parts[2::2], parts[3::2], strict=True))
        if len(dimensions) > MAX_DIMENSIONS:
            raise ValueError(f"{where} has more than {MAX_DIMENSIONS} dimensions")
        metrics.append(Metric(parts[0], parts[1], dimensions, options))
        previous = parts

    ids = [metric.options["id"] for metric in metrics if "id" in metric.options]
    if len(ids) != len(set(ids)):
        raise ValueError("metric ids must be unique within a widget")
    return tuple(metrics)


def _check_options(options: dict[str, Any], where: str) -> None:
    metric_id = options.get("id")
    if metric_id is not None and not (
        isinstance(metric_id, str) and _METRIC_ID.fullmatch(metric_id)
    ):
        raise ValueError(f"{where}: id must start with a lowercase letter (letters, digits, _)")
    _check_common(options, f"{where}: ")


def _check_common(values: dict[str, Any], where: str = "") -> None:
    """Check the ``period`` and ``stat`` settings that widgets and metrics share."""
    if "period" in values and not is_valid_period(values["period"]):
        raise ValueError(f"{where}period must be 1, 5, 10, 30 or a multiple of 60 seconds")
    if "stat" in values and not _STATISTIC.fullmatch(str(values["stat"])):
        raise ValueError(f"{where}'{values['stat']}' is not a CloudWatch statistic")


def validate_definition(definition: Any) -> tuple[list[str], list[str]]:
    """Return (errors, warnings) for a parsed widget definition."""
    if not isinstance(definition, dict):
        return ["the file must contain a JSON object"], []
    if "metrics" not in definition and ("widgets" in definition or "properties" in definition):
        return [
            "this is a dashboard body, not a metric widget; "
            "save the contents of one widget's 'properties' object instead"
        ], []

    errors: list[str] = []
    warnings: list[str] = []
    checks = (
        lambda: parse_metrics(definition.get("metrics")),
        lambda: _check_common(definition),
        lambda: _check_layout(definition),
        lambda: _check_times(definition),
    )
    for check in checks:
        try:
            check()
        except ValueError as error:
            errors.append(str(error))

    size = len(json.dumps(definition).encode())
    if size > MAX_PAYLOAD_BYTES:
        errors.append(f"definition is {size} bytes; CloudWatch accepts at most {MAX_PAYLOAD_BYTES}")
    view = definition.get("view", "timeSeries")
    if view not in DOCUMENTED_VIEWS:
        warnings.append(f"view '{view}' is not documented for GetMetricWidgetImage")
    return errors, warnings


def _check_layout(definition: dict[str, Any]) -> None:
    for name in ("width", "height"):
        value = definition.get(name, 1)
        if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 2000:
            raise ValueError(f"{name} must be a whole number between 1 and 2000")
    for name in ("title", "description", "region"):
        if not isinstance(definition.get(name, ""), str):
            raise ValueError(f"{name} must be text")
    offset = definition.get("timezone", "+0000")
    if not isinstance(offset, str) or not _TIMEZONE_OFFSET.fullmatch(offset):
        raise ValueError("timezone must be a UTC offset such as +0545")


def _check_times(definition: dict[str, Any]) -> None:
    now = datetime.now(timezone.utc)
    times = []
    for name, default in (("start", "-PT3H"), ("end", "PT0H")):
        value = definition.get(name, default)
        if not isinstance(value, str):
            raise ValueError(f"{name} must be text")
        times.append(parse_time(value, now))
    if times[0] >= times[1]:
        raise ValueError("start must be earlier than end")


def _reject_constant(name: str) -> None:
    raise ValueError(f"{name} is not valid JSON")


def _load_file(path: Path, source_dir: Path) -> Widget | InvalidWidget:
    relative = path.relative_to(source_dir)
    name = slugify("-".join(relative.with_suffix("").parts))
    folder = relative.parts[0].lower() if len(relative.parts) > 1 else ""

    try:
        if not path.resolve().is_relative_to(source_dir.resolve()):
            raise ValueError("the file is a link to a location outside the source directory")
        definition = json.loads(
            path.read_text(encoding="utf-8-sig"), parse_constant=_reject_constant
        )
    except json.JSONDecodeError as error:
        errors = [f"invalid JSON: {error}"]
    except (OSError, ValueError) as error:
        errors = [str(error)]
    else:
        errors, warnings = validate_definition(definition)
    if errors:
        return InvalidWidget(name, folder or "other", path, tuple(errors))

    # "description" is this project's own field; it is not part of the AWS syntax.
    description = definition.pop("description", "")
    metrics = parse_metrics(definition["metrics"])
    placeholders = sorted(set(_PLACEHOLDER.findall(json.dumps(definition))))
    return Widget(
        name=name,
        title=definition.get("title") or path.stem,
        service=folder or _infer_service(metrics),
        description=description,
        path=path,
        definition=definition,
        metrics=metrics,
        placeholders=tuple(placeholders),
        warnings=tuple(warnings),
    )


def _infer_service(metrics: tuple[Metric, ...]) -> str:
    """Group files placed directly in the source directory by their first namespace."""
    namespace = next((metric.namespace for metric in metrics if metric.namespace), "")
    if namespace in _SERVICE_BY_NAMESPACE:
        return _SERVICE_BY_NAMESPACE[namespace]
    return slugify(namespace.removeprefix("AWS/")).lower() if namespace else "other"


def load_widgets(
    source_dir: Path, services: tuple[str, ...] = ()
) -> tuple[list[Widget], list[InvalidWidget]]:
    """Load every ``*.json`` file below ``source_dir``, optionally only some services."""
    if not source_dir.is_dir():
        raise ConfigError(f"source directory not found: {source_dir}")
    loaded = [_load_file(path, source_dir) for path in sorted(source_dir.rglob("*.json"))]
    if not loaded:
        raise ConfigError(f"no .json widget files found in {source_dir}")

    if services:
        available = sorted({item.service for item in loaded})
        unknown = sorted(set(services) - set(available))
        if unknown:
            raise ConfigError(
                f"no widgets for service: {', '.join(unknown)} (available: {', '.join(available)})"
            )
        loaded = [item for item in loaded if item.service in services]
    return (
        [item for item in loaded if isinstance(item, Widget)],
        [item for item in loaded if isinstance(item, InvalidWidget)],
    )
