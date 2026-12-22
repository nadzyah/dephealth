"""Anomalies in the download series, and the baseline they are measured against.

A download series carries a weekly cycle: a package downloaded by continuous
integration is quiet at the weekend, and a plain threshold on the level reports
every Saturday as a surprise. So the quantity examined is not the number of
downloads but what is left of it once the same weekday a week earlier is
subtracted, and the scale that quantity is judged against is a median absolute
deviation rather than a standard deviation, because the very spikes being
looked for would inflate a standard deviation enough to hide themselves.

There are no labels. A release, an outage and a scraper all look like a jump
in a series, and nothing in either public source says which occurred. The
model is therefore measured against anomalies that were put there on purpose:
a sample of real series is copied, spikes of a known size are planted on known
days, and both the model and the baseline are asked to find them. What that
measures is sensitivity to a disturbance of a given magnitude at a given false
positive rate, which is a weaker claim than accuracy against real incidents
and is the strongest claim the data supports.

The baseline is the obvious thing: how far the day sits from the package's own
mean, in standard deviations, with no seasonality and no robustness.
"""

from __future__ import annotations

import datetime as dt

import duckdb
import numpy as np
import pandas as pd
import structlog

log = structlog.get_logger(__name__)

MODEL_NAME = "seasonal_residual_mad"
MODEL_VERSION = "1.0.0"
BASELINE_NAME = "global_zscore"
BASELINE_VERSION = "1.0.0"

# The cycle subtracted before anything is judged
SEASON_DAYS = 7
# The trailing window a package is judged within
WINDOW_DAYS = 62
# How far from the centre a day has to sit to be reported. Four is tolerant:
# a series of three hundred thousand packages at a looser threshold reports
# more days than anyone can read
THRESHOLD = 4.0

# Scales a median absolute deviation to a standard deviation for a normal
# distribution, so one threshold means the same thing in either model
MAD_TO_SIGMA = 1.4826

# A series with fewer days than this cannot be judged: the cycle has to be
# subtracted before anything is left to measure a spread on
MINIMUM_DAYS = SEASON_DAYS * 3

# A package has to be downloaded this often before a planted spike means
# anything. Multiplying three downloads by four gives twelve, which is within
# the noise of a series that small, so measuring on one would report the size
# of the disturbance rather than the sensitivity of the detector
MINIMUM_LEVEL = 10.0


def _series_source(table: str) -> str:
    """The series, either from the mart or from a table built to measure on."""

    if table == "mart.fct_download_daily":
        return """
            SELECT p.package_name, d.day, d.downloads
              FROM mart.fct_download_daily d
              JOIN mart.dim_package p USING (crates_id)
             WHERE p.is_current
               AND p.resolution_status = 'resolved'
               AND d.day > $as_of - $window
               AND d.day <= $as_of
        """
    return f"""
        SELECT package_name, day, downloads
          FROM {table}
         WHERE day > $as_of - $window
           AND day <= $as_of
    """


def detect(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date,
    table: str = "mart.fct_download_daily",
    threshold: float = THRESHOLD,
    window: int = WINDOW_DAYS,
) -> pd.DataFrame:
    """Days whose seasonal residual sits further than threshold from the centre.

    Only the flagged days cross into Python. The series is twelve million rows
    and the anomalies in it are thousands, so returning the whole thing to
    filter it here would move the work to the wrong side of the boundary.
    """

    return connection.execute(
        f"""
        WITH series AS ({_series_source(table)}
        ), residual AS (
            SELECT package_name, day, downloads,
                   downloads - lag(downloads, {SEASON_DAYS})
                       OVER (PARTITION BY package_name ORDER BY day) AS residual,
                   count(*) OVER (PARTITION BY package_name)         AS observed_days
              FROM series
        ), centred AS (
            SELECT package_name, day, downloads, residual,
                   median(residual) OVER (PARTITION BY package_name) AS centre
              FROM residual
             WHERE residual IS NOT NULL
               AND observed_days >= {MINIMUM_DAYS}
        ), scaled AS (
            SELECT package_name, day, downloads, residual, centre,
                   median(abs(residual - centre))
                       OVER (PARTITION BY package_name) AS deviation
              FROM centred
        )
        SELECT package_name,
               day,
               downloads,
               residual,
               abs(residual - centre) / ({MAD_TO_SIGMA} * deviation) AS score,
               CASE WHEN residual > centre THEN 'spike' ELSE 'drop' END AS direction
          FROM scaled
         WHERE deviation > 0
           AND abs(residual - centre) / ({MAD_TO_SIGMA} * deviation) >= $threshold
         ORDER BY score DESC
        """,
        {"as_of": as_of, "window": window, "threshold": threshold},
    ).df()


