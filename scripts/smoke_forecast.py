"""Check the forecast table on the real services: MinIO, the REST catalogue and Trino.

PyIceberg writes from the host, Trino reads as the analyst. Used by the CI and by hand after a
change of version. It needs neither Spark nor the taxi files. The table is dropped at the end.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pandas as pd
import trino

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from ml import publish  # noqa: E402

# Not the real table: running this by hand must not erase a published forecast
publish.NAME = "smoke_forecast"
TABLE = f"iceberg.{publish.NAMESPACE}.{publish.NAME}"


def query(user: str, sql: str) -> list[list]:
    cursor = trino.dbapi.connect(host="localhost", port=8080, user=user).cursor()
    cursor.execute(sql)
    return cursor.fetchall()


def main() -> None:
    catalog = publish.get_catalog()
    if catalog.namespace_exists(publish.NAMESPACE) and catalog.table_exists(
        (publish.NAMESPACE, publish.NAME)
    ):
        catalog.drop_table((publish.NAMESPACE, publish.NAME))
    forecast = pd.DataFrame(
        {
            "zone_id": 7,
            "hour_ts": pd.date_range("2024-04-01", periods=48, freq="h"),
            "predicted_day_ahead": 1.0,
            "predicted_hour_ahead": 1.0,
            "trips": range(48),
        }
    )
    try:
        publish.write(catalog, forecast)
        second_day = forecast[forecast["hour_ts"] >= "2024-04-02"]
        publish.write(catalog, second_day.assign(predicted_day_ahead=2.0))

        rows = query("analyst", f"select count(*), sum(predicted_day_ahead) from {TABLE}")
        assert list(rows[0]) == [48, 72.0], rows
        partitions = query(
            "analyst", f'select count(*) from iceberg.ml."{publish.NAME}$partitions"'
        )
        assert list(partitions[0]) == [2], partitions
        try:
            query("analyst", f"delete from {TABLE}")
        except trino.exceptions.TrinoUserError as error:
            assert error.error_name == "PERMISSION_DENIED", error
        else:
            raise AssertionError("the analyst role could write")
    finally:
        catalog.drop_table((publish.NAMESPACE, publish.NAME))
    print("PyIceberg écrit, Trino relit 48 lignes en 2 partitions, l'analyste ne peut pas écrire.")


if __name__ == "__main__":
    main()
