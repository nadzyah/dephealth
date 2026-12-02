# Models

Fits the two models the service serves and writes their output to the tables
that serve them. Nothing here runs inside a request: a score is read from a
table, so response time does not depend on how long a fit takes.

## What it reads and writes

Features come from the analytical tier, the DuckDB database left behind by
`analytics/run.sh`, where the trailing windows are already derived. Scores go
to Postgres as the ingestion role, into `model`, `model_metric`,
`adoption_forecast`, `maintenance_risk` and `risk_factor`.

## The adoption forecast

One model over every package rather than one per package, because the registry
publishes a trailing window of daily downloads, 92 days in the dump of
2026-11-25, which is far too short to fit a series of its own and ample across
the thirty thousand packages that average at least one download a day.

The quantity forecast is downloads in the thirty days after the date of
assessment. The baseline is seasonal naive, the thirty days before it repeated,
and it is stored as a model row of its own so that one metric table measures
both sides of the comparison.

Thirty days is also the horizon the forecast is served at, because it is the
only horizon that can be measured: a backtest needs the horizon to fit inside
the published window alongside the history the model reads, and 92 days holds
62 days of history and 30 days of measurement.

## Commands

```
uv sync                                        # the environment
uv run dephealth-models forecast-backtest      # fit to the left of a date, measure to the right
uv run pytest -q --cov=dephealth_models        # the tests
```

Configuration is environment only:

| Variable | Default | Meaning |
| --- | --- | --- |
| `MODELS_FEATURE_DB` | `analytics/data/dephealth.duckdb` | the analytical database to read features from |
| `MODELS_DATABASE_URL` | unset | the serving database to write scores to, as the ingestion role |
| `MODELS_LOG_FORMAT` | `json` | `json` where a collector reads the log, `text` to read it yourself |

The log goes to standard error and the measurements to standard output, so a
run can be piped into a file and read as JSON.
