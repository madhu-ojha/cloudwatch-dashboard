import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from src.config import ConfigError
from src.widget_loader import load_widgets, parse_metrics, parse_time, slugify, validate_definition
from tests.conftest import NOW

REPOSITORY_SOURCE = Path(__file__).parent.parent / "Source"
CPU = ["AWS/EC2", "CPUUtilization", "InstanceId", "i-1"]


def test_repository_widgets_are_valid():
    widgets, invalid = load_widgets(REPOSITORY_SOURCE)
    assert invalid == []
    assert {w.service for w in widgets} == {"ec2", "rds", "lambda", "ecs", "alb"}
    assert all(w.placeholders for w in widgets), "samples must only use placeholder identifiers"


def test_original_flat_widget_still_loads():
    widgets, _ = load_widgets(REPOSITORY_SOURCE, ("ec2",))
    original = next(
        w for w in widgets if w.path.name == "cpu-utilization.json" and w.name == w.path.stem
    )
    assert original.definition["start"] == "-PT3H"
    assert original.definition["width"] == 649
    assert original.placeholders == ("your-instance-id", "your-region")


def test_recursive_loading_and_service_detection(write_widget, source):
    write_widget("flat.json")
    write_widget("rds/prod/db.json", metrics=[["AWS/RDS", "CPUUtilization"]])
    write_widget("queue.json", metrics=[["AWS/SQS", "NumberOfMessagesSent"]])
    write_widget("math.json", metrics=[[{"expression": "SEARCH('x', 'Sum')"}]])
    (source / "notes.txt").write_text("ignored")
    widgets, invalid = load_widgets(source)
    assert {w.name: w.service for w in widgets} == {
        "flat": "ec2", "rds-prod-db": "rds", "queue": "sqs", "math": "other",
    }  # fmt: skip
    assert invalid == []


def test_description_is_not_sent_to_aws(write_widget, source):
    write_widget(description="CPU of the web server", title="CPU")
    widget = load_widgets(source)[0][0]
    assert (widget.title, widget.description) == ("CPU", "CPU of the web server")
    assert "description" not in widget.definition


def test_byte_order_mark_is_accepted(source):
    (source / "bom.json").write_bytes(b"\xef\xbb\xbf" + json.dumps({"metrics": [CPU]}).encode())
    assert len(load_widgets(source)[0]) == 1


def test_invalid_files_do_not_hide_valid_ones(write_widget, source):
    write_widget("good.json")
    (source / "broken.json").write_text("{not json")
    (source / "nan.json").write_text('{"metrics": NaN}')
    (source / "binary.json").write_bytes(b"\xff\xfe\x00")
    widgets, invalid = load_widgets(source)
    assert [w.name for w in widgets] == ["good"]
    assert {i.name for i in invalid} == {"broken", "nan", "binary"}
    assert "invalid JSON" in next(i for i in invalid if i.name == "broken").errors[0]


def test_link_outside_source_is_refused(source, tmp_path):
    outside = tmp_path / "secret.json"
    outside.write_text(json.dumps({"metrics": [CPU]}))
    try:
        (source / "link.json").symlink_to(outside)
    except OSError:
        pytest.skip("creating links needs a special privilege on Windows")
    widgets, invalid = load_widgets(source)
    assert widgets == []
    assert "outside the source directory" in invalid[0].errors[0]


def test_missing_empty_and_unknown_service(tmp_path, source, write_widget):
    with pytest.raises(ConfigError, match="not found"):
        load_widgets(tmp_path / "absent")
    with pytest.raises(ConfigError, match=r"no \.json"):
        load_widgets(source)
    write_widget()
    with pytest.raises(ConfigError, match="available: ec2"):
        load_widgets(source, ("rds",))


