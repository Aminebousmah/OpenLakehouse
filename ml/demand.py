"""Hourly demand per zone: from trips to a dense grid, then to features known the day before.

Two questions, two sets of features:

- day ahead: the whole day is planned at midnight, so every reading is at least 24 hours old;
- hour ahead: the next hour is planned from the hour that just ended.
"""

from __future__ import annotations

import duckdb
import pandas as pd

LAGS = (24, 48, 168, 336)
DAY_AHEAD = [
    "zone_id", "hour", "weekday", "is_weekend", "is_holiday",
    *[f"lag_{lag}" for lag in LAGS],
    "same_hour_4w", "zone_last_day", "zone_last_week", "city_last_day",
]  # fmt: skip
HOUR_AHEAD = [
    *DAY_AHEAD, "lag_1", "lag_2", "lag_3", "same_hour_4w_1h_ago", "surprise_1h", "surprise_3h",
    "city_surprise_1h",
]  # fmt: skip

# Federal holidays of the period: the streets do not look like an ordinary weekday
HOLIDAYS = (
    "2023-09-04", "2023-10-09", "2023-11-10", "2023-11-23", "2023-12-25",
    "2024-01-01", "2024-01-15", "2024-02-19",
)  # fmt: skip

# The rules of spark_jobs/bronze_to_silver.py, for a run straight from the TLC files
CLEAN_YELLOW = """
    select distinct
        VendorID as vendor_id, tpep_pickup_datetime as pickup_ts,
        tpep_dropoff_datetime as dropoff_ts, PULocationID as pickup_zone_id,
        DOLocationID as dropoff_zone_id, trip_distance, total_amount
    from read_parquet('{path}')
    where strftime(tpep_pickup_datetime, '%Y-%m') = '{month}'
        and date_diff('second', tpep_pickup_datetime, tpep_dropoff_datetime) between 0 and 21600
        and trip_distance between 0 and 200
        and total_amount >= 0
        and PULocationID is not null and DOLocationID is not null
"""

HOURLY = """
    select cast(pickup_zone_id as integer) as zone_id, date_trunc('hour', pickup_ts) as hour_ts,
        count(*) as trips
    from {relation}
    group by 1, 2
"""


def build(connection: duckdb.DuckDBPyConnection, min_daily_trips: float = 24.0) -> None:
    """From `hourly` (zone_id, hour_ts, trips) to `examples`, one row per zone and hour.

    An hour without a trip is a real zero, not a missing row: the grid makes it explicit.
    Zones with less than one trip an hour on average are left out, they hold no signal.
    """
    holidays = ", ".join(f"date '{day}'" for day in HOLIDAYS)
    lags = ",\n            ".join(f"lag(trips, {lag}) over zone_time as lag_{lag}" for lag in LAGS)
    connection.execute(f"""
        create or replace table grid as
        with bounds as (select min(hour_ts) as first_hour, max(hour_ts) as last_hour from hourly),
        hours as (
            select unnest(generate_series(first_hour, last_hour, interval 1 hour)) as hour_ts
            from bounds
        ),
        zones as (
            select zone_id from hourly, bounds
            group by zone_id
            having sum(trips) / (date_diff('hour', any_value(first_hour), any_value(last_hour)) + 1)
                >= {min_daily_trips / 24}
        )
        select z.zone_id, h.hour_ts, coalesce(d.trips, 0) as trips
        from zones as z
        cross join hours as h
        left join hourly as d on z.zone_id = d.zone_id and h.hour_ts = d.hour_ts;

        create or replace table examples as
        with city as (
            select hour_ts, sum(trips) as city_trips from grid group by hour_ts
        ),
        lagged as (
            select
                lag(trips, 1) over zone_time as lag_1,
                lag(trips, 2) over zone_time as lag_2,
                lag(trips, 3) over zone_time as lag_3,
                lag(c.city_trips, 1) over zone_time as city_lag_1,
                (lag(c.city_trips, 169) over zone_time + lag(c.city_trips, 337) over zone_time
                    + lag(c.city_trips, 505) over zone_time + lag(c.city_trips, 673) over zone_time)
                    / 4.0 as city_usual_1h_ago,
                g.zone_id, g.hour_ts, g.trips,
                {lags},
                -- the last full day and week, as known at midnight: they end 24 hours ago
                (lag(trips, 168) over zone_time + lag(trips, 336) over zone_time
                    + lag(trips, 504) over zone_time + lag(trips, 672) over zone_time) / 4.0
                    as same_hour_4w,
                avg(trips) over (zone_time rows between 47 preceding and 24 preceding)
                    as zone_last_day,
                avg(trips) over (zone_time rows between 191 preceding and 24 preceding)
                    as zone_last_week,
                avg(c.city_trips) over (zone_time rows between 47 preceding and 24 preceding)
                    as city_last_day
            from grid as g
            inner join city as c on g.hour_ts = c.hour_ts
            window zone_time as (partition by g.zone_id order by g.hour_ts)
        ),
        usual as (
            select
                *,
                lag(same_hour_4w, 1) over zone_time as same_hour_4w_1h_ago,
                lag(same_hour_4w, 2) over zone_time as same_hour_4w_2h_ago,
                lag(same_hour_4w, 3) over zone_time as same_hour_4w_3h_ago
            from lagged
            window zone_time as (partition by zone_id order by hour_ts)
        )
        select
            *,
            -- how far the last hours were from the usual: the +5 keeps quiet zones calm
            (lag_1 + 5) / (same_hour_4w_1h_ago + 5) as surprise_1h,
            (lag_1 + lag_2 + lag_3 + 5)
                / (same_hour_4w_1h_ago + same_hour_4w_2h_ago + same_hour_4w_3h_ago + 5)
                as surprise_3h,
            (city_lag_1 + 5) / (city_usual_1h_ago + 5) as city_surprise_1h,
            hour(hour_ts) as hour,
            isodow(hour_ts) as weekday,
            cast(isodow(hour_ts) >= 6 as integer) as is_weekend,
            cast(cast(hour_ts as date) in ({holidays}) as integer) as is_holiday
        from usual
        where same_hour_4w_3h_ago is not null and city_usual_1h_ago is not null;
    """)


def load(connection: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    return connection.execute("select * from examples order by hour_ts, zone_id").df()
