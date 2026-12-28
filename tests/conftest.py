"""Shared fixtures. No test may reach the network or use real credentials."""

import json
import logging
import socket
from datetime import datetime, timezone
from pathlib import Path

import boto3
import pytest
from botocore.stub import Stubber

from src.config import Settings
from src.demo import DemoCloudWatch

NOW = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
PNG = b"\x89PNG\r\n\x1a\nnot a real picture"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch, tmp_path_factory):
    """Hide the developer's AWS setup and configuration, and block connections."""
    for name in list(__import__("os").environ):
        if name.startswith(("AWS_", "CWREPORT_")):
            monkeypatch.delenv(name)
    empty = tmp_path_factory.mktemp("aws") / "none"
    monkeypatch.setenv("AWS_CONFIG_FILE", str(empty))
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", str(empty))
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setattr("src.config.DEFAULT_CONFIG_PATH", empty)

    def refuse(*args, **kwargs):
        raise AssertionError("a test tried to open a network connection")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    yield
    logging.getLogger().setLevel(logging.WARNING)


@pytest.fixture
def fake_credentials(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")


@pytest.fixture
def source(tmp_path):
    directory = tmp_path / "Source"
    directory.mkdir()
    return directory


@pytest.fixture
def write_widget(source):
    """Write a widget file; keyword arguments replace or add top-level fields."""

    def write(name="cpu.json", **fields) -> Path:
        definition = {"metrics": [["AWS/EC2", "CPUUtilization", "InstanceId", "i-1"]], **fields}
        path = source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(definition), encoding="utf-8")
        return path

    return write


@pytest.fixture
def settings(source, tmp_path):
    return Settings(source_dir=source, output_dir=tmp_path / "Output", regions=("us-east-1",))


class StubbedClients:
    """Real boto3 clients whose responses are queued with botocore's Stubber."""

    default_region = "us-east-1"

    def __init__(self):
        self._clients = {}
        self.stubs = {}

    def stub(self, service, region="us-east-1") -> Stubber:
        key = (service, region)
        if key not in self.stubs:
            client = boto3.client(
                service, region, aws_access_key_id="testing", aws_secret_access_key="testing"
            )
            self._clients[key] = client
            self.stubs[key] = Stubber(client)
            self.stubs[key].activate()
        return self.stubs[key]

    def client(self, service, region=None):
        self.stub(service, region or self.default_region)
        return self._clients[service, region or self.default_region]


@pytest.fixture
def clients():
    stubbed = StubbedClients()
    yield stubbed
    for stub in stubbed.stubs.values():
        stub.assert_no_pending_responses()


class RecordingClients:
    """Synthetic CloudWatch data plus S3 and SES doubles that record their calls."""

    default_region = "us-east-1"

    def __init__(self, s3=None, sesv2=None):
        self.others = {"s3": s3, "sesv2": sesv2}
        self.regions = []

    def client(self, service, region=None):
        if service == "cloudwatch":
            self.regions.append(region)
            return DemoCloudWatch(region)
        return self.others[service]
