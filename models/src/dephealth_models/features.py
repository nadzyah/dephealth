"""Reads the model inputs out of the analytical tier.

Every aggregate is computed in DuckDB and only one row per package crosses
into Python, because the download series is twelve million rows and the panel
is three hundred thousand.
"""

from __future__ import annotations

import datetime as dt

import duckdb
import numpy as np
import pandas as pd
import structlog

log = structlog.get_logger(__name__)

# Trailing windows the panel is built from. 62 days is what the registry
# leaves once a 30 day target window is taken out of its 92 day history.
MINIMUM_HISTORY_DAYS = 60
SHORT_WINDOW = 7
MEDIUM_WINDOW = 28
LONG_WINDOW = 62
TARGET_WINDOW = 30


def last_download_day(connection: duckdb.DuckDBPyConnection) -> dt.date:
    """The most recent day the registry has published downloads for."""

    (day,) = connection.execute("SELECT max(day) FROM mart.fct_download_daily").fetchone()
    if day is None:
        raise ValueError("the analytical database holds no download series")
    return day


def download_panel(
    connection: duckdb.DuckDBPyConnection,
    as_of: dt.date,
    with_target: bool,
) -> pd.DataFrame:
    """One row per package, features to the left of as_of and the target to its right.

    with_target is false when scoring, where nothing to the right of as_of
    exists yet, and true when fitting or backtesting.
    """

    target = (
        """,
           avg(CASE WHEN day > $as_of AND day <= $as_of + $target_window
                    THEN downloads END)                          AS future_daily_mean,
           count(*) FILTER (WHERE day > $as_of
                              AND day <= $as_of + $target_window) AS target_days"""
        if with_target
        else ""
    )

    panel = connection.execute(
        f"""
        WITH series AS (
            SELECT p.package_name,
                   p.crates_id,
                   p.created_on,
                   d.day,
                   d.downloads
              FROM mart.fct_download_daily d
              JOIN mart.dim_package p USING (crates_id)
             WHERE p.is_current
               AND p.resolution_status = 'resolved'
               AND d.day <= $as_of + $target_window
        ), aggregated AS (
            SELECT package_name,
                   crates_id,
                   created_on,
                   min(day)                                      AS first_day,
                   count(*) FILTER (WHERE day <= $as_of)          AS observed_days,
                   avg(CASE WHEN day > $as_of - $short  AND day <= $as_of
                            THEN downloads END)                   AS mean_short,
                   avg(CASE WHEN day > $as_of - $medium AND day <= $as_of
                            THEN downloads END)                   AS mean_medium,
                   avg(CASE WHEN day > $as_of - $long   AND day <= $as_of
                            THEN downloads END)                   AS mean_long,
                   stddev_pop(CASE WHEN day > $as_of - $medium AND day <= $as_of
                                   THEN downloads END)            AS sd_medium,
                   avg(CASE WHEN day > $as_of - $medium AND day <= $as_of
                             AND extract(isodow FROM day) IN (6, 7)
                            THEN downloads END)                   AS mean_weekend,
                   avg(CASE WHEN day > $as_of - $medium AND day <= $as_of
                             AND extract(isodow FROM day) NOT IN (6, 7)
                            THEN downloads END)                   AS mean_weekday,
                   count(*) FILTER (WHERE day > $as_of - $long AND day <= $as_of
                                      AND downloads = 0)          AS zero_days
                   {target}
              FROM series
             GROUP BY 1, 2, 3
        ), releases AS (
            SELECT crates_id,
                   count(*)                                       AS releases_total,
                   count(*) FILTER (WHERE published_at::DATE > $as_of - 365
                                      AND published_at::DATE <= $as_of)
                                                                  AS releases_year,
                   max(published_at)::DATE                        AS last_release
              FROM staging.package_version
             WHERE NOT yanked
               AND published_at::DATE <= $as_of
             GROUP BY 1
        )
        SELECT a.*,
               coalesce(r.releases_total, 0)                       AS releases_total,
               coalesce(r.releases_year, 0)                        AS releases_year,
               CASE WHEN r.last_release IS NOT NULL
                    THEN ($as_of - r.last_release)::INTEGER END    AS days_since_last_release,
               ($as_of - a.first_day)::INTEGER                     AS history_days,
               CASE WHEN a.created_on IS NOT NULL
                    THEN ($as_of - a.created_on)::INTEGER END      AS age_days
          FROM aggregated a
          LEFT JOIN releases r USING (crates_id)
        """,
        {
            "as_of": as_of,
            "short": SHORT_WINDOW,
            "medium": MEDIUM_WINDOW,
            "long": LONG_WINDOW,
            "target_window": TARGET_WINDOW,
        },
    ).df()

    log.info(
        "panel built",
        as_of=as_of.isoformat(),
        packages=len(panel),
        with_target=with_target,
    )
    return panel


FEATURE_COLUMNS = [
    "log_mean_short",
    "log_mean_medium",
    "log_mean_long",
    "trend_short",
    "trend_long",
    "volatility",
    "weekend_ratio",
    "zero_day_share",
    "releases_total",
    "releases_year",
    "days_since_last_release",
    "age_days",
    "history_days",
]


def derive_features(panel: pd.DataFrame) -> pd.DataFrame:
    """Ratios and logs, so a model fitted on counts spanning seven orders of
    magnitude is not dominated by the largest packages."""

    frame = panel.copy()
    # a window with no observations at all arrives as a column of nulls, which
    # pandas types as object, so each one is coerced before it is filled
    for column in (
        "mean_short", "mean_medium", "mean_long", "sd_medium",
        "mean_weekend", "mean_weekday", "zero_days", "history_days",
        "days_since_last_release", "age_days", "releases_total", "releases_year",
    ):
        frame[column] = pd.to_numeric(frame[column], errors="coerce")

    for window in ("short", "medium", "long"):
        frame[f"mean_{window}"] = frame[f"mean_{window}"].fillna(0.0)
        frame[f"log_mean_{window}"] = np.log1p(frame[f"mean_{window}"])

    frame["trend_short"] = ratio(frame["mean_short"], frame["mean_medium"])
    frame["trend_long"] = ratio(frame["mean_medium"], frame["mean_long"])
    frame["volatility"] = ratio(frame["sd_medium"].fillna(0.0), frame["mean_medium"])
    frame["weekend_ratio"] = ratio(
        frame["mean_weekend"].fillna(0.0), frame["mean_weekday"].fillna(0.0)
    )
    frame["zero_day_share"] = frame["zero_days"].fillna(0.0) / float(LONG_WINDOW)
    # a package that has never been released is given a gap longer than the
    # registry has existed
    frame["days_since_last_release"] = frame["days_since_last_release"].fillna(5000)
    frame["age_days"] = frame["age_days"].fillna(frame["history_days"])
    return frame


def ratio(numerator: pd.Series, denominator: pd.Series) -> pd.Series:
    """Bounded ratio. A zero denominator means no trend to measure, which is 1."""

    result = numerator.astype(float) / denominator.astype(float).replace(0.0, np.nan)
    return result.fillna(1.0).clip(upper=10.0)
