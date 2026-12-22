# Models

The models are fitted offline and serve from a table. Nothing is computed
while a request is in flight: a score is read, so response time does not
depend on how long a fit takes.

| Model | Objective | Target | Measure |
| --- | --- | --- | --- |
| Adoption forecast | Expected use over the coming month | Downloads in the 30 days after the assessment | sMAPE against a seasonal naive baseline |
| Maintenance risk | Likelihood that development ceases | Time until development ceases, right censored | Concordance index against the strongest single factor |

The code is `models/`, a package of its own with its own environment, because
it is the only part of the system written in Python. [Its
README](../models/README.md) covers the commands. This document covers the
data, the design, and what the figures mean.

## The Dataset

Everything comes from two public sources and nothing from a vendor.

| Source | Content | Extent as used here |
| --- | --- | --- |
| crates.io database dump | Packages, versions, publication dates, daily downloads | 386,813 packages, 3,812,653 versions, 12,285,370 package-days of downloads |
| GH Archive | Development events on the repository each package names | 13,260,812 events over 2026-05-29 to 2026-11-24, across 139,052 packages |

The registry dump publishes a trailing window of daily downloads rather than
the whole history. In the dump used here it is 92 days, which is the single
most important constraint on the forecast and the reason for most of the
design below.

Linking the two needs a resolution step, because a registry entry names a
repository as free text and an event stream names an owner and a repository.
325,357 packages resolve to a repository that can be matched. The analytical
tier does the resolution and the aggregation. [Its
documentation](analytics.md) describes the layers; what reaches a model is one
row per package.

Development events are of four kinds, and the proportions matter for reading
the coefficients later:

| Kind | Events |
| --- | --- |
| `PushEvent` | 9,298,606 |
| `PullRequestEvent` | 1,703,957 |
| `PullRequestReviewEvent` | 1,189,846 |
| `IssuesEvent` | 1,068,403 |

## Preprocessing

Every aggregate is computed in DuckDB and only one row per package crosses
into Python. The download series alone is twelve million rows, and the point
of the analytical tier is that nothing that large is ever loaded into memory.

### For the forecast

`models/src/dephealth_models/features.py` builds a panel at an observation
date, with trailing windows to its left and the target to its right.

| Step | Description |
| --- | --- |
| Windows | Mean daily downloads over the trailing 7, 28 and 62 days, the standard deviation over 28, the weekday and weekend means over 28, and the count of zero days over 62 |
| Releases | Total releases, releases in the trailing year, and days since the last unyanked release, all as at the observation date |
| Logs | `log1p` of each window mean, because download counts span seven orders of magnitude and an untransformed fit is decided by the largest packages alone |
| Ratios | Short over medium and medium over long as trend, standard deviation over mean as volatility, weekend over weekday as a working pattern. Each is clipped at 10, and a zero denominator reads as 1, which is the absence of a trend rather than an infinite one |
| Filling | A package with no release at all is given a gap longer than the registry has existed, rather than a null the model would have to interpret |
| Target | Mean daily downloads over the 30 days after the observation date, multiplied out to a monthly total. The fit is on `log1p` of it, because the error that matters is relative |

Packages are then withheld on the criteria below, each of which is reported
rather than hidden:

| Criterion | Packages withheld | Rationale |
| --- | --- | --- |
| Fewer than 60 days of history | 161,265 | The same condition the serving schema applies, so a row dropped here is a row served with `insufficient_history` set |
| Under one download a day on average | 111,482 | Predicting zero from zero is not evidence that a model works |

33,059 of 325,339 packages remain. That is a small fraction, and it is the
honest one: the registry's long tail is packages nobody downloads.

### For the risk model

`models/src/dephealth_models/risk.py` builds a survival panel from the daily
activity fact, with a covariate window to the left of the observation date and
a follow up to its right.

| Step | Description |
| --- | --- |
| Covariates | Over the 90 days before the observation date: days since the last event, total events, the sum and the maximum of the daily distinct contributor counts, the share of events that are commits, the mean share held by the busiest contributor, the share of days with any activity at all |
| Releases and age | Days since the last unyanked release, and the age of the package in the registry |
| Logs | `log1p` of every count, each clipped at zero first, because a package registered after the observation date carries a negative age and a log of it is not a number |
| Outcome | The day of the last event inside the follow up, turned into a time and an indicator |

The outcome rule is the part worth stating precisely. A package has **ceased**
at day *t* if its last development event is at *t* and no event follows for 30
days inside the window. A package whose last event falls later than day 60
cannot be shown to have ceased, because the window closes before the silence
is long enough, so it is **censored** at its last event rather than counted
healthy.

104,633 packages, of which 67.9% are observed to cease and the rest are
censored.

## Rationale For A Censored Target

