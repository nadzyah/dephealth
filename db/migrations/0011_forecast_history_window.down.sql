-- Back to requiring twelve months of history, which no registry dump supplies.

ALTER TABLE dephealth.adoption_forecast
    DROP CONSTRAINT forecast_history_rule;

ALTER TABLE dephealth.adoption_forecast
    ADD CONSTRAINT forecast_history_rule CHECK (
        insufficient_history = (history_days < 365)
    );

DELETE FROM dephealth.adoption_forecast
 WHERE horizon_months < 3;

ALTER TABLE dephealth.adoption_forecast
    DROP CONSTRAINT forecast_horizon_in_range;

ALTER TABLE dephealth.adoption_forecast
    ADD CONSTRAINT forecast_horizon_in_range CHECK (
        horizon_months BETWEEN 3 AND 12
    );

COMMENT ON COLUMN dephealth.adoption_forecast.point_downloads IS NULL;
COMMENT ON COLUMN dephealth.adoption_forecast.history_days IS NULL;
