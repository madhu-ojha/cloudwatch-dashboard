import json
from datetime import timedelta

import pytest
from botocore.awsrequest import AWSResponse

from src.aws_client import AwsAuthError, AwsClients, describe_error
from src.config import ConfigError, Settings
from src.metric_exporter import EXPORTED, FAILED, export_widgets, plan_jobs, usable_period
from src.widget_loader import load_widgets
from tests.conftest import NOW, PNG

CPU = ["AWS/EC2", "CPUUtilization", "InstanceId", "i-1"]


def jobs_for(source, settings, default_region="us-east-1", **kwargs):
    return plan_jobs(load_widgets(source)[0], settings, default_region, NOW, **kwargs)


def data(*results, **extra):
    return {
        "MetricDataResults": [
            {"Id": i, "Label": label, "Values": values, "StatusCode": "Complete"}
            for i, label, values in results
        ],
        **extra,
    }


# --- Planning ---------------------------------------------------------------------------


def test_widget_values_are_kept_when_nothing_is_configured(write_widget, source):
    write_widget(start="-PT3H", end="P0D", period=60, width=649, height=200, timezone="+0100")
    job = jobs_for(source, Settings())[0][0]
    assert (job.start, job.end, job.region) == (NOW - timedelta(hours=3), NOW, "us-east-1")
    assert job.definition["start"] == "2026-01-15T09:00:00.000Z"
    assert job.definition["end"] == "2026-01-15T12:00:00.000Z"
    assert {k: job.definition[k] for k in ("period", "width", "height", "timezone", "stat")} == {
        "period": 60, "width": 649, "height": 200, "timezone": "+0100", "stat": "Average",
    }  # fmt: skip


def test_defaults_match_cloudwatch_when_widget_is_minimal(write_widget, source):
    write_widget()
    job = jobs_for(source, Settings())[0][0]
    assert job.end - job.start == timedelta(hours=3)
    assert job.definition["period"] == 300
    assert "width" not in job.definition


def test_configured_values_replace_widget_values(write_widget, source):
    write_widget(start="-PT3H", period=60, stat="Sum")
    settings = Settings(
        duration_hours=48, period=300, width=800, height=250,
        timezone="Asia/Kathmandu", default_statistic="Maximum",
    )  # fmt: skip
    job = jobs_for(source, settings)[0][0]
    assert job.end - job.start == timedelta(hours=48)
    assert (job.definition["period"], job.definition["width"]) == (300, 800)
    assert job.definition["timezone"] == "+0545"
    assert job.definition["stat"] == "Sum", "the default statistic must not replace the widget's"


@pytest.mark.parametrize(
    ("age", "period", "expected"),
    [
        (timedelta(hours=2), 10, 10),
        (timedelta(hours=4), 10, 60),
        (timedelta(days=14), 60, 60),
        (timedelta(days=16), 60, 300),
        (timedelta(days=16), 420, 600),
        (timedelta(days=64), 300, 3600),
    ],
)
def test_period_follows_cloudwatch_retention(age, period, expected):
    assert usable_period(period, NOW - age, NOW) == expected


def test_metric_level_period_follows_retention_too(write_widget, source):
    write_widget(metrics=[[*CPU, {"period": 60}]])
    job = jobs_for(source, Settings(duration_hours=24 * 30))[0][0]
    assert job.definition["metrics"][0][-1]["period"] == 300


def test_regions(write_widget, source):
    write_widget("everywhere.json")
    write_widget("pinned.json", region="eu-west-1")
    jobs, skipped = jobs_for(source, Settings(regions=("us-east-1", "ap-south-1")))
    assert [(j.widget.name, j.region) for j in jobs] == [
        ("everywhere", "us-east-1"),
        ("everywhere", "ap-south-1"),
    ]
    assert "belongs to eu-west-1" in skipped[0].message

    jobs, skipped = jobs_for(source, Settings())
    assert {(j.widget.name, j.region) for j in jobs} == {
        ("everywhere", "us-east-1"),
        ("pinned", "eu-west-1"),
    }
    assert skipped == []


def test_placeholders_are_skipped_unless_allowed(write_widget, source):
    write_widget(metrics=[["AWS/EC2", "CPUUtilization", "InstanceId", "your-instance-id"]])
    jobs, skipped = jobs_for(source, Settings())
    assert jobs == []
    assert "your-instance-id" in skipped[0].message
    assert len(jobs_for(source, Settings(), allow_placeholders=True)[0]) == 1


# --- Export -----------------------------------------------------------------------------


