import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

import lambda_function
from src.config import ConfigError
from tests.conftest import RecordingClients

EVENT = {"schedule_name": "daily", "scheduled_time": "2026-01-15T12:00:00Z", "duration": "24h"}
PREFIX = "reports/prod/2026/01/15/daily-20260115T120000Z/"


def context(milliseconds=600_000):
    return SimpleNamespace(get_remaining_time_in_millis=lambda: milliseconds)


@pytest.fixture
def s3():
    client = MagicMock()
    client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
    return client


@pytest.fixture
def ses():
    return MagicMock()


@pytest.fixture(autouse=True)
def deployment(monkeypatch, tmp_path, source, write_widget, s3, ses):
    write_widget()
    temporary = tmp_path / "tmp"
    temporary.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    monkeypatch.setenv("CWREPORT_SOURCE_DIR", str(source))
    monkeypatch.setenv("CWREPORT_ENVIRONMENT", "prod")
    monkeypatch.setenv("CWREPORT_UPLOAD_TO_S3", "true")
    monkeypatch.setenv("CWREPORT_BUCKET_NAME", "reports-bucket")
    clients = RecordingClients(s3, ses)
    monkeypatch.setattr(lambda_function, "AwsClients", lambda settings: clients)
    return temporary


def uploaded(s3):
    return [call.kwargs["Key"] for call in s3.put_object.call_args_list]


def test_scheduled_run(s3, deployment):
    result = lambda_function.lambda_handler(EVENT, context())
    assert result["status"] == "success"
    assert result["s3_location"] == f"s3://reports-bucket/{PREFIX}"
    assert uploaded(s3)[-1] == PREFIX + "_complete"
    assert PREFIX + "report-daily-20260115T120000Z.pdf" in uploaded(s3)
    assert list(deployment.iterdir()) == [], "temporary files must be removed"


def test_duplicate_event_is_ignored(s3):
    s3.head_object.side_effect = None
    assert lambda_function.lambda_handler(EVENT, context())["status"] == "duplicate"
    assert uploaded(s3) == []


def test_retry_reuses_the_same_keys(s3):
    lambda_function.lambda_handler(EVENT, context())
    first = uploaded(s3)
    s3.put_object.reset_mock()
    lambda_function.lambda_handler(EVENT, context())
    assert uploaded(s3) == first


def test_empty_event_makes_a_manual_run():
    result = lambda_function.lambda_handler(None, context())
    assert result["run_id"].startswith("manual-")


def test_service_filter(write_widget, s3):
    write_widget("rds/db.json", metrics=[["AWS/RDS", "CPUUtilization"]])
    result = lambda_function.lambda_handler({**EVENT, "services": ["rds"]}, context())
    assert result["exported"] == 1
    assert any("rds-db" in key for key in uploaded(s3))


def test_no_graphs_raises_so_that_lambda_retries(s3, deployment):
    with pytest.raises(RuntimeError, match="collected no graphs"):
        lambda_function.lambda_handler(EVENT, context(milliseconds=1000))
    assert PREFIX + "_complete" not in uploaded(s3)
    assert list(deployment.iterdir()) == []


def test_failed_upload_raises(s3):
    s3.put_object.side_effect = ClientError({"Error": {"Code": "NoSuchBucket"}}, "PutObject")
    with pytest.raises(RuntimeError, match="could not be delivered"):
        lambda_function.lambda_handler(EVENT, context())


def test_email_only(monkeypatch, ses):
    monkeypatch.setenv("CWREPORT_UPLOAD_TO_S3", "false")
    with pytest.raises(ConfigError, match="enable S3 upload or email"):
        lambda_function.lambda_handler(EVENT, context())
    monkeypatch.setenv("CWREPORT_NOTIFICATION_ENABLED", "true")
    monkeypatch.setenv("CWREPORT_SENDER", "a@example.com")
    monkeypatch.setenv("CWREPORT_RECIPIENTS", "b@example.com")
    assert lambda_function.lambda_handler(EVENT, context())["status"] == "success"
    ses.send_email.side_effect = ClientError({"Error": {"Code": "Rejected"}}, "SendEmail")
    with pytest.raises(RuntimeError, match="could not be delivered"):
        lambda_function.lambda_handler(EVENT, context())


def test_scheduled_time_formats():
    parse = lambda_function._scheduled_time
    assert parse({"scheduled_time": "2026-01-15T12:00:00"}).tzinfo is not None
    with pytest.raises(ConfigError, match="ISO 8601"):
        parse({"scheduled_time": "<aws.scheduler.scheduled-time>"})


def test_handler_uses_only_packaged_modules():
    text = Path(lambda_function.__file__).read_text(encoding="utf-8")
    assert "import main" not in text
