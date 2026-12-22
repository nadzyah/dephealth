-- Back to the three month floor.
--
-- An entry already written at a shorter horizon cannot be removed to make room
-- for the old rule: report_entry is append only and a stored report may not be
-- deleted, which is the point of both triggers. The constraint is therefore
-- restored NOT VALID, so it governs every entry written from here on and
-- leaves the ones already filed as they were issued.

ALTER TABLE dephealth.report_entry
    DROP CONSTRAINT report_entry_forecast_horizon_months_check;

ALTER TABLE dephealth.report_entry
    ADD CONSTRAINT report_entry_forecast_horizon_months_check CHECK (
        forecast_horizon_months BETWEEN 3 AND 12
    ) NOT VALID;