def detect_baseline(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date,
    table: str = "mart.fct_download_daily",
    threshold: float = THRESHOLD,
    window: int = WINDOW_DAYS,
) -> pd.DataFrame:
    """The same question asked without the cycle removed or the scale made robust."""

    return connection.execute(
        f"""
        WITH series AS ({_series_source(table)}
        ), described AS (
            SELECT package_name, day, downloads,
                   avg(downloads)        OVER (PARTITION BY package_name) AS centre,
                   stddev_pop(downloads) OVER (PARTITION BY package_name) AS deviation,
                   count(*)              OVER (PARTITION BY package_name) AS observed_days
              FROM series
        )
        SELECT package_name, day, downloads,
               abs(downloads - centre) / deviation AS score
          FROM described
         WHERE observed_days >= {MINIMUM_DAYS}
           AND deviation > 0
           AND abs(downloads - centre) / deviation >= $threshold
         ORDER BY score DESC
        """,
        {"as_of": as_of, "window": window, "threshold": threshold},
    ).df()


def plant(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date,
    multiplier: float = 4.0,
    packages: int = 200,
    seed: int = 20261125,
    window: int = WINDOW_DAYS,
) -> pd.DataFrame:
    """Copy a sample of real series and put one spike in each, on a known day.

    The copy is a temporary table, so the series the pipeline produced is never
    written to. One anomaly per package and never in the first season, which
    has no residual to be measured against.
    """

    connection.execute("DROP TABLE IF EXISTS planted")
    connection.execute(
        f"""
        CREATE TEMP TABLE planted AS
        WITH eligible AS (
            SELECT p.package_name
              FROM mart.fct_download_daily d
              JOIN mart.dim_package p USING (crates_id)
             WHERE p.is_current
               AND p.resolution_status = 'resolved'
               AND d.day > $as_of - $window
               AND d.day <= $as_of
             GROUP BY 1
            HAVING count(*) >= {MINIMUM_DAYS}
               AND avg(d.downloads) >= {MINIMUM_LEVEL}
        ), sampled AS (
            -- hashed rather than random, so the same seed draws the same
            -- packages on every run
            SELECT package_name FROM eligible
             ORDER BY hash(package_name || CAST($seed AS VARCHAR))
             LIMIT {int(packages)}
        )
        SELECT p.package_name, d.day, d.downloads
          FROM mart.fct_download_daily d
          JOIN mart.dim_package p USING (crates_id)
          JOIN sampled s ON s.package_name = p.package_name
         WHERE d.day > $as_of - $window
           AND d.day <= $as_of
        """,
        {"as_of": as_of, "window": window, "seed": seed},
    )

    span = connection.execute(
        """
        SELECT package_name, min(day), max(day), count(*)
          FROM planted GROUP BY 1 HAVING count(*) >= ? ORDER BY 1
        """,
        (MINIMUM_DAYS,),
    ).fetchall()

    rng = np.random.default_rng(seed)
    truth = []
    for package_name, first_day, last_day, _ in span:
        earliest = first_day + dt.timedelta(days=SEASON_DAYS)
        room = (last_day - earliest).days
        if room <= 0:
            continue
        day = earliest + dt.timedelta(days=int(rng.integers(0, room + 1)))
        truth.append((package_name, day))

    connection.executemany(
        """
        UPDATE planted
           SET downloads = greatest(cast(downloads * ? AS BIGINT), downloads + 1)
         WHERE package_name = ? AND day = ?
        """,
        [(multiplier, package_name, day) for package_name, day in truth],
    )

    log.info("anomalies planted", packages=len(truth), multiplier=multiplier)
    return pd.DataFrame(truth, columns=["package_name", "day"])