def test_shorthand_is_expanded():
    metrics = parse_metrics(
        [
            ["AWS/EC2", "NetworkIn", "InstanceId", "i-1", {"stat": "Sum"}],
            [".", "NetworkOut", ".", "."],
            ["...", "i-2"],
            [{"expression": "SUM(METRICS())", "id": "e1"}],
        ]
    )
    assert [m.name for m in metrics] == ["NetworkIn", "NetworkOut", "NetworkOut", ""]
    assert metrics[1].dimensions == (("InstanceId", "i-1"),)
    assert metrics[2].dimensions == (("InstanceId", "i-2"),)
    assert metrics[3].expression == "SUM(METRICS())"


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        (None, "non-empty list"),
        ([], "non-empty list"),
        ([CPU] * 101, "limit of 100"),
        (["AWS/EC2"], "entry 1 must be"),
        ([[{"label": "x"}]], "neither a metric nor"),
        ([["AWS/EC2", 5]], "must be text"),
        ([["AWS/EC2"]], "name/value pairs"),
        ([["AWS/EC2", "CPU", "InstanceId"]], "name/value pairs"),
        ([["...", "i-1"]], "without a matching"),
        ([[".", "CPU"]], "without a matching"),
        ([["N", "M", *["d", "v"] * 31]], "more than 30"),
        ([[*CPU, {"id": "Bad"}]], "lowercase"),
        ([[*CPU, {"id": "a"}], [*CPU, {"id": "a"}]], "unique"),
        ([[*CPU, {"period": 45}]], "period must be"),
        ([[*CPU, {"stat": "Median"}]], "not a CloudWatch statistic"),
    ],
)
def test_invalid_metrics(entries, message):
    with pytest.raises(ValueError, match=message):
        parse_metrics(entries)


@pytest.mark.parametrize("stat", ["p95", "p99.9", "tm90", "TM(10%:90%)", "IQM", "SampleCount"])
def test_extended_statistics_are_accepted(stat):
    assert validate_definition({"metrics": [CPU], "stat": stat}) == ([], [])


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"width": 0}, "width"),
        ({"height": "200"}, "height"),
        ({"title": 5}, "title must be text"),
        ({"timezone": "Asia/Kathmandu"}, "timezone"),
        ({"start": "yesterday"}, "ISO 8601"),
        ({"start": 5}, "start must be text"),
        ({"start": "PT0H", "end": "-PT3H"}, "earlier"),
        ({"title": "x" * 103_000}, "at most 102400"),
    ],
)
def test_invalid_fields(fields, message):
    errors, _ = validate_definition({"metrics": [CPU], **fields})
    assert message in " ".join(errors)


def test_wrong_documents_and_view_warning():
    assert "JSON object" in validate_definition([])[0][0]
    assert "dashboard body" in validate_definition({"widgets": []})[0][0]
    errors, warnings = validate_definition({"metrics": [CPU], "view": "gauge"})
    assert errors == []
    assert "gauge" in warnings[0]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("-PT3H", NOW - timedelta(hours=3)),
        ("P0D", NOW),
        ("PT0H", NOW),
        ("-P1W", NOW - timedelta(days=7)),
        ("-P1M", NOW - timedelta(days=30)),
        ("-P1DT30M", NOW - timedelta(days=1, minutes=30)),
        ("2026-01-01T00:00:00.000Z", datetime(2026, 1, 1, tzinfo=timezone.utc)),
        ("2026-01-01T05:45:00+05:45", datetime(2026, 1, 1, tzinfo=timezone.utc)),
        ("2026-01-01T00:00:00", datetime(2026, 1, 1, tzinfo=timezone.utc)),
    ],
)
def test_parse_time(text, expected):
    assert parse_time(text, NOW) == expected


@pytest.mark.parametrize("text", ["P", "-PT", "3 hours", ""])
def test_parse_time_rejects(text):
    with pytest.raises(ValueError):
        parse_time(text, NOW)


def test_slugify():
    assert slugify("a b/c:d") == "a-b-c-d"
    assert slugify("../..") == "unnamed"