def test_request_and_statistics(write_widget, source, clients):
    write_widget(
        metrics=[
            [*CPU, {"label": "CPU", "id": "cpu"}],
            ["AWS/EC2", "NetworkIn", "InstanceId", "i-1", {"stat": "Sum", "visible": False}],
            [{"expression": "cpu * 2", "label": "Double"}],
        ],
        yAxis={"left": {"label": "Percent"}},
    )
    job = jobs_for(source, Settings())[0][0]
    stub = clients.stub("cloudwatch")
    stub.add_response(
        "get_metric_widget_image",
        {"MetricWidgetImage": PNG},
        {"MetricWidget": json.dumps(job.definition), "OutputFormat": "png"},
    )
    metric = {
        "Namespace": "AWS/EC2",
        "MetricName": "CPUUtilization",
        "Dimensions": [{"Name": "InstanceId", "Value": "i-1"}],
    }
    request = {
        "MetricDataQueries": [
            {
                "Id": "cpu",
                "ReturnData": True,
                "Label": "CPU",
                "MetricStat": {"Metric": metric, "Period": 300, "Stat": "Average"},
            },
            {
                "Id": "auto0",
                "ReturnData": False,
                "MetricStat": {
                    "Metric": {**metric, "MetricName": "NetworkIn"},
                    "Period": 300,
                    "Stat": "Sum",
                },
            },
            {
                "Id": "auto1",
                "ReturnData": True,
                "Label": "Double",
                "Expression": "cpu * 2",
                "Period": 300,
            },
        ],
        "StartTime": job.start,
        "EndTime": job.end,
        "ScanBy": "TimestampAscending",
    }
    stub.add_response(
        "get_metric_data", data(("cpu", "CPU", [1.0, 2.0]), NextToken="more"), request
    )
    stub.add_response(
        "get_metric_data",
        data(("cpu", "CPU", [6.0]), ("auto1", "Double", [])),
        {**request, "NextToken": "more"},
    )

    result = export_widgets([job], clients)[0]
    assert (result.status, result.image) == (EXPORTED, PNG)
    cpu, double = result.series
    assert (cpu.minimum, cpu.mean, cpu.maximum, cpu.latest, cpu.total) == (1, 3, 6, 6, None)
    assert (cpu.datapoints, cpu.expected, cpu.unit) == (3, 36, "Percent")
    assert (double.statistic, double.datapoints, double.minimum) == ("Expression", 0, None)


def test_zero_is_not_missing_and_sum_has_a_total(write_widget, source, clients):
    write_widget(stat="Sum")
    stub = clients.stub("cloudwatch")
    stub.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    stub.add_response("get_metric_data", data(("auto0", "Errors", [0.0, 0.0])))
    series = export_widgets(jobs_for(source, Settings())[0], clients)[0].series[0]
    assert (series.minimum, series.total, series.datapoints) == (0, 0, 2)


def test_metric_region_option_uses_that_region(write_widget, source, clients):
    write_widget(metrics=[CPU, [*CPU, {"region": "eu-west-1"}]])
    local = clients.stub("cloudwatch")
    local.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    local.add_response("get_metric_data", data(("auto0", "here", [1.0])))
    remote = clients.stub("cloudwatch", "eu-west-1")
    remote.add_response("get_metric_data", data(("auto1", "there", [2.0])))
    series = export_widgets(jobs_for(source, Settings())[0], clients)[0].series
    assert [(s.label, s.latest) for s in series] == [("here", 1), ("there", 2)]


def test_one_failure_does_not_stop_the_rest(write_widget, source, clients):
    write_widget("a.json")
    write_widget("b.json")
    write_widget("c.json")
    stub = clients.stub("cloudwatch")
    stub.add_client_error("get_metric_widget_image", "ValidationError", "bad widget")
    stub.add_response("get_metric_widget_image", {"MetricWidgetImage": b"<html>"})
    stub.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    results = export_widgets(jobs_for(source, Settings())[0], clients, include_statistics=False)
    assert [r.status for r in results] == [FAILED, FAILED, EXPORTED]
    assert results[0].message == "ValidationError: bad widget"
    assert "did not return a PNG" in results[1].message


@pytest.mark.parametrize("status", ["Forbidden", "InternalError"])
def test_statistics_errors_keep_the_image(write_widget, source, clients, status):
    write_widget("a.json")
    write_widget("b.json")
    stub = clients.stub("cloudwatch")
    stub.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    stub.add_client_error("get_metric_data", "AccessDenied", "account 123456789012 denied")
    stub.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    response = data(("auto0", "CPU", []))
    response["MetricDataResults"][0]["StatusCode"] = status
    stub.add_response("get_metric_data", response)
    denied, refused = export_widgets(jobs_for(source, Settings())[0], clients)
    assert denied.status == refused.status == EXPORTED
    assert denied.statistics_error == "AccessDenied: account ************ denied"
    assert status in refused.statistics_error


