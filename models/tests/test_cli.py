import json

import pytest

from dephealth_models import cli
from dephealth_models.config import Settings, configure_logging


def test_settings_fall_back_to_the_pipeline_database(monkeypatch):
    monkeypatch.delenv("MODELS_FEATURE_DB", raising=False)
    monkeypatch.delenv("MODELS_DATABASE_URL", raising=False)
    settings = Settings.from_env()

    assert settings.feature_db.name == "dephealth.duckdb"
    assert settings.database_url is None
    assert settings.log_format == "json"


def test_settings_are_read_from_the_environment(monkeypatch):
    monkeypatch.setenv("MODELS_FEATURE_DB", "/tmp/elsewhere.duckdb")
    monkeypatch.setenv("MODELS_DATABASE_URL", "postgres://localhost/x")
    monkeypatch.setenv("MODELS_LOG_FORMAT", "text")
    settings = Settings.from_env()

    assert str(settings.feature_db) == "/tmp/elsewhere.duckdb"
    assert settings.database_url == "postgres://localhost/x"
    assert settings.log_format == "text"


def test_logging_accepts_both_forms():
    configure_logging("json")
    configure_logging("text")


def test_a_missing_analytical_database_is_reported_rather_than_crashed(monkeypatch, tmp_path):
    monkeypatch.setenv("MODELS_FEATURE_DB", str(tmp_path / "absent.duckdb"))
    assert cli.main(["forecast-backtest"]) == 1


def test_the_backtest_prints_its_measurements(monkeypatch, capsys, analytical_database_path):
    monkeypatch.setenv("MODELS_FEATURE_DB", str(analytical_database_path))

    assert cli.main(["--log-format", "text", "forecast-backtest"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["model"]["test"]["smape"] >= 0


def test_an_unknown_command_is_refused():
    with pytest.raises(SystemExit):
        cli.main(["no-such-command"])


def test_the_risk_backtest_prints_its_measurements(monkeypatch, capsys, activity_database_path):
    monkeypatch.setenv("MODELS_FEATURE_DB", str(activity_database_path))

    assert cli.main(["--log-format", "text", "risk-backtest"]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["model"]["test"]["concordance_index"] > 0.5
    assert printed["definition"]["cessation_gap_days"] == 30


def test_scoring_without_a_destination_is_refused(monkeypatch, tmp_path):
    """The database is optional while fitting and required to write, so the
    absence is reported rather than discovered part way through a pass."""

    features = tmp_path / "features.duckdb"
    features.touch()
    monkeypatch.setenv("MODELS_FEATURE_DB", str(features))
    monkeypatch.delenv("MODELS_DATABASE_URL", raising=False)

    assert cli.main(["score"]) == 1


def test_the_anomaly_backtest_runs_and_reports(monkeypatch, capsys, analytical_database_path):
    """The measurement plants anomalies in a copy, so this command opens the
    analytical database for writing where the others do not."""

    monkeypatch.setenv("MODELS_FEATURE_DB", str(analytical_database_path))

    assert cli.main(["anomaly-backtest", "--packages", "40", "--multiplier", "8"]) == 0

    reported = json.loads(capsys.readouterr().out)
    assert reported["packages"]["planted"] > 0
    assert "detection_recall" in reported["model"]
    assert "detection_recall" in reported["baseline"]


def test_a_missing_analytical_database_is_reported_rather_than_opened(monkeypatch, tmp_path):
    monkeypatch.setenv("MODELS_FEATURE_DB", str(tmp_path / "absent.duckdb"))

    assert cli.main(["anomaly-backtest"]) == 1
