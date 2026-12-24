import duckdb
import numpy as np
import pandas as pd
import pytest

pytest.importorskip("lightgbm")

from pyiceberg.catalog.sql import SqlCatalog

from ml import demand, publish
from ml.train import wape


def examples(hourly: pd.DataFrame) -> pd.DataFrame:
    connection = duckdb.connect()
    connection.execute("create table hourly as select * from hourly")
    demand.build(connection)
    return demand.load(connection)


@pytest.fixture
def hourly():
    rng = np.random.default_rng(5)
    hours = pd.date_range("2024-01-01", periods=24 * 40, freq="h")
    frames = [
        pd.DataFrame({"zone_id": zone, "hour_ts": hours, "trips": rng.integers(1, 90, len(hours))})
        for zone in (7, 8)
    ]
    return pd.concat(frames, ignore_index=True)


def test_an_hour_without_a_trip_is_a_zero(hourly):
    gap = pd.Timestamp("2024-02-05 10:00")
    holed = hourly[~((hourly["zone_id"] == 7) & (hourly["hour_ts"] == gap))]
    table = examples(holed).set_index(["zone_id", "hour_ts"])
    assert table.loc[(7, gap), "trips"] == 0
    assert table.loc[(7, gap + pd.Timedelta(days=1)), "lag_24"] == 0


def test_features_of_a_day_ignore_everything_since_the_day_before(hourly):
    """At midnight, the freshest hour allowed for hour H is H the day before."""
    midnight = pd.Timestamp("2024-02-06")
    altered = hourly.copy()
    altered.loc[altered["hour_ts"] >= midnight, "trips"] = 5_000
    day = slice(midnight, midnight + pd.Timedelta(hours=23))
    before, after = (
        examples(frame).set_index("hour_ts").sort_index().loc[day] for frame in (hourly, altered)
    )
    assert len(before) == 48
    pd.testing.assert_frame_equal(before[demand.DAY_AHEAD], after[demand.DAY_AHEAD])
    assert not before["trips"].equals(after["trips"])


def test_hour_ahead_features_ignore_the_hour_to_predict(hourly):
    now = pd.Timestamp("2024-02-06 15:00")
    altered = hourly.copy()
    altered.loc[altered["hour_ts"] >= now, "trips"] = 5_000
    before, after = (
        examples(frame).set_index("hour_ts").sort_index().loc[[now]] for frame in (hourly, altered)
    )
    assert len(before) == 2
    pd.testing.assert_frame_equal(before[demand.HOUR_AHEAD], after[demand.HOUR_AHEAD])


def test_lags_point_to_the_right_hours(hourly):
    row = (
        examples(hourly)
        .set_index(["zone_id", "hour_ts"])
        .loc[(8, pd.Timestamp("2024-02-07 15:00"))]
    )
    truth = hourly[hourly["zone_id"] == 8].set_index("hour_ts")["trips"]
    now = pd.Timestamp("2024-02-07 15:00")
    weeks = [truth[now - pd.Timedelta(weeks=w)] for w in (1, 2, 3, 4)]
    assert row["lag_168"] == weeks[0]
    assert row["same_hour_4w"] == pytest.approx(np.mean(weeks))
    last_day = truth[now - pd.Timedelta(hours=47) : now - pd.Timedelta(hours=24)]
    assert row["zone_last_day"] == pytest.approx(last_day.mean())


def test_wape():
    assert wape(np.array([10.0, 30.0]), np.array([12.0, 26.0])) == pytest.approx(0.15)


def test_publishing_a_day_twice_replaces_it(tmp_path):
    catalog = SqlCatalog(
        "test",
        uri=f"sqlite:///{(tmp_path / 'c.db').as_posix()}",
        # pyarrow does not read file:///C:/ on Windows, fsspec does
        warehouse=tmp_path.as_uri(),
        **{"py-io-impl": "pyiceberg.io.fsspec.FsspecFileIO"},
    )
    hours = pd.date_range("2024-04-01", periods=48, freq="h")
    forecast = pd.DataFrame(
        {
            "zone_id": 7,
            "hour_ts": hours,
            "predicted_day_ahead": 1.0,
            "predicted_hour_ahead": 1.0,
            "trips": range(48),
        }
    )
    assert publish.write(catalog, forecast).scan().count() == 48
    second_day = forecast[forecast["hour_ts"] >= "2024-04-02"].assign(predicted_day_ahead=2.0)
    table = publish.write(catalog, second_day)
    result = table.scan().to_pandas().set_index("hour_ts")["predicted_day_ahead"]
    assert len(result) == 48
    assert (result["2024-04-01"] == 1.0).all()
    assert (result["2024-04-02"] == 2.0).all()
    assert [f.name for f in table.spec().fields] == ["day"]
