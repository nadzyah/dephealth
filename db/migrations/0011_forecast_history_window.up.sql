-- A forecast required twelve months of daily downloads, which the registry
-- does not publish.
--
-- crates.io prunes version_downloads to a trailing window: the dump of
-- 2026-11-25 carries 92 days, from 2026-08-26. history_days is therefore
-- bounded by that window however long a package has existed, so the old rule
-- marked every forecast insufficient and no adoption figure could ever be
-- served or measured.
--
-- The rule keeps its purpose, which is that a row records a forecast that was
-- not produced rather than one that is missing. What changes is the threshold:
-- sixty days, the longest trailing window the forecast model reads, and what
-- the published window leaves once a thirty day window is taken out of it to
-- measure the forecast against.

-- A row written under the old rule can contradict the new one: it withheld a
-- forecast on history the new threshold accepts, and the figure it withheld
-- cannot be reconstructed. The score tables are rewritten by every ingestion
-- run, so the next run produces the row again, this time with a forecast in it.
DELETE FROM dephealth.adoption_forecast
 WHERE insufficient_history
   AND history_days >= 60;

ALTER TABLE dephealth.adoption_forecast
    DROP CONSTRAINT forecast_history_rule;

ALTER TABLE dephealth.adoption_forecast
    ADD CONSTRAINT forecast_history_rule CHECK (
        insufficient_history = (history_days < 60)
    );

-- The horizon is bounded below by three months, which cannot be validated
-- either: a backtest needs the horizon to fit inside the window alongside the
-- series it is fitted on, and 92 days holds one month of holdout at most. A
-- forecast is served at the horizon it was measured at, so one month is now
-- allowed.
ALTER TABLE dephealth.adoption_forecast
    DROP CONSTRAINT forecast_horizon_in_range;

ALTER TABLE dephealth.adoption_forecast
    ADD CONSTRAINT forecast_horizon_in_range CHECK (
        horizon_months BETWEEN 1 AND 12
    );

COMMENT ON COLUMN dephealth.adoption_forecast.point_downloads IS
    'Downloads in the thirty days ending at the horizon, which is the quantity the forecast is measured against.';

COMMENT ON COLUMN dephealth.adoption_forecast.history_days IS
    'Days of daily download history behind the forecast, bounded by the trailing window the registry publishes rather than by the age of the package.';