The obvious design is a classifier: label each package abandoned or healthy
and fit to the label. It is wrong here, and the reason is worth setting out
because it drove everything else.

A package that is still active on the last day of the window has not been
observed to survive. It has been observed *so far*. Labelling it healthy
asserts something the data does not contain, and since roughly a third of the
panel is in that state, the assertion is not a rounding error. Survival
analysis exists for exactly this: the target is a pair, a time and an
indicator of whether the time is a failure or the end of observation, and a
package that is censored contributes what it does show, which is that it
lasted at least that long.

It also changes the measure. Accuracy on a label is meaningless when a third
of the labels are manufactured. The concordance index compares pairs that are
genuinely comparable, which means pairs where the earlier of the two was
observed to fail, and skips the rest.

## Cessation And Abandonment

The serving schema defines abandonment as 180 days of consecutive silence, and
`/api/v1/meta` reports that definition to every caller. The risk model uses 30
days inside a 90-day window. These are not the same thing and the difference
is not cosmetic.

The reason is that the event history available is 180 days. An abandonment
under the serving definition takes 180 days of silence to confirm, so
confirming even one requires the silence to start on the first day of the
history. Nothing can be watched from beginning to end, and a model cannot be
fitted to an outcome that never occurs in the data.

So the model targets an observable proxy, cessation of development within a
quarter, and the serving layer keeps the stricter definition for the flag it
publishes. A reviewer should read the risk probability as the chance that work
stops, not as the chance that the package meets the published abandonment
definition. Closing the gap needs a longer event history, which is an
ingestion change and not a modelling one.

## Architecture

### Adoption forecast

One model over every package, not one model per package. The registry
publishes about 90 days, which is far too short to fit a series of its own,
but it is ample across the thirty thousand packages that share the same shape
of behaviour. Cross-sectional learning is what makes the short window usable.

Gradient boosted regression trees, `HistGradientBoostingRegressor`, on the
log of the target:

| Hyperparameter | Value | Rationale |
| --- | --- | --- |
| Loss | Absolute error | The target is heavy tailed and a squared loss would be decided by a handful of enormous packages |
| Iterations | 300, with early stopping on a held-back tenth | Enough to fit, stopped before it memorises |
| Learning rate | 0.08 | |
| Leaves, minimum samples | 31 and 40 | A floor on leaf size, so no rule is learned from a handful of packages |
| L2 | 1.0 | |
| Target transform | `log1p`, inverted with `expm1` | One model has to cover ten downloads a month and a hundred million |

The baseline is seasonal naive, the previous 30 days repeated. It is stored as
a model row of its own, so one metric table measures both sides of the
comparison rather than one side and a remembered number.

### Maintenance risk

Cox proportional hazards, penalised at 0.1, over nine covariates. The penalty
is on because several covariates measure related things, and an unpenalised
fit on them is unstable rather than wrong.

The baseline is the strongest single factor, days since the last event. A
package quiet for longer is the obvious guess at one about to go quiet for
good, and a model that cannot beat that guess has earned nothing.

Packages are divided 60, 20 and 20 per cent by a seeded permutation, so a
package is in the same part on every run and no package is in two parts.

## Measured Results

Both figures come from a backtest: fit to the left of an observation date,
measure to the right of it, never on a row the fit has seen.

### Adoption forecast

Observed at 2026-10-26, with the last published download day 2026-11-25.
19,836 packages to fit, 6,612 to validate, 6,611 to test.

| | sMAPE | MAE | Packages forecast closer than the baseline |
| --- | --- | --- | --- |
| `global_gradient_boosting`, test | **24.82** | 230,360 | **66.4%** |
| `seasonal_naive`, test | 33.24 | 300,996 | |
| `global_gradient_boosting`, validation | 25.24 | 237,476 | 65.7% |
| `seasonal_naive`, validation | 33.41 | 329,575 | |

The win rate is reported because a mean can be carried by a few large
packages. Beating the baseline on two thirds of packages individually is the
stronger claim, and it is the one the KPI is stated in.

### Maintenance risk

Observed at 2026-08-26, with activity from 2026-05-29 to 2026-11-24. 62,780
packages to fit, 20,927 to validate, 20,926 to test.

| | Concordance index | Integrated Brier score |
| --- | --- | --- |
| `cox_proportional_hazards`, test | **0.7917** | 0.1527 |
| `days_since_last_event`, test | 0.7431 | |
| `cox_proportional_hazards`, validation | 0.7897 | 0.1535 |
| `days_since_last_event`, validation | 0.7407 | |

The fitted coefficients, as log hazard ratios, where positive means cessation
sooner:

| Covariate | Coefficient |
| --- | --- |
| `top_contributor_share` | +1.2448 |
| `commit_share` | +0.7515 |
| `log_days_since_last_event` | +0.2440 |
| `log_package_age` | +0.0094 |
| `log_release_gap` | −0.0543 |
| `log_event_count` | −0.0911 |
| `log_contributor_days` | −0.2475 |
| `log_peak_contributors` | −0.4971 |
| `active_day_share` | −0.7448 |

