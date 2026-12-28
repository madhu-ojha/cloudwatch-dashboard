from pathlib import Path

import pytest

from src.config import (
    _FIELDS,
    ConfigError,
    Settings,
    is_valid_period,
    load_settings,
    parse_duration,
)

EXAMPLE = Path(__file__).parent.parent / "config" / "config.example.yaml"


def write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_defaults_need_no_file():
    assert load_settings(env={}) == Settings()
    assert not Settings().upload_to_s3
    assert not Settings().notification_enabled


def test_example_file_is_valid():
    settings = load_settings(EXAMPLE, env={})
    assert settings.regions == ("us-east-1", "ap-south-1")
    assert settings.duration_hours == 24
    assert settings.timezone == "Asia/Kathmandu"
    assert settings.formats == ("png", "html", "pdf")
    assert not settings.upload_to_s3
    assert not settings.notification_enabled


def test_precedence_file_then_environment_then_overrides(tmp_path):
    path = write(tmp_path, "report: {period: 60, width: 500, height: 200}")
    env = {"CWREPORT_PERIOD": "300", "CWREPORT_WIDTH": "700"}
    settings = load_settings(path, env=env, overrides={"period": 3600, "height": None})
    assert (settings.period, settings.width, settings.height) == (3600, 700, 200)


def test_config_path_from_environment(tmp_path):
    path = write(tmp_path, "project: {name: From file}")
    assert load_settings(env={"CWREPORT_CONFIG": str(path)}).project_name == "From file"


def test_empty_values_and_sections_keep_defaults(tmp_path):
    path = write(tmp_path, "project:\nreport: {timezone: null, period: ''}")
    assert load_settings(path, env={}) == Settings()
    assert load_settings(write(tmp_path, ""), env={}) == Settings()


@pytest.mark.parametrize(
    ("text", "hours"),
    [("24h", 24), ("7d", 168), ("90m", 1.5), ("2w", 336), ("12", 12), ("1.5 H", 1.5), (24, 24)],
)
def test_parse_duration(text, hours):
    assert parse_duration(text) == pytest.approx(hours)


@pytest.mark.parametrize("text", ["", "abc", "-5h", "0h", "24x", "500d"])
def test_parse_duration_rejects(text):
    with pytest.raises(ValueError):
        parse_duration(text)


@pytest.mark.parametrize("period", [1, 5, 10, 30, 60, 300, 3600])
def test_valid_periods(period):
    assert is_valid_period(period)


@pytest.mark.parametrize("period", [0, -60, 15, 90, 60.0, True, "60"])
def test_invalid_periods(period):
    assert not is_valid_period(period)


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("report: {colour: red}", "unknown setting"),
        ("nonsense: {a: 1}", "unknown setting"),
        ("aws: {secret_access_key: abc}", "credentials do not belong"),
        ("- a\n- b", "must be a mapping"),
        ("report: 5", "must be a section"),
        ("report: [unclosed", "cannot read"),
        ("report: {period: 45}", "period must be"),
        ("report: {period: five}", "not a whole number"),
        ("report: {width: 2001}", "width must be"),
        ("report: {timezone: Mars/Base}", "not an IANA time zone"),
        ("report: {timezone: ../../etc/passwd}", "not an IANA time zone"),
        ("report: {formats: [docx]}", "unknown report format"),
        ("report: {include_statistics: maybe}", "not true or false"),
        ("aws: {regions: [virginia]}", "not an AWS region"),
        ("aws: {regions: {a: b}}", "expected a list"),
        ("aws: {max_attempts: 0}", "max_attempts"),
        ("project: {name: [a]}", "single value"),
        ("logging: {level: LOUD}", "log level"),
        ("storage: {upload_to_s3: true}", "bucket_name"),
        ("storage: {upload_to_s3: true, bucket_name: my-bucket, prefix: ../x}", "'..'"),
        (
            "storage: {upload_to_s3: true, bucket_name: b-1, presigned_url_expiry_seconds: 700000}",
            "7 days",
        ),
        ("notification: {enabled: true}", "notification.sender"),
        (
            "notification: {enabled: true, sender: a@example.com, recipients: [nobody]}",
            "not an email address",
        ),
        (
            "notification: {enabled: true, sender: a@example.com, recipients: [b@example.com],"
            " max_attachment_mb: 40}",
            "max_attachment_mb",
        ),
    ],
)
def test_invalid_files(tmp_path, text, message):
    with pytest.raises(ConfigError, match=message):
        load_settings(write(tmp_path, text), env={})


def test_python_objects_in_yaml_are_refused(tmp_path):
    path = write(tmp_path, "project: {name: !!python/object/apply:os.getcwd []}")
    with pytest.raises(ConfigError, match="cannot read"):
        load_settings(path, env={})


def test_too_many_recipients():
    recipients = ",".join(f"user{n}@example.com" for n in range(51))
    env = {
        "CWREPORT_NOTIFICATION_ENABLED": "yes",
        "CWREPORT_SENDER": "a@example.com",
        "CWREPORT_RECIPIENTS": recipients,
    }
    with pytest.raises(ConfigError, match="at most 50"):
        load_settings(env=env)


def test_missing_file(tmp_path):
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path / "absent.yaml", env={})


def test_bad_environment_value_names_the_variable():
    with pytest.raises(ConfigError, match="CWREPORT_PERIOD"):
        load_settings(env={"CWREPORT_PERIOD": "often"})


def test_every_setting_is_documented():
    readme = (EXAMPLE.parent.parent / "README.md").read_text(encoding="utf-8")
    for field, (section, key, _) in _FIELDS.items():
        assert f"`CWREPORT_{field.upper()}`" in readme
        assert f"`{section}.{key}`" in readme