def test_rejected_identity_skips_only_that_region(write_widget, source, clients):
    write_widget("a.json")
    write_widget("b.json")
    settings = Settings(regions=("us-east-1", "me-south-1"))
    good = clients.stub("cloudwatch")
    good.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    good.add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    clients.stub("cloudwatch", "me-south-1").add_client_error(
        "get_metric_widget_image", "InvalidClientTokenId", "token is invalid"
    )
    results = export_widgets(jobs_for(source, settings)[0], clients, include_statistics=False)
    assert [r.status for r in results] == [EXPORTED, FAILED, EXPORTED, FAILED]


def test_time_limit_marks_the_rest_as_failed(write_widget, source, clients):
    write_widget("a.json")
    write_widget("b.json")
    clients.stub("cloudwatch").add_response("get_metric_widget_image", {"MetricWidgetImage": PNG})
    answers = iter([False, True])
    results = export_widgets(
        jobs_for(source, Settings())[0], clients, False, should_stop=lambda: next(answers)
    )
    assert results[0].status == EXPORTED
    assert "time limit" in results[1].message


def test_requests_are_paced_below_the_api_quota(write_widget, source, clients, monkeypatch):
    waits = []
    monkeypatch.setattr("src.metric_exporter.time.sleep", waits.append)
    monkeypatch.setattr("src.metric_exporter.time.monotonic", lambda: 100.0)
    for name in ("a.json", "b.json"):
        write_widget(name)
        clients.stub("cloudwatch").add_response(
            "get_metric_widget_image", {"MetricWidgetImage": PNG}
        )
    export_widgets(jobs_for(source, Settings())[0], clients, include_statistics=False)
    assert waits == [0.0, pytest.approx(0.05)]


# --- Real client behaviour, with HTTP replaced --------------------------------------------


def http_responses(client, *responses):
    """Answer requests from a list of (status, error code) without a connection."""
    queue = list(responses)
    sent = []

    def answer(request, **_):
        status, code = queue.pop(0)
        sent.append(request)
        headers = {"content-type": "application/json", "x-amzn-query-error": f"{code};Sender"}
        body = json.dumps({"__type": code, "message": "slow down"})
        if client.meta.service_model.metadata["protocol"] == "query":  # older boto3 versions
            body = f"<ErrorResponse><Error><Code>{code}</Code></Error></ErrorResponse>"
        response = AWSResponse(request.url, status, headers, None)
        response._content = body.encode()
        return response

    client.meta.events.register("before-send.cloudwatch.*", answer)
    return sent


def test_throttling_is_retried_with_backoff(write_widget, source, fake_credentials, monkeypatch):
    delays = []
    monkeypatch.setattr("botocore.endpoint.time.sleep", delays.append)
    write_widget()
    clients = AwsClients(Settings(max_attempts=4))
    sent = http_responses(clients.client("cloudwatch", "us-east-1"), *[(400, "Throttling")] * 4)
    result = export_widgets(jobs_for(source, Settings())[0], clients)[0]
    assert len(sent) == 4
    # Botocore waits a random share of 1, 2 and 4 seconds, so only the limits are fixed.
    backoff = [delay for delay in delays if delay]
    assert len(backoff) == 3
    assert all(delay <= limit for delay, limit in zip(backoff, (1, 2, 4), strict=True))
    assert result.status == FAILED
    assert "Throttling" in result.message


def test_validation_errors_are_not_retried(write_widget, source, fake_credentials):
    write_widget()
    clients = AwsClients(Settings())
    sent = http_responses(clients.client("cloudwatch", "us-east-1"), (400, "ValidationError"))
    export_widgets(jobs_for(source, Settings())[0], clients)
    assert len(sent) == 1


def test_missing_credentials_stop_the_run(write_widget, source):
    write_widget()
    with pytest.raises(AwsAuthError, match="credentials"):
        export_widgets(jobs_for(source, Settings())[0], AwsClients(Settings()))


def test_unknown_profile_is_a_configuration_error():
    with pytest.raises(ConfigError, match="nobody"):
        AwsClients(Settings(profile="nobody"))


def test_region_from_environment(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "ap-south-1")
    assert AwsClients(Settings()).default_region == "ap-south-1"


def test_describe_error_masks_account_ids_and_line_breaks():
    text = describe_error(ValueError("arn:aws:iam::123456789012:user/x\nis denied"))
    assert text == "arn:aws:iam::************:user/x is denied"