They read the way the domain says they should. The strongest single predictor
of a project stopping is that one person is doing all of it, and the strongest
protection is that work happens on many days rather than in one burst. A high
commit share with little review or issue activity points the same way: a
repository where nobody is talking is one person committing.

Both metrics are implemented in `models/src/dephealth_models/metrics.py`
rather than imported, and both are tested against figures worked by hand. The
concordance index is the censoring-aware form, counting only comparable pairs.
The integrated Brier score is Graf's, weighted by a Kaplan-Meier estimate of
the censoring distribution, which is what stops a model from being flattered
by the packages it kept.

## The Download Anomaly Detector

A third model was built, measured, and is not served. What follows is what it
scored, because a model that did not earn its place is still evidence about
the problem.

**The question has no labels.** A release, an outage, a mirror and a scraper
all appear in a download series as a jump, and neither public source records
which occurred. So the detector is measured against disturbances planted on
purpose: a sample of real series is copied into a temporary table, each
package gets one spike of a known size on a known day, and both detectors are
asked to find them. That measures sensitivity to a disturbance of a given
magnitude, which is a weaker claim than accuracy against real incidents and
is the strongest claim the data supports.

**The model** subtracts the same weekday a week earlier before judging
anything, because a package pulled by continuous integration is quiet at the
weekend and a threshold on the level alone reports every Saturday. The spread
it judges against is a median absolute deviation rather than a standard
deviation, since the spikes being looked for would inflate a standard
deviation enough to hide themselves.

**The baseline** is the obvious thing: how far the day sits from the package's
own mean, in standard deviations, with no seasonality and no robustness.

Comparing two detectors at one threshold compares their thresholds as much as
their judgement, so each is tuned to the same false positive rate on the days
nothing was planted on, and what is compared is how much of the planted set
each recovers there. Measured at a 1 per cent false positive rate over 400
packages and 21,528 package-days, observed at 2026-11-25:

| Disturbance | Model recall | Baseline recall |
| --- | --- | --- |
| 2x | 0.035 | 0.125 |
| 4x | 0.128 | 0.417 |
| 10x | 0.472 | 0.675 |
| 25x | 0.672 | 0.810 |

**The baseline wins at every magnitude, so no anomaly model is marked
current.** The reason is visible in the construction rather than the
arithmetic. Differencing against the previous week doubles the variance of
what is left, and a planted single-day spike has no seasonal structure for
that differencing to exploit, so the model pays the noise and collects none of
the benefit. The seasonal treatment is aimed at a disturbance the planted set
does not contain, a change in the shape of the week rather than in the height
of one day, and it is not measured here because nothing in the sources says
when such a change is real.

One measurement artefact had to be removed before any of this was readable.
Subtracting the previous week makes one disturbance appear twice, at the day
itself and a season later when the lag reaches back to it. Counting the echo
as a false alarm inflated the very tail the threshold is read from, in
proportion to the planted size, so a larger spike made the detector look
worse. The echo is the same planted event seen from the other side and is
excluded from both sides of the comparison.

What this does not establish is that the simple rule is good, only that it is
better than the one built to beat it. Neither is wired to a serving table, so
no anomaly reaches the API.

## Score Attribution

A risk score that cannot be taken apart is a number a reader has to trust. The
detail view shows what each factor contributed to the score beside it, and the
contributions are exact rather than estimated.

A Cox model is linear in its covariates: the log partial hazard of a package
is the sum of beta_i x_i over the covariates. For a linear model the Shapley
value of covariate i has a closed form,

```
phi_i = beta_i * (x_i - E[x_i])
```

with the expectation taken over the packages the model was fitted on. There is
nothing to sample and nothing to approximate, so the usual reasons to reach
for SHAP or LIME do not arise: both estimate this quantity, and here it can be
computed. The contributions sum to the log partial hazard of the package less
the average one, which is what makes the decomposition add up to the score it
explains rather than merely rank alongside it. The test suite asserts that
identity rather than describing it.

The reference is the training distribution rather than the packages being
scored together, so a package's explanation does not change according to which
other packages happened to be assessed in the same report.

Each contribution is stored under a code from `risk_factor_catalogue`, which
is reference data with a label and a description. A factor therefore has to be
describable in words before it can be shown, and the foreign key makes that a
condition of writing the score rather than a convention.

Two catalogue entries disagree with the fitted coefficients about direction.
`commit_share` is recorded as lowering risk, on the reasoning that a
repository where only issues move is being answered rather than developed, and
the fit gives it a positive coefficient. `release_gap` is recorded as raising
risk and the fit gives it a small negative one. The catalogue states a prior
and the coefficient states what the data showed, and where they disagree the
data is reported. Reconciling the two is outstanding.

