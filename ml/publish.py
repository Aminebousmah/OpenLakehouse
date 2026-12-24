"""Publish the forecast as an Iceberg table with PyIceberg: neither Spark nor Trino to write it.

Trino, Spark and Superset then read it like any other table of the lakehouse. A day published
twice is replaced in one transaction: a reader never sees it empty or doubled.
"""

from __future__ import annotations

import os

import pandas as pd
import pyarrow as pa
from pyiceberg.catalog import Catalog, load_catalog
from pyiceberg.expressions import And, GreaterThanOrEqual, LessThan
from pyiceberg.table import Table
from pyiceberg.transforms import DayTransform

NAMESPACE, NAME = "ml", "zone_demand_forecast"
SCHEMA = pa.schema(
    [
        pa.field("zone_id", pa.int32(), nullable=False),
        pa.field("hour_ts", pa.timestamp("us"), nullable=False),
        pa.field("predicted_day_ahead", pa.float64(), nullable=False),
        pa.field("predicted_hour_ahead", pa.float64(), nullable=False),
        pa.field("actual_trips", pa.int64()),
    ]
)


def get_catalog() -> Catalog:
    """The REST catalogue of the stack, reached from the host."""
    return load_catalog(
        "lake",
        **{
            "type": "rest",
            "uri": os.environ.get("ICEBERG_REST_URI", "http://localhost:8181"),
            "s3.endpoint": os.environ.get("S3_ENDPOINT", "http://localhost:9000"),
            "s3.access-key-id": os.environ.get("MINIO_ROOT_USER", "lakeadmin"),
            "s3.secret-access-key": os.environ.get("MINIO_ROOT_PASSWORD", "lakeadmin123"),
            "s3.region": "us-east-1",
        },
    )


def write(catalog: Catalog, forecast: pd.DataFrame) -> Table:
    rows = pa.table(
        {
            "zone_id": forecast["zone_id"].astype("int32"),
            "hour_ts": forecast["hour_ts"].astype("datetime64[us]"),
            "predicted_day_ahead": forecast["predicted_day_ahead"].astype("float64"),
            "predicted_hour_ahead": forecast["predicted_hour_ahead"].astype("float64"),
            "actual_trips": forecast["trips"].astype("int64"),
        },
        schema=SCHEMA,
    )
    catalog.create_namespace_if_not_exists(NAMESPACE)
    if catalog.table_exists((NAMESPACE, NAME)):
        table = catalog.load_table((NAMESPACE, NAME))
    else:
        table = catalog.create_table((NAMESPACE, NAME), schema=SCHEMA)
        with table.update_spec() as spec:
            spec.add_field("hour_ts", DayTransform(), "day")
    first = forecast["hour_ts"].min().normalize()
    after = forecast["hour_ts"].max().normalize() + pd.Timedelta(days=1)
    period = And(
        GreaterThanOrEqual("hour_ts", first.isoformat()), LessThan("hour_ts", after.isoformat())
    )
    table.overwrite(rows, overwrite_filter=period)
    return table
