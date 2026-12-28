"""S3 uploads and SES notifications."""

import dataclasses
import email
import email.policy
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from botocore.stub import ANY

from src.report_model import PARTIAL, SUCCESS
from src.runner import run_report
from src.s3_uploader import is_run_complete, run_prefix, upload_files
from tests.conftest import NOW, RecordingClients

PREFIX = "reports/prod/2026/01/15/run-1/"


def client_error(code, operation="PutObject"):
    return ClientError({"Error": {"Code": code, "Message": "no"}}, operation)


@pytest.fixture
def s3_settings(settings):
    return dataclasses.replace(
        settings, environment="prod", upload_to_s3=True, bucket_name="reports-bucket"
    )


@pytest.fixture
def mail_settings(settings):
    return dataclasses.replace(
        settings,
        notification_enabled=True,
        sender="reports@example.com",
        recipients=("a@example.com", "b@example.com"),
    )


def run(settings, clients):
    return run_report(settings, clients, window_end=NOW, run_id="run-1")


def sent_message(ses):
    request = ses.send_email.call_args.kwargs
    return request, email.message_from_bytes(
        request["Content"]["Raw"]["Data"], policy=email.policy.default
    )


def test_prefix_uses_utc_and_safe_names(s3_settings):
    assert run_prefix(s3_settings, "run-1", NOW) == PREFIX
    odd = dataclasses.replace(s3_settings, prefix="//team a/", environment="../x y")
    assert run_prefix(odd, "r", NOW) == "team a/x-y/2026/01/15/r/"


def test_upload_sets_type_and_encryption(tmp_path, s3_settings, clients):
    files = []
    for name in ("a.png", "b.html", "c.pdf"):
        path = tmp_path / name
        path.write_bytes(b"x")
        files.append(path)
    stub = clients.stub("s3")
    types = ("image/png", "text/html; charset=utf-8", "application/pdf")
    for path, content_type in zip(files, types, strict=True):
        stub.add_response(
            "put_object",
            {},
            {
                "Bucket": "reports-bucket", "Key": PREFIX + path.name, "Body": ANY,
                "ContentType": content_type, "ServerSideEncryption": "AES256",
            },
        )  # fmt: skip
    uploaded, errors = upload_files(clients.client("s3"), files, s3_settings, PREFIX)
    assert (len(uploaded), errors) == (3, [])


def test_kms_key_and_partial_upload_failure(write_widget, s3_settings):
    write_widget()
    s3 = MagicMock()
    s3.put_object.side_effect = [{}, client_error("AccessDenied"), {}]
    settings = dataclasses.replace(s3_settings, kms_key_id="alias/reports")
    report = run(settings, RecordingClients(s3))
    assert s3.put_object.call_args.kwargs["SSEKMSKeyId"] == "alias/reports"
    assert s3.put_object.call_args.kwargs["ServerSideEncryption"] == "aws:kms"
    assert report.status == PARTIAL
    assert report.s3_location == f"s3://reports-bucket/{PREFIX}"
    assert "AccessDenied" in report.delivery_errors[0]


def test_network_failure_keeps_local_files(write_widget, s3_settings):
    write_widget()
    s3 = MagicMock()
    s3.put_object.side_effect = EndpointConnectionError(endpoint_url="https://s3")
    report = run(s3_settings, RecordingClients(s3))
    assert report.status == PARTIAL
    assert report.s3_location == ""
    assert len(report.delivery_errors) == 3
    assert all(path.exists() for path in report.files)


def test_presigned_links_are_not_logged(write_widget, s3_settings, caplog):
    write_widget()
    caplog.set_level("DEBUG")
    s3 = MagicMock()
    s3.generate_presigned_url.side_effect = lambda *_, Params, ExpiresIn: (
        f"https://signed/{Params['Key']}?e={ExpiresIn}"
    )
    settings = dataclasses.replace(
        s3_settings, presigned_urls=True, presigned_url_expiry_seconds=600
    )
    report = run(settings, RecordingClients(s3))
    assert sorted(report.links) == ["report-run-1.html", "report-run-1.pdf"]
    assert report.links["report-run-1.pdf"].endswith("?e=600")
    assert "https://signed" not in caplog.text


def test_presign_failure_is_reported(write_widget, s3_settings):
    write_widget()
    s3 = MagicMock()
    s3.generate_presigned_url.side_effect = client_error("Broken")
    report = run(dataclasses.replace(s3_settings, presigned_urls=True), RecordingClients(s3))
    assert "Broken" in report.delivery_errors[0]


def test_run_marker(s3_settings, clients):
    stub = clients.stub("s3")
    stub.add_client_error("head_object", "404", "Not Found", 404)
    stub.add_response("head_object", {})
    stub.add_client_error("head_object", "403", "Forbidden", 403)
    client = clients.client("s3")
    assert not is_run_complete(client, s3_settings, PREFIX)
    assert is_run_complete(client, s3_settings, PREFIX)
    with pytest.raises(ClientError):
        is_run_complete(client, s3_settings, PREFIX)


def test_email_with_attachment(write_widget, mail_settings, source):
    write_widget()
    (source / "bad.json").write_text("{")
    ses = MagicMock()
    report = run(mail_settings, RecordingClients(sesv2=ses))
    request, message = sent_message(ses)
    assert request["FromEmailAddress"] == "reports@example.com"
    assert request["Destination"] == {"ToAddresses": ["a@example.com", "b@example.com"]}
    assert "report partial" in message["Subject"]
    body = message.get_body().get_content()
    assert "1 of 2 graphs was collected" in body
    assert "bad.json: invalid JSON" in body
    attachment = next(message.iter_attachments())
    assert attachment.get_filename() == "report-run-1.pdf"
    assert attachment.get_content().startswith(b"%PDF")
    assert report.status == PARTIAL


@pytest.mark.parametrize(
    ("change", "note"),
    [
        ({"max_attachment_mb": 0.001}, "The PDF was not attached"),
        ({"formats": ("html",)}, "PDF format is not enabled"),
        ({"attach_pdf": False}, ""),
    ],
)
def test_email_without_attachment(write_widget, mail_settings, change, note):
    write_widget()
    ses = MagicMock()
    run(dataclasses.replace(mail_settings, **change), RecordingClients(sesv2=ses))
    message = sent_message(ses)[1]
    assert list(message.iter_attachments()) == []
    assert note in message.get_body().get_content()


def test_email_contains_links_and_location(write_widget, mail_settings):
    write_widget()
    s3, ses = MagicMock(), MagicMock()
    s3.generate_presigned_url.return_value = "https://signed/report"
    settings = dataclasses.replace(
        mail_settings, upload_to_s3=True, bucket_name="reports-bucket", presigned_urls=True
    )
    run(settings, RecordingClients(s3, ses))
    body = sent_message(ses)[1].get_body().get_content()
    assert "https://signed/report" in body
    assert "expire after 60 minutes" in body
    assert "s3://reports-bucket/reports/default/2026/01/15/run-1/" in body


def test_email_failure_makes_the_run_partial(write_widget, mail_settings):
    write_widget()
    ses = MagicMock()
    ses.send_email.side_effect = client_error("MessageRejected", "SendEmail")
    report = run(mail_settings, RecordingClients(sesv2=ses))
    assert report.status == PARTIAL
    assert "MessageRejected" in report.delivery_errors[0]


def test_nothing_is_delivered_by_default(write_widget, settings):
    write_widget()
    s3, ses = MagicMock(), MagicMock()
    assert run(settings, RecordingClients(s3, ses)).status == SUCCESS
    assert s3.mock_calls == ses.mock_calls == []
