# Models

Fits the models the service serves and measures them against their baselines.
Nothing here runs inside a request: a score is read from a table, so response
time does not depend on how long a fit takes.

[The model documentation](../docs/ml.md) covers the data, the design and the
measured results. This file covers running it.

## Inputs and outputs

Everything is read from the analytical tier, the DuckDB database left behind
by `analytics/run.sh`, where the aggregation is already done. One row per
package crosses into Python.

`score` writes what the models produce to the serving database named by
`MODELS_DATABASE_URL`: the models themselves and their held out metrics to
`model` and `model_metric`, a forecast per package to `adoption_forecast`, a
cessation probability to `maintenance_risk` and the decomposition of each one
to `risk_factor`, followed by a rebuild of the serving snapshot.

The whole pass is one transaction. A partial write would leave the service
quoting a forecast from one run beside a risk score from another, and a report
generated in between would hold the pair for good, since a stored report is
immutable.

The backtest commands write nothing. They fit, measure and print, which is how
a change to a model is judged before it reaches anything that serves.

`score` expects a serving database whose packages came from an ingestion run
over the same sources the analytical tier was built from. Pointed at the
demonstration seed it does the wrong thing quietly: the packages the two have
in common take real figures, the invented ones keep no row under the new
current model, and the fixtures the API tests rely on stop agreeing with
themselves. `make db-reset` puts the seed back.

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

## The maintenance risk model

Time until development ceases, which is right censored: a package still active
when the window closes has not been observed to survive, only to have lasted
this long, and calling it healthy would assert something the data does not
hold. So the target is a time and an indicator rather than a label, and the
fit is penalised Cox proportional hazards.

Cessation is defined as a gap of thirty days with no development event, inside
a follow up of ninety. That is shorter than the abandonment rule the serving
schema applies, because the event history is a hundred and eighty days and the
abandonment rule is a hundred and eighty days of silence, so no abandonment can
be watched from beginning to end. [The model
documentation](../docs/ml.md#cessation-and-abandonment) sets out what
follows from that.

The baseline is the strongest single factor, days since the last event, for
the same reason the forecast has one: a model that cannot beat the obvious
guess has earned nothing.

The panel needs the covariate window and the follow up together, a hundred and
eighty days of `mart.fct_activity_daily`. The pipeline currently retains
thirty, and the command refuses rather than mis-measuring when the series is
too short.

## Commands

```
uv sync                                        # the environment
uv run dephealth-models forecast-backtest      # fit to the left of a date, measure to the right
uv run dephealth-models risk-backtest          # the same, with the survival panel
uv run dephealth-models anomaly-backtest       # plant known anomalies and measure both detectors
uv run dephealth-models score                  # fit both and write what they produce
uv run pytest -q --cov=dephealth_models        # the tests
```

From the repository root, `make models-test` and `make models-coverage` run the
same tests, the second against the coverage gate that continuous integration
enforces.

Configuration is environment only:

| Variable | Default | Description |
| --- | --- | --- |
| `MODELS_FEATURE_DB` | `analytics/data/dephealth.duckdb` | the analytical database to read features from |
| `MODELS_DATABASE_URL` | unset | the serving database, as the ingestion role. Required by `score` and unused by the backtests |
| `MODELS_LOG_FORMAT` | `json` | `json` where a collector reads the log, `text` to read it yourself |

Both backtests take `--as-of` to move the observation date and `--seed` to
change the split.

The log goes to standard error and the measurements to standard output, so a
run can be piped into a file and read as JSON.
