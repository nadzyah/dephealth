-- Scoring writes the figures the service reads, and the service reads them
-- through a materialised view.
--
-- Refreshing one requires ownership, which the ingestion role does not have
-- and should not be given: ownership carries the right to drop the view as
-- well as to rebuild it. finish_ingestion_run already solves this for the
-- ingestion path by refreshing with the owner's privileges. Scoring is a
-- separate pass over data already ingested, so it needs the same door without
-- opening or closing a run.

CREATE FUNCTION dephealth.refresh_serving_view() RETURNS void
    LANGUAGE plpgsql AS $$
BEGIN
    REFRESH MATERIALIZED VIEW CONCURRENTLY dephealth.mv_package_current_assessment;
END;
$$ SECURITY DEFINER SET search_path = pg_catalog;

COMMENT ON FUNCTION dephealth.refresh_serving_view() IS
    'Rebuilds the serving snapshot after a scoring pass. Runs with the owner privileges, since refreshing a materialised view requires ownership. The identifier is schema qualified and the search path is fixed.';

REVOKE ALL ON FUNCTION dephealth.refresh_serving_view() FROM PUBLIC;

GRANT EXECUTE ON FUNCTION dephealth.refresh_serving_view() TO dephealth_ingest;
