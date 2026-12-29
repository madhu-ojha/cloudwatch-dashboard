import dataclasses
from html.parser import HTMLParser
from io import BytesIO

import pytest
from PIL import Image
from pypdf import PdfReader

from src.config import ConfigError, Settings
from src.demo import DemoClients, DemoCloudWatch
from src.html_report import render_html
from src.metric_exporter import EXPORTED, FAILED, SKIPPED, SeriesSummary, WidgetResult
from src.pdf_report import render_pdf
from src.report_generator import write_reports
from src.report_model import (
    FAILURE,
    PARTIAL,
    SUCCESS,
    SYNTHETIC_NOTICE,
    Report,
    availability,
    format_number,
)
from src.runner import run_report
from tests.conftest import NOW


def picture(width=300, height=100):
    output = BytesIO()
    Image.new("RGB", (width, height), "white").save(output, "PNG")
    return output.getvalue()


CPU = SeriesSummary("CPU", "Average", 300, "Percent", 288, 288, 0.0, 21.5, 87.0, 30.0)
EMPTY = SeriesSummary("5XX <LB>", "Sum", 300, "Count", 0, 288)


def exported(**fields):
    values = {
        "name": "ec2-cpu", "title": "CPU <b>", "service": "ec2", "status": EXPORTED,
        "region": "us-east-1", "description": "Tom & Jerry", "start": NOW, "end": NOW,
        "image": picture(), "series": [CPU, EMPTY],
    }  # fmt: skip
    return WidgetResult(**{**values, **fields})


FAILED_RESULT = WidgetResult(
    "rds-cpu", "RDS CPU", "rds", FAILED, "us-east-1", "Throttling: <slow> & later"
)
SKIPPED_RESULT = WidgetResult("alb", "ALB", "alb", SKIPPED, message="still contains placeholder")


def make_report(*results, **settings):
    defaults = {
        "project_name": "Shop <script>",
        "environment": "prod",
        "timezone": "Asia/Kathmandu",
    }
    return Report(Settings(**{**defaults, **settings}), "run-1", NOW, list(results))


def pdf_text(content):
    return [" ".join(page.extract_text().split()) for page in PdfReader(BytesIO(content)).pages]


class TagChecker(HTMLParser):
    """Fails when tags are not closed in order."""

    void = {"meta", "img"}

    def __init__(self):
        super().__init__()
        self.open, self.images = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "img":
            self.images.append(dict(attrs)["src"])
        if tag not in self.void:
            self.open.append(tag)

    def handle_endtag(self, tag):
        assert self.open.pop() == tag


def test_html_content_and_escaping():
    html = render_html(make_report(exported(), FAILED_RESULT, SKIPPED_RESULT))
    checker = TagChecker()
    checker.feed(html)
    assert checker.open == []
    assert all(src.startswith("data:image/png;base64,") for src in checker.images)
    assert len(checker.images) == 1
    assert "<script" not in html
    for text in (
        "Shop &lt;script&gt;", "CPU &lt;b&gt;", "Tom &amp; Jerry", "&lt;slow&gt; &amp; later",
        "Amazon EC2", "Amazon RDS", "Executive summary", "Failed widgets", "Skipped widgets",
        "1 of 2 graphs was collected", "2026-01-15 17:45 (Asia/Kathmandu)", "No data",
        "missing data, not zero", "288 of 288",
    ):  # fmt: skip
        assert text in html
    assert SYNTHETIC_NOTICE not in html


def test_pdf_content_and_page_numbers():
    results = [exported(name=f"cpu-{n}", title=f"Widget {n}") for n in range(8)]
    pages = pdf_text(render_pdf(make_report(*results, FAILED_RESULT)))
    text = " ".join(pages)
    assert len(pages) > 2
    for number, page in enumerate(pages, start=1):
        assert f"Page {number} of {len(pages)}" in page
    for expected in ("Shop <script>", "Widget 7", "Tom & Jerry", "Throttling: <slow> & later"):
        assert expected in text


def test_pdf_copes_with_tall_images_and_other_scripts():
    result = exported(image=picture(200, 2000), title="नेपाल CPU", series=[])
    text = " ".join(pdf_text(render_pdf(make_report(result))))
    assert "????? CPU" in text


def test_synthetic_reports_say_so():
    report = dataclasses.replace(make_report(exported()), synthetic=True)
    assert SYNTHETIC_NOTICE in render_html(report)
    pages = pdf_text(render_pdf(report))
    assert "Synthetic demo data" in pages[0]


