-- 0011 lowered the forecast horizon to one month on adoption_forecast and left
-- report_entry requiring three.
--
-- A report entry copies the horizon straight out of the forecast it quotes, so
-- the two constraints have to agree. While no forecast is served at a horizon
-- below three months the disagreement is invisible, and the first real score
-- written at the horizon the model is measured at would fail every report that
-- quotes it.
--
-- A stored report is immutable, so this cannot be repaired after the fact: the
-- entry would simply not be written and the report would be refused.

ALTER TABLE dephealth.report_entry
    DROP CONSTRAINT report_entry_forecast_horizon_months_check;

ALTER TABLE dephealth.report_entry
    ADD CONSTRAINT report_entry_forecast_horizon_months_check CHECK (
        forecast_horizon_months BETWEEN 1 AND 12
    );
