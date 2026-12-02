"""A small analytical database in the shape the pipeline leaves behind.

Three packages: one with a full series, one too young to forecast, and one
with almost no downloads. Enough to exercise every branch of the panel query
without the two gigabyte dump.
"""

import datetime as dt

import duckdb
import pytest

LAST_DAY = dt.date(2026, 11, 25)
DAYS = 92


@pytest.fixture
def analytical_database_path(tmp_path):
    path = tmp_path / "features.duckdb"
    connection = duckdb.connect(str(path))
    connection.execute("CREATE SCHEMA mart; CREATE SCHEMA staging;")
    connection.execute(
        """
        CREATE TABLE mart.dim_package (
            crates_id BIGINT, package_name VARCHAR, created_on DATE,
            resolution_status VARCHAR, is_current BOOLEAN
        );
        INSERT INTO mart.dim_package VALUES
            (1, 'busy',   DATE '2019-01-01', 'resolved', true),
            (2, 'young',  DATE '2026-10-20', 'resolved', true),
            (3, 'quiet',  DATE '2015-05-05', 'resolved', true),
            (4, 'nohost', DATE '2015-05-05', 'host_unsupported', true);

        CREATE TABLE mart.fct_download_daily (crates_id BIGINT, day DATE, downloads BIGINT);
        CREATE TABLE staging.package_version (
            crates_id BIGINT, version VARCHAR, published_at TIMESTAMP, yanked BOOLEAN
        );
        INSERT INTO staging.package_version VALUES
            (1, '1.0.0', TIMESTAMP '2026-11-01 10:00:00', false),
            (1, '0.9.0', TIMESTAMP '2024-02-01 10:00:00', false),
            (1, '0.8.0', TIMESTAMP '2023-02-01 10:00:00', true),
            (3, '0.1.0', TIMESTAMP '2015-06-01 10:00:00', false);
        """
    )

    # enough packages for the panel to divide into three parts, since a
    # measurement taken from an empty part is worth nothing
    bulk = [
        (identifier, f"bulk-{identifier}", dt.date(2018, 1, 1), "resolved", True)
        for identifier in range(10, 10 + 240)
    ]
    connection.executemany("INSERT INTO mart.dim_package VALUES (?, ?, ?, ?, ?)", bulk)
    connection.executemany(
        "INSERT INTO staging.package_version VALUES (?, ?, ?, ?)",
        [
            (identifier, "1.0.0", dt.datetime(2026, 6, 1, 10, 0), False)
            for identifier, *_ in bulk
        ],
    )

    rows = []
    for offset in range(DAYS):
        day = LAST_DAY - dt.timedelta(days=offset)
        # a weekly cycle and a rising trend, so a trend feature has something
        # to measure
        weekday_factor = 0.6 if day.isoweekday() in (6, 7) else 1.0
        rows.append((1, day, int((1000 + 10 * (DAYS - offset)) * weekday_factor)))
        if offset < 20:
            rows.append((2, day, 500))
        if offset % 10 == 0:
            rows.append((3, day, 1))
        rows.append((4, day, 9999))
        for identifier, *_ in bulk:
            # a level that differs per package and a mild trend, so the panel
            # is not one series repeated
            base = 50 + identifier
            rows.append((identifier, day, int(base * (1.0 + 0.002 * (DAYS - offset)))))
    connection.executemany("INSERT INTO mart.fct_download_daily VALUES (?, ?, ?)", rows)
    connection.close()

    return path


@pytest.fixture
def analytical_database(analytical_database_path):
    with duckdb.connect(str(analytical_database_path), read_only=True) as reader:
        yield reader