def recall_at(
    scored: pd.DataFrame, truth: pd.DataFrame, false_positive_rate: float
) -> dict[str, float]:
    """Recall once each detector is tuned to the same rate of false alarms.

    Comparing two detectors at one threshold compares their thresholds as much
    as their judgement: the one that reports more days finds more anomalies and
    cries wolf more often, and neither figure alone says which is better. So
    the threshold is set per detector to whatever produces the agreed false
    positive rate on the days nothing was planted on, and what is compared is
    how much of the planted set each one recovers there.
    """

    def days_of(frame: pd.DataFrame) -> set:
        # DuckDB hands a date back as a pandas timestamp through one path and
        # as a date through another, and a set does not consider them equal
        if frame.empty:
            return set()
        return set(zip(frame["package_name"], pd.to_datetime(frame["day"]).dt.date))

    planted = days_of(truth)
    if scored.empty or not planted:
        return {"detection_recall": 0.0, "threshold": float("inf")}

    # Subtracting the same weekday a week earlier makes one disturbance show up
    # twice: at the day itself, and a season later when the lag reaches back to
    # it. The echo is the same planted event seen from the other side, so it is
    # neither a hit nor a false alarm and is left out of the comparison. Without
    # this the planted spikes inflate the very tail the threshold is read from,
    # and a larger spike makes the detector look worse
    echo = {(name, day + dt.timedelta(days=SEASON_DAYS)) for name, day in planted}

    labels = [
        (name, day)
        for name, day in zip(
            scored["package_name"], pd.to_datetime(scored["day"]).dt.date
        )
    ]
    marked = scored.assign(
        planted=[key in planted for key in labels],
        echo=[key in echo for key in labels],
    )
    ordinary = marked.loc[~marked["planted"] & ~marked["echo"], "score"]
    if ordinary.empty:
        return {"detection_recall": 0.0, "threshold": float("inf")}

    # the score an ordinary day exceeds exactly as often as the agreed rate
    threshold = float(np.quantile(ordinary, 1.0 - false_positive_rate))
    found = marked.loc[marked["planted"] & (marked["score"] >= threshold)]

    return {
        "detection_recall": round(len(found) / len(planted), 4),
        "threshold": round(threshold, 4),
    }


def backtest(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date | None = None,
    seed: int = 20261125,
    multiplier: float = 4.0,
    packages: int = 200,
    false_positive_rate: float = 0.01,
) -> dict[str, object]:
    """Plant anomalies of a known size and ask both detectors to find them."""

    from . import features as ft

    if as_of is None:
        as_of = ft.last_download_day(connection)

    truth = plant(connection, as_of, multiplier=multiplier, packages=packages, seed=seed)
    (population,) = connection.execute("SELECT count(*) FROM planted").fetchone()

    # every day with a score rather than only the ones a threshold admits,
    # because the threshold is what is being calibrated
    model = recall_at(
        detect(connection, as_of, table="planted", threshold=0.0),
        truth,
        false_positive_rate,
    )
    baseline = recall_at(
        detect_baseline(connection, as_of, table="planted", threshold=0.0),
        truth,
        false_positive_rate,
    )

    results = {
        "as_of": as_of.isoformat(),
        "definition": {
            "season_days": SEASON_DAYS,
            "window_days": WINDOW_DAYS,
            "serving_threshold": THRESHOLD,
            "planted_multiplier": multiplier,
            "false_positive_rate": false_positive_rate,
        },
        "packages": {"planted": len(truth), "package_days": int(population)},
        "model": model,
        "baseline": baseline,
    }

    log.info(
        "anomaly backtest complete",
        as_of=results["as_of"],
        model_recall=model["detection_recall"],
        baseline_recall=baseline["detection_recall"],
    )
    return results
