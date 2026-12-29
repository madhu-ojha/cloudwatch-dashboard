"""The data behind a report, plus wording shared by the HTML, PDF and email output."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from src.config import Settings
from src.metric_exporter import EXPORTED, FAILED, SKIPPED, SeriesSummary, WidgetResult

SUCCESS = "success"
PARTIAL = "partial"
FAILURE = "failure"
STATUS_LABELS = {
    SUCCESS: "Complete",
    PARTIAL: "Partial: some items failed",
    FAILURE: "Failed: no graphs were collected",
}
REPORT_TITLE = "CloudWatch Monitoring Report"
SYNTHETIC_NOTICE = (
    "Synthetic demo data. Every graph and number in this report was generated locally "
    "and does not describe any real AWS resource."
)
STATISTICS_NOTE = (
    "Minimum, mean, maximum and latest are calculated from the datapoints returned by "
    "GetMetricData for the statistic and period shown. Total is given only for Sum and "
    "SampleCount. A dash means that there is no value, which is not the same as zero."
)
TABLE_HEADINGS = (
    "Metric", "Statistic", "Period", "Datapoints", "Min", "Mean", "Max", "Latest", "Total", "Unit",
)  # fmt: skip

_SERVICE_TITLES = {
    "ec2": "Amazon EC2",
    "ebs": "Amazon EBS",
    "rds": "Amazon RDS",
    "lambda": "AWS Lambda",
    "ecs": "Amazon ECS",
    "alb": "Application Load Balancer",
    "other": "Other metrics",
}


@dataclass
class Report:
    settings: Settings
    run_id: str
    generated_at: datetime
    results: list[WidgetResult]
    synthetic: bool = False
    delivery_errors: list[str] = field(default_factory=list)
    files: list[Path] = field(default_factory=list)
    s3_location: str = ""
    links: dict[str, str] = field(default_factory=dict)

    def with_status(self, status: str) -> list[WidgetResult]:
        return [result for result in self.results if result.status == status]

    @property
    def exported(self) -> list[WidgetResult]:
        return self.with_status(EXPORTED)

    @property
    def failed(self) -> list[WidgetResult]:
        return self.with_status(FAILED)

    @property
    def skipped(self) -> list[WidgetResult]:
        return self.with_status(SKIPPED)

    @property
    def status(self) -> str:
        if not self.exported:
            return FAILURE
        return PARTIAL if self.failed or self.delivery_errors else SUCCESS

    @property
    def regions(self) -> list[str]:
        return list(dict.fromkeys(result.region for result in self.results if result.region))

    @property
    def series(self) -> list[SeriesSummary]:
        return [series for result in self.exported for series in result.series]

    def services(self) -> dict[str, list[WidgetResult]]:
        """Exported and failed widgets grouped by service, in display order."""
        groups: dict[str, list[WidgetResult]] = {}
        for result in self.results:
            if result.status != SKIPPED:
                groups.setdefault(result.service, []).append(result)
        return groups

    def local_time(self, moment: datetime) -> str:
        zone = ZoneInfo(self.settings.display_timezone)
        return f"{moment.astimezone(zone):%Y-%m-%d %H:%M} ({zone.key})"

    def time_range(self, start: datetime, end: datetime) -> str:
        zone = ZoneInfo(self.settings.display_timezone)
        return f"{start.astimezone(zone):%Y-%m-%d %H:%M} to {self.local_time(end)}"

    def window(self) -> str:
        """The monitoring window, or the outer limits when widgets differ."""
        windows = {(r.start, r.end) for r in self.results if r.start and r.end}
        if not windows:
            return "Not available"
        start = min(window[0] for window in windows)
        end = max(window[1] for window in windows)
        text = self.time_range(start, end)
        return text if len(windows) == 1 else f"{text}; the range differs per widget"

    def details(self) -> list[tuple[str, str]]:
        return [
            ("Project", self.settings.project_name),
            ("Environment", self.settings.environment),
            ("AWS Regions", ", ".join(self.regions) or "Not available"),
            ("Monitoring window", self.window()),
            ("Generated", self.local_time(self.generated_at)),
            ("Run ID", self.run_id),
        ]

    def figures(self) -> list[tuple[str, str]]:
        with_data = sum(1 for series in self.series if series.datapoints)
        return [
            ("Graphs collected", str(len(self.exported))),
            ("Widgets failed", str(len(self.failed))),
            ("Widgets skipped", str(len(self.skipped))),
            (
                "Metrics with data",
                f"{with_data} of {len(self.series)}" if self.series else "Not checked",
            ),
        ]

    def summary(self) -> list[str]:
        """Plain statements about collection. It never judges the health of a workload."""
        attempted = len(self.exported) + len(self.failed)
        lines = [
            f"{len(self.exported)} of {attempted} {plural('graph', attempted)} "
            f"{'was' if len(self.exported) == 1 else 'were'} collected "
            f"across {len(self.services())} {plural('service', len(self.services()))} "
            f"and {len(self.regions)} {plural('Region', len(self.regions))}."
        ]
        empty = [series for series in self.series if not series.datapoints]
        if empty:
            lines.append(
                f"{len(empty)} {plural('metric', len(empty))} returned no datapoints. "
                "Some metrics are only published when an event occurs, so this can be normal; "
                "it can also mean that a resource identifier or Region is wrong."
            )
        elif self.series:
            lines.append("Every metric that was checked returned datapoints.")
        unknown = [result for result in self.exported if result.statistics_error]
        if unknown:
            lines.append(
                f"Data availability could not be checked for {len(unknown)} "
                f"{plural('graph', len(unknown))}."
            )
        if self.failed:
            lines.append("Failures are listed at the end of this report.")
        return lines


def plural(word: str, count: int) -> str:
    return word if count == 1 else f"{word}s"


def service_title(service: str) -> str:
    return _SERVICE_TITLES.get(service, service.replace("-", " ").title())


def utc_stamp(moment: datetime) -> str:
    """A timestamp that is valid in file names on every operating system."""
    return f"{moment.astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"


def format_number(value: float | None) -> str:
    """Short human-readable number; a dash when there is no value."""
    if value is None:
        return "–"
    size = abs(value)
    for limit, suffix in ((1e12, "T"), (1e9, "G"), (1e6, "M"), (1e4, "K")):
        if size >= limit:
            return f"{value / (1e3 if suffix == 'K' else limit):,.4g}{suffix}"
    if value == int(value):
        return f"{int(value):,}"
    return f"{value:,.2f}" if size >= 1 else f"{value:.3g}"


def table_row(series: SeriesSummary) -> tuple[str, ...]:
    """Cells matching ``TABLE_HEADINGS``."""
    return (
        series.label,
        series.statistic,
        f"{series.period} s",
        f"{series.datapoints} of {series.expected}" if series.datapoints else "No data",
        *(
            format_number(value)
            for value in (series.minimum, series.mean, series.maximum, series.latest, series.total)
        ),
        series.unit or "–",
    )


def availability(result: WidgetResult) -> str:
    if result.statistics_error:
        return f"Data availability unknown: {result.statistics_error}"
    if not result.series:
        return "Data availability was not checked."
    empty = [series.label for series in result.series if not series.datapoints]
    if not empty:
        return "All metrics returned datapoints."
    if len(empty) == len(result.series):
        return "No datapoints were returned for this graph. This is missing data, not zero."
    return f"No datapoints for: {', '.join(empty)}. This is missing data, not zero."
