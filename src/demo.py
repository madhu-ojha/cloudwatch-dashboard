"""Offline demo mode: a stand-in for CloudWatch that returns synthetic data.

``DemoClients`` replaces ``AwsClients``, so a demo run uses the same planning, export and
report code as a real one. Every generated graph is labelled as synthetic.
"""

import json
import math
import random
from datetime import datetime, timedelta, timezone
from functools import cache
from io import BytesIO
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from src.report_model import format_number
from src.widget_loader import Metric, parse_metrics

# metric name: (shape, typical value, daily swing)
_PROFILES = {
    "CPUUtilization": ("wave", 34, 16),
    "MemoryUtilization": ("wave", 58, 7),
    "NetworkIn": ("wave", 46e6, 28e6),
    "NetworkOut": ("wave", 71e6, 39e6),
    "EBSReadOps": ("wave", 5200, 2600),
    "EBSWriteOps": ("wave", 9100, 3400),
    "DiskReadOps": ("wave", 3100, 1500),
    "DiskWriteOps": ("wave", 4700, 1900),
    "DatabaseConnections": ("wave", 42, 21),
    "FreeStorageSpace": ("decline", 82e9, 3e9),
    "FreeableMemory": ("wave", 3.1e9, -0.5e9),
    "ReadLatency": ("wave", 0.0021, 0.0009),
    "WriteLatency": ("wave", 0.0034, 0.0013),
    "Invocations": ("wave", 860, 520),
    "Duration": ("wave", 240, 60),
    "ConcurrentExecutions": ("count", 14, 9),
    "RequestCount": ("wave", 12400, 7800),
    "TargetResponseTime": ("wave", 0.085, 0.03),
    "HealthyHostCount": ("constant", 3, 0),
    "UnHealthyHostCount": ("constant", 0, 0),
    "StatusCheckFailed_Instance": ("constant", 0, 0),
    "StatusCheckFailed_System": ("constant", 0, 0),
    "Errors": ("rare", 3, 0),
    "Throttles": ("rare", 2, 0),
    "HTTPCode_Target_5XX_Count": ("rare", 6, 0),
    # Published by AWS only when nonzero: shows how the report presents missing data.
    "HTTPCode_ELB_5XX_Count": ("missing", 0, 0),
}
_STATISTIC_FACTOR = {"Maximum": 1.5, "Minimum": 0.6, "p90": 1.3, "p95": 1.6, "p99": 2.1}


class DemoClients:
    """Has the interface of ``AwsClients`` but never opens a network connection."""

    default_region = "us-east-1"

    def client(self, service: str, region: str | None = None) -> "DemoCloudWatch":
        if service != "cloudwatch":
            raise ValueError(f"demo mode does not use {service}")
        return DemoCloudWatch(region or self.default_region)


class DemoCloudWatch:
    def __init__(self, region: str) -> None:
        self.region = region

    def get_metric_widget_image(self, MetricWidget: str, **_: Any) -> dict[str, bytes]:  # noqa: N803
        definition = json.loads(MetricWidget)
        start, end = (
            datetime.fromisoformat(definition[key][:19] + "+00:00") for key in ("start", "end")
        )
        series = []
        for metric in parse_metrics(definition["metrics"]):
            if metric.options.get("visible", True):
                period = metric.options.get("period", definition["period"])
                statistic = metric.options.get("stat", definition["stat"])
                points = self._points(metric, statistic, period, start, end)
                series.append((_label(metric), points))
        return {"MetricWidgetImage": draw_chart(definition, series, start, end)}

    def get_metric_data(self, **request: Any) -> dict[str, list[dict[str, Any]]]:
        results = []
        for query in request["MetricDataQueries"]:
            if not query["ReturnData"]:
                continue
            stat = query.get("MetricStat", {})
            source = stat.get("Metric", {})
            metric = Metric(
                source.get("Namespace", ""),
                source.get("MetricName", ""),
                tuple((item["Name"], item["Value"]) for item in source.get("Dimensions", [])),
                {"expression": query.get("Expression"), "label": query.get("Label")},
            )
            points = self._points(
                metric, stat.get("Stat", "Average"), stat.get("Period") or query["Period"],
                request["StartTime"], request["EndTime"],
            )  # fmt: skip
            results.append(
                {
                    "Id": query["Id"],
                    "Label": _label(metric),
                    "StatusCode": "Complete",
                    "Timestamps": [moment for moment, _ in points],
                    "Values": [value for _, value in points],
                }
            )
        return {"MetricDataResults": results}

    def _points(
        self, metric: Metric, statistic: str, period: int, start: datetime, end: datetime
    ) -> list[tuple[datetime, float]]:
        """Repeatable values: the same metric, Region and time always give the same number."""
        shape, base, swing = _PROFILES.get(metric.name, ("wave", 50, 20))
        if shape == "missing":
            return []
        source = metric.expression or (metric.namespace, metric.name, metric.dimensions)
        seed = f"{self.region}|{source}"
        scale = random.Random(seed).uniform(0.85, 1.15)  # noqa: S311 - not used for security
        factor = _STATISTIC_FACTOR.get(statistic, 1.0)

        points = []
        first = math.ceil(start.timestamp() / period) * period
        for moment in range(first, int(end.timestamp()), period):
            noise = random.Random(f"{seed}|{moment}")  # noqa: S311
            daily = math.sin(2 * math.pi * (moment / 86400 - 0.35))
            if shape == "constant":
                value = float(base)
            elif shape == "rare":
                value = float(noise.randint(1, base)) if noise.random() < 0.04 else 0.0
            elif shape == "decline":
                progress = (moment - first) / max(1.0, end.timestamp() - first)
                value = scale * (base - swing * progress) + noise.gauss(0, swing / 60)
            else:
                value = scale * factor * (base + swing * daily + noise.gauss(0, abs(swing) / 9))
                value = max(0.0, value)
                if shape == "count" or statistic == "Sum":
                    value = float(round(value))
            points.append((datetime.fromtimestamp(moment, timezone.utc), value))
        return points