## Usage

The package manages its own environment with `uv`.

```fish
cd models
uv sync
```

| Command | Description |
| --- | --- |
| `uv run dephealth-models forecast-backtest` | Fits the forecast to the left of a date and measures it to the right, against the baseline |
| `uv run dephealth-models risk-backtest` | The same for the risk model, with the survival panel and both measures |
| `uv run dephealth-models anomaly-backtest` | Plants disturbances of a known size and measures what each detector recovers |
| `uv run dephealth-models score` | Fits the forecast and the risk model and writes what they produce to the serving database |
| `uv run pytest -q --cov=dephealth_models` | The test suite, with coverage |

The backtests take `--as-of` to move the observation date and `--seed` to
change the split. Every command prints its result as JSON on standard output
and logs as JSON on standard error, so a run can be piped into a file and read
either way.

`score` is the path from a fit to a served figure. It writes the models and
their held out metrics, a forecast and a cessation probability per package,
and the decomposition of each score, then rebuilds the serving snapshot. The
whole pass is one transaction, because a report generated between two halves
of a partial write would hold a forecast from one run beside a risk score from
another, and a stored report is immutable.

Configuration is environment only:

| Variable | Default | Description |
| --- | --- | --- |
| `MODELS_FEATURE_DB` | `analytics/data/dephealth.duckdb` | The analytical database to read from |
| `MODELS_DATABASE_URL` | unset | The serving database, as the ingestion role |
| `MODELS_LOG_FORMAT` | `json` | `text` to read the log yourself |

The risk model needs an activity series covering the covariate window and the
follow up together, which is 180 days. It refuses rather than mis-measuring if
the series is shorter:

```
the activity series covers 24 days and the panel needs 180: 90 of covariates
and 90 of follow up. The ingestion window has to be widened before a risk
model can be fitted
```

## Limitations

Stated here rather than discovered by a reader.

**The contributor count is approximate.** The daily activity fact stores how
many distinct contributors were active on each day, not who they were, so the
number of distinct contributors across a 90-day window cannot be recovered
from it. The model carries the sum and the maximum of the daily counts
instead. An earlier analysis that worked from the raw event stream, where the
identities are present, reached a concordance index of 0.8250 against 0.7446
for the same baseline. The 0.7917 here is the cost of reading from the
aggregate the pipeline actually produces, and the way to recover it is to keep
a distinct-contributor rollup in the mart rather than a daily count.

**The activity history outlives the pipeline window.** The committed pipeline
retains 30 days of `mart.fct_activity_daily`, and the risk panel needs 180.
The database used for the figures above was built by aggregating the event
stream over the full 180 days. Retaining the activity fact across runs, as the
download series already is, is the outstanding change.

**No anomaly reaches the API.** The detector and its baseline are implemented
and measured, and neither is wired to a serving table, because the proposed
model did not beat the baseline and serving the loser would be indefensible.
[The Download Anomaly Detector](#the-download-anomaly-detector) reports what
was measured and why.

**The analytical tier is not deployed.** The DuckDB databases the models read
live on a workstation, and the deployment carries only the serving Postgres.
That is deliberate rather than pending: the analytical tier is an offline
batch step with no part in answering a request, and the deployed database
holds its output. It does mean that reproducing the figures above needs the
pipeline run locally against the public sources, which is a download measured
in tens of gigabytes. The test fixtures exercise the same code end to end
without any of it.

## Criterion Table

| Requirement | Implementation | Verification |
| --- | --- | --- |
| Repository with visible commit history | This repository | The commit log |
| Installation and running instructions | [The package README](../models/README.md) and [Usage](#usage) above | `cd models && uv sync && uv run pytest -q` |
| No keys, passwords or tokens in the repository | Configuration is environment only, `models/src/dephealth_models/config.py` | `grep -rn "MODELS_" models/src` shows every value the package reads |
| Description of the dataset | [The Dataset](#the-dataset) | Both sources are public, and the row counts are the ones the analytical tier reports |
| Model architecture | [Architecture](#architecture) | `models/src/dephealth_models/forecast.py` and `risk.py` |
| Preprocessing steps | [Preprocessing](#preprocessing) | The panel queries in `features.py` and `risk.py`, and the derivation beneath each |
| Usage guide | [Usage](#usage) | Run either command against an analytical database |
| Measured results rather than asserted ones | [Measured Results](#measured-results) | `uv run dephealth-models forecast-backtest` and `risk-backtest` print every figure in those tables, given an analytical database built by [the pipeline](analytics.md). Without one, the test suite runs the same code against a fixture |
| Tests | `models/tests/` | `uv run pytest -q --cov=dephealth_models`, which reports both the count and the coverage |
