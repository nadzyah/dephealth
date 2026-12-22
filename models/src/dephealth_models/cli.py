"""Command line entry points.

Each command is one step of the offline pass: measure, fit, score. A failure
exits non zero with the reason logged as one event, so the scheduled job can be
read from its log alone.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import sys

import duckdb
import structlog

from . import forecast, risk, score
from .config import Settings, configure_logging

log = structlog.get_logger(__name__)


def open_features(settings: Settings) -> duckdb.DuckDBPyConnection:
    if not settings.feature_db.exists():
        raise FileNotFoundError(
            f"no analytical database at {settings.feature_db}, run the pipeline first"
        )
    return duckdb.connect(str(settings.feature_db), read_only=True)


def command_forecast_backtest(arguments: argparse.Namespace, settings: Settings) -> int:
    as_of = dt.date.fromisoformat(arguments.as_of) if arguments.as_of else None
    with open_features(settings) as connection:
        results = forecast.backtest(connection, as_of=as_of, seed=arguments.seed)
    print(json.dumps(results, indent=2))
    return 0


def command_risk_backtest(arguments: argparse.Namespace, settings: Settings) -> int:
    as_of = dt.date.fromisoformat(arguments.as_of) if arguments.as_of else None
    with open_features(settings) as connection:
        results = risk.backtest(connection, as_of=as_of, seed=arguments.seed)
    print(json.dumps(results, indent=2))
    return 0


def command_score(arguments: argparse.Namespace, settings: Settings) -> int:
    if not settings.database_url:
        raise ValueError("MODELS_DATABASE_URL is unset, so there is nowhere to write the scores")
    with open_features(settings) as connection:
        written = score.publish(connection, settings.database_url, seed=arguments.seed)
    print(json.dumps(written, indent=2))
    return 0


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="dephealth-models", description=__doc__)
    root.add_argument("--log-format", choices=("json", "text"), default=None)
    commands = root.add_subparsers(dest="command", required=True)

    backtest = commands.add_parser(
        "forecast-backtest",
        help="fit the forecast to the left of a date and measure it to the right",
    )
    backtest.add_argument("--as-of", default=None, help="default: thirty days before the last day")
    backtest.add_argument("--seed", type=int, default=20261125)
    backtest.set_defaults(handler=command_forecast_backtest)

    risk_backtest = commands.add_parser(
        "risk-backtest",
        help="fit the risk model to the left of a date and follow packages to the right",
    )
    risk_backtest.add_argument(
        "--as-of", default=None, help="default: ninety days before the last day of activity"
    )
    risk_backtest.add_argument("--seed", type=int, default=20261125)
    risk_backtest.set_defaults(handler=command_risk_backtest)

    scoring = commands.add_parser(
        "score",
        help="fit both models and write what they produce to the serving database",
    )
    scoring.add_argument("--seed", type=int, default=20261125)
    scoring.set_defaults(handler=command_score)

    return root


def main(argv: list[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    settings = Settings.from_env()
    configure_logging(arguments.log_format or settings.log_format)
    try:
        return int(arguments.handler(arguments, settings))
    except Exception as failure:
        log.error("command failed", command=arguments.command, error=str(failure))
        return 1


if __name__ == "__main__":
    sys.exit(main())