def _label(metric: Metric) -> str:
    return metric.options.get("label") or metric.name or metric.expression or "series"


# --- Drawing -------------------------------------------------------------------------

_SCALE = 2  # Draw at twice the size, then shrink, for smooth lines.
_INK, _MUTED, _GRID, _SURFACE = "#191919", "#666666", "#e4e4e4", "#ffffff"
_SERIES_COLORS = (
    "#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647",
)  # fmt: skip
_TAG = "SYNTHETIC DEMO DATA"


@cache
def _font(size: float) -> Any:
    return ImageFont.load_default(size=size * _SCALE)


def _axis_ticks(low: float, high: float) -> list[float]:
    """Round tick values that cover the range, at most about six of them."""
    span = (high - low) or 1.0
    magnitude = 10 ** math.floor(math.log10(span / 4))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= span / 4)
    first = math.floor(low / step + 1e-9)
    last = math.ceil(high / step - 1e-9)
    return [round(index * step, 10) for index in range(first, last + 1)]


def _time_ticks(start: datetime, end: datetime, offset: timedelta) -> list[tuple[datetime, str]]:
    hours = (end - start).total_seconds() / 3600
    step = next(
        (s for s in (0.25, 0.5, 1, 3, 4, 6, 12, 24, 48, 168, 336, 720, 1440) if hours / s <= 7),
        2880,
    )
    seconds = int(step * 3600)
    shift = int(offset.total_seconds())
    first = math.ceil((start.timestamp() + shift) / seconds) * seconds
    ticks = []
    for local in range(first, int(end.timestamp()) + shift + 1, seconds):
        moment = datetime.fromtimestamp(local, timezone.utc)
        text = f"{moment:%d %b}" if step >= 24 or local % 86400 == 0 else f"{moment:%H:%M}"
        ticks.append((moment - offset, text))
    return ticks


def draw_chart(
    definition: dict[str, Any],
    series: list[tuple[str, list[tuple[datetime, float]]]],
    start: datetime,
    end: datetime,
) -> bytes:
    """Draw a labelled time-series chart and return PNG bytes."""
    width, height = definition.get("width", 600), definition.get("height", 400)
    image = Image.new("RGB", (width * _SCALE, height * _SCALE), _SURFACE)
    draw = ImageDraw.Draw(image)

    def text(x: float, y: float, value: str, size: float, color: str, anchor: str) -> None:
        draw.text((x * _SCALE, y * _SCALE), value, fill=color, font=_font(size), anchor=anchor)

    def line(points: list[tuple[float, float]], color: str, thickness: float) -> None:
        scaled = [(x * _SCALE, y * _SCALE) for x, y in points]
        draw.line(scaled, fill=color, width=round(thickness * _SCALE), joint="curve")

    axis = (definition.get("yAxis") or {}).get("left") or {}
    left, right, top, bottom = 58, width - 18, 60, height - 50
    text(16, 20, definition.get("title", ""), 14, _INK, "lm")
    text(width - 16, 20, _TAG, 10, _MUTED, "rm")
    text(16, 39, axis.get("label", ""), 10.5, _MUTED, "lm")

    values = [value for _, points in series for _, value in points]
    low = axis.get("min", min([0.0, *values]))
    high = axis.get("max", max(values, default=1.0))
    ticks = _axis_ticks(low, high if high > low else low + 1)
    low, high = ticks[0], ticks[-1]

    def x_of(moment: datetime) -> float:
        return left + (right - left) * ((moment - start) / (end - start))

    def y_of(value: float) -> float:
        return bottom - (bottom - top) * ((min(max(value, low), high) - low) / (high - low))

    for tick in ticks:
        line([(left, y_of(tick)), (right, y_of(tick))], _GRID, 1)
        text(left - 8, y_of(tick), format_number(tick), 10.5, _MUTED, "rm")
    zone = definition.get("timezone", "+0000")
    offset = datetime.strptime(zone, "%z").utcoffset() or timedelta()
    for moment, name in _time_ticks(start, end, offset):
        if left + 14 <= x_of(moment) <= right - 14:
            text(x_of(moment), bottom + 13, name, 10.5, _MUTED, "mm")

    for index, (_, points) in enumerate(series):
        color = _SERIES_COLORS[index % len(_SERIES_COLORS)]
        if len(points) > 1:
            line([(x_of(moment), y_of(value)) for moment, value in points], color, 2)
    if not values:
        text((left + right) / 2, (top + bottom) / 2, "No data available", 12, _MUTED, "mm")

    x = float(left)
    for index, (label, points) in enumerate(series):
        name = label if points else f"{label} (no data)"
        line(
            [(x, height - 16), (x + 14, height - 16)],
            _SERIES_COLORS[index % len(_SERIES_COLORS)],
            3,
        )
        text(x + 20, height - 16, name, 11, _INK, "lm")
        x += 20 + _font(11).getlength(name) / _SCALE + 22
    text(width - 16, height - 16, f"UTC{zone[:3]}:{zone[3:]}", 10, _MUTED, "rm")

    output = BytesIO()
    image.resize((width, height), Image.Resampling.LANCZOS).save(output, "PNG")
    return output.getvalue()