def test_status_and_summary():
    assert make_report(exported()).status == SUCCESS
    assert make_report(exported(), SKIPPED_RESULT).status == SUCCESS
    assert make_report(exported(), FAILED_RESULT).status == PARTIAL
    assert make_report(FAILED_RESULT).status == FAILURE
    undelivered = make_report(exported())
    undelivered.delivery_errors.append("S3 upload failed")
    assert undelivered.status == PARTIAL
    assert "1 metric returned no datapoints" in " ".join(undelivered.summary())
    assert "Every metric" in " ".join(make_report(exported(series=[CPU])).summary())
    unknown = make_report(exported(series=[], statistics_error="AccessDenied"))
    assert "could not be checked for 1 graph." in " ".join(unknown.summary())


def test_window_differs_per_widget():
    earlier = exported(start=NOW.replace(day=1))
    assert "differs per widget" in make_report(exported(), earlier).window()
    assert make_report(FAILED_RESULT).window() == "Not available"


def test_availability_wording():
    assert availability(exported(series=[CPU])) == "All metrics returned datapoints."
    assert availability(exported(series=[EMPTY])).startswith("No datapoints were returned")
    assert "5XX <LB>" in availability(exported())
    assert "not checked" in availability(exported(series=[]))
    assert "AccessDenied" in availability(exported(series=[], statistics_error="AccessDenied"))


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (None, "–"), (0.0, "0"), (3.0, "3"), (1234.0, "1,234"), (12.345, "12.35"),
        (0.00213, "0.00213"), (45600.0, "45.6K"), (46e6, "46M"), (8.2e10, "82G"), (3e12, "3T"),
    ],
)  # fmt: skip
def test_format_number(value, text):
    assert format_number(value) == text


def test_files_are_never_overwritten(tmp_path):
    report = make_report(exported(), exported(region="ap-south-1"))
    first = write_reports(report, tmp_path / "out")
    second = write_reports(report, tmp_path / "out")
    assert len(set(first + second)) == 8
    assert {p.name for p in first} == {
        "ec2-cpu-us-east-1-run-1.png", "ec2-cpu-ap-south-1-run-1.png",
        "report-run-1.html", "report-run-1.pdf",
    }  # fmt: skip
    assert {p.name for p in second} >= {"report-run-1-2.html", "ec2-cpu-us-east-1-run-1-2.png"}


def test_only_requested_formats_are_written(tmp_path):
    files = write_reports(make_report(exported(), formats=("html",)), tmp_path)
    assert [p.suffix for p in files] == [".html"]


# --- Demo data and the whole pipeline -----------------------------------------------------


def test_demo_images_are_valid_and_repeatable(write_widget, settings):
    write_widget(title="CPU", width=640, height=240)
    write_widget("alb/errors.json", metrics=[["AWS/ApplicationELB", "HTTPCode_ELB_5XX_Count"]])
    report = run_report(settings, DemoClients(), window_end=NOW, synthetic=True)
    again = run_report(settings, DemoClients(), window_end=NOW, synthetic=True)
    assert [r.image for r in report.results] == [r.image for r in again.results]
    cpu = next(r for r in report.results if r.title == "CPU")
    with Image.open(BytesIO(cpu.image)) as image:
        image.load()
        assert (image.format, image.size) == ("PNG", (640, 240))
    errors = next(r for r in report.results if r.service == "alb")
    assert errors.series[0].datapoints == 0


def test_demo_supports_expressions_long_ranges_and_hidden_metrics():
    client = DemoCloudWatch("us-east-1")
    definition = (
        '{"metrics": [["AWS/Lambda", "Errors", {"visible": false}], [{"expression": "a+b"}]],'
        '"start": "2025-12-01T00:00:00.000Z", "end": "2026-01-15T00:00:00.000Z",'
        '"period": 3600, "stat": "Sum"}'
    )
    image = client.get_metric_widget_image(MetricWidget=definition)["MetricWidgetImage"]
    assert Image.open(BytesIO(image)).size == (600, 400)
    with pytest.raises(ValueError, match="does not use s3"):
        DemoClients().client("s3")


def test_run_continues_past_invalid_files(write_widget, settings, source):
    write_widget("good.json", view="gauge")
    (source / "bad.json").write_text("{")
    report = run_report(settings, DemoClients(), window_end=NOW)
    assert report.status == PARTIAL
    assert "bad.json: invalid JSON" in report.failed[0].message
    assert len(report.files) == 3


def test_run_needs_something_to_export_and_a_region(write_widget, settings, source):
    path = write_widget(metrics=[["AWS/EC2", "CPUUtilization", "InstanceId", "your-instance-id"]])
    with pytest.raises(ConfigError, match="nothing to export"):
        run_report(settings, DemoClients())
    path.unlink()
    write_widget()
    clients = DemoClients()
    clients.default_region = None
    with pytest.raises(ConfigError, match="no AWS Region"):
        run_report(dataclasses.replace(settings, regions=()), clients)
