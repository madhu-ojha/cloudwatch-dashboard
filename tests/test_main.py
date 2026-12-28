import json
import logging
import subprocess
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

import main
from src.config import load_settings
from tests.conftest import RecordingClients

ROOT = Path(__file__).parent.parent


@pytest.fixture
def no_aws(monkeypatch):
    """Fail the test if any AWS client is created."""
    monkeypatch.setattr(
        "src.aws_client.AwsClients.client", MagicMock(side_effect=AssertionError("AWS was used"))
    )


@pytest.fixture
def arguments(source, tmp_path):
    return ["--source-dir", str(source), "--output-dir", str(tmp_path / "Output")]


def parse(*argv):
    return load_settings(env={}, overrides=main._overrides(main.build_parser().parse_args(argv)))


def test_options_become_settings():
    settings = parse(
        "--region", "us-east-1", "--region", "ap-south-1,eu-west-1", "--profile", "dev",
        "--duration", "7d", "--period", "60", "--timezone", "Asia/Kathmandu", "--service", "EC2",
        "--format", "pdf", "--format", "html,png", "--no-statistics", "--source-dir", "S",
        "--output-dir", "O", "--log-level", "debug",
    )  # fmt: skip
    assert settings.regions == ("us-east-1", "ap-south-1", "eu-west-1")
    assert (settings.profile, settings.duration_hours, settings.period) == ("dev", 168, 60)
    assert (settings.services, settings.formats) == (("ec2",), ("pdf", "html", "png"))
    assert (settings.include_statistics, settings.log_level) == (False, "DEBUG")
    assert (settings.source_dir, settings.output_dir) == (Path("S"), Path("O"))


def test_no_options_change_nothing():
    assert parse() == load_settings(env={})


@pytest.mark.parametrize(
    "argv",
    [
        ["--duration", "soon"],
        ["--format", "docx"],
        ["--period", "often"],
        ["--log-level", "loud"],
        ["--demo", "--dry-run"],
        ["--demo", "--upload-s3"],
        ["--unknown"],
    ],
)
def test_bad_arguments_exit_with_2(argv, capsys):
    with pytest.raises(SystemExit) as stop:
        main.main(argv)
    assert stop.value.code == main.EXIT_USAGE
    assert "error:" in capsys.readouterr().err


def test_bad_values_are_reported_as_configuration_errors(caplog, arguments):
    assert main.main([*arguments, "--period", "45"]) == main.EXIT_USAGE
    assert "period must be" in caplog.text


def test_validate(write_widget, source, arguments, capsys, no_aws):
    write_widget("good.json", view="gauge")
    write_widget("todo.json", metrics=[["AWS/EC2", "X", "InstanceId", "your-instance-id"]])
    assert main.main([*arguments, "--validate"]) == main.EXIT_SUCCESS
    output = capsys.readouterr().out
    assert "replace your-instance-id" in output
    assert "'gauge' is not documented" in output
    (source / "bad.json").write_text("{")
    assert main.main([*arguments, "--validate"]) == main.EXIT_USAGE
    assert "INVALID" in capsys.readouterr().out


def test_dry_run_makes_no_calls_and_writes_nothing(
    write_widget, arguments, tmp_path, capsys, no_aws, monkeypatch
):
    write_widget("good.json")
    write_widget("todo.json", metrics=[["AWS/EC2", "X", "InstanceId", "your-instance-id"]])
    monkeypatch.setenv("CWREPORT_BUCKET_NAME", "reports-bucket")
    monkeypatch.setenv("CWREPORT_SENDER", "a@example.com")
    monkeypatch.setenv("CWREPORT_RECIPIENTS", "b@example.com")
    code = main.main([*arguments, "--dry-run", "--upload-s3", "--send-email"])
    output = capsys.readouterr().out
    assert code == main.EXIT_SUCCESS
    for text in ("EXPORT   good", "SKIP     todo", "s3://reports-bucket/", "1 recipient"):
        assert text in output
    assert "no AWS Region is set" in output
    assert not (tmp_path / "Output").exists()


def test_dry_run_reports_invalid_and_empty(source, arguments, capsys, no_aws):
    (source / "bad.json").write_text("{")
    assert main.main([*arguments, "--dry-run"]) == main.EXIT_USAGE
    assert "nothing to export" in capsys.readouterr().out


def test_demo_works_without_credentials(tmp_path, no_aws):
    code = main.main(
        ["--demo", "--source-dir", str(ROOT / "Source"), "--output-dir", str(tmp_path)]
    )
    assert code == main.EXIT_SUCCESS
    suffixes = [path.suffix for path in tmp_path.iterdir()]
    assert (suffixes.count(".html"), suffixes.count(".pdf")) == (1, 1)
    assert suffixes.count(".png") == len(list((ROOT / "Source").rglob("*.json")))


def test_exit_codes_and_links(write_widget, source, arguments, monkeypatch, capsys):
    write_widget()
    s3 = MagicMock()
    s3.generate_presigned_url.return_value = "https://signed"
    monkeypatch.setattr(main, "AwsClients", lambda settings: RecordingClients(s3))
    monkeypatch.setenv("CWREPORT_BUCKET_NAME", "reports-bucket")
    monkeypatch.setenv("CWREPORT_PRESIGNED_URLS", "true")
    assert main.main([*arguments, "--upload-s3"]) == main.EXIT_SUCCESS
    assert "https://signed" in capsys.readouterr().out
    (source / "bad.json").write_text("{")
    assert main.main(arguments) == main.EXIT_PARTIAL
    (source / "cpu.json").unlink()
    assert main.main(arguments) == main.EXIT_FAILURE


def test_missing_credentials_exit_code(write_widget, arguments, caplog):
    write_widget()
    assert main.main([*arguments, "--region", "us-east-1"]) == main.EXIT_FAILURE
    assert "credentials are not usable" in caplog.text


def test_unwritable_output(write_widget, source, tmp_path, monkeypatch, caplog):
    write_widget()
    (tmp_path / "file").write_text("")
    monkeypatch.setattr(main, "AwsClients", lambda settings: RecordingClients())
    argv = ["--source-dir", str(source), "--output-dir", str(tmp_path / "file")]
    assert main.main(argv) == main.EXIT_FAILURE
    assert "cannot read or write" in caplog.text


def test_original_workflow_runs_from_a_plain_checkout(tmp_path):
    """``python main.py`` with only a flat Source folder still writes PNGs to ./Output."""
    (tmp_path / "Source").mkdir()
    definition = json.loads((ROOT / "Source" / "cpu-utilization.json").read_text())
    (tmp_path / "Source" / "cpu.json").write_text(json.dumps(definition))
    result = subprocess.run(  # noqa: S603
        [sys.executable, str(ROOT / "main.py"), "--demo"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    assert len(list((tmp_path / "Output").glob("cpu-us-east-1-*.png"))) == 1


def test_library_logs_stay_quiet_at_debug(arguments, write_widget, no_aws):
    write_widget()
    main.main([*arguments, "--validate", "--log-level", "DEBUG"])
    assert logging.getLogger().level == logging.DEBUG
    assert logging.getLogger("botocore").level == logging.WARNING
