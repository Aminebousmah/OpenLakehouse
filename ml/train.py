"""Train on the past, judge on April 2024, publish the forecast as an Iceberg table.

uv run --group ml python -m ml.train --source tlc              # public files, no Docker
uv run --group ml python -m ml.train --source trino --publish  # gold tables of the stack
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import duckdb
import httpx
import lightgbm as lgb
import numpy as np
import pandas as pd

from ingestion.download import parse_months, source_url
from ml import demand

VALID_START = pd.Timestamp("2024-03-18")
TEST_START = pd.Timestamp("2024-04-01")
PARAMS = {
    "objective": "poisson",  # counts: the variance grows with the mean
    "n_estimators": 1500, "learning_rate": 0.05, "num_leaves": 63, "min_child_samples": 50,
    "subsample": 0.8, "subsample_freq": 1, "colsample_bytree": 0.8,
    "random_state": 42, "verbose": -1,
}  # fmt: skip


WEIGHTS = (0.0, 0.25, 0.5, 0.75, 1.0)
RULES = {
    "meme_heure_veille": "lag_24",
    "meme_heure_semaine_passee": "lag_168",
    "moyenne_4_semaines": "same_hour_4w",
    "heure_precedente": "lag_1",
    # the usual level, scaled by how busy the last three hours were
    "moyenne_4_semaines_corrigee": "usual_corrected",
}


def wape(actual: np.ndarray, predicted: np.ndarray) -> float:
    return float(np.abs(actual - predicted).sum() / actual.sum())


def hourly_from_tlc(connection: duckdb.DuckDBPyConnection, months: list[str], folder: Path) -> None:
    """Yellow taxis only: aggregate each month as it comes, keep nothing but the hourly counts."""
    folder.mkdir(parents=True, exist_ok=True)
    connection.execute(
        "create or replace table hourly (zone_id integer, hour_ts timestamp, trips bigint)"
    )
    for month in months:
        path = folder / f"yellow_{month}.parquet"
        if not path.exists():
            partial = path.with_suffix(".part")
            with (
                httpx.stream("GET", source_url("yellow", month), timeout=300.0) as response,
                partial.open("wb") as target,
            ):
                response.raise_for_status()
                for chunk in response.iter_bytes(1 << 20):
                    target.write(chunk)
            partial.rename(path)
        trips = demand.CLEAN_YELLOW.format(path=path.as_posix(), month=month)
        connection.execute(f"insert into hourly {demand.HOURLY.format(relation=f'({trips})')}")


def hourly_from_trino(connection: duckdb.DuckDBPyConnection) -> None:
    """The heavy aggregation runs in Trino, only the hourly counts travel."""
    import trino

    with trino.dbapi.connect(host="localhost", port=8080, user="engineer") as remote:
        cursor = remote.cursor()
        cursor.execute(demand.HOURLY.format(relation="iceberg.gold.fct_trip"))
        frame = pd.DataFrame(cursor.fetchall(), columns=["zone_id", "hour_ts", "trips"])  # noqa: F841
    connection.execute("create or replace table hourly as select * from frame")


def fit_horizon(
    train: pd.DataFrame, valid: pd.DataFrame, test: pd.DataFrame, features: list[str], rule: str
) -> tuple[np.ndarray, dict]:
    """LightGBM, then its blend with the best simple rule. The weight is chosen before the test."""
    model = lgb.LGBMRegressor(**PARAMS).fit(
        train[features], train["trips"],
        eval_X=valid[features], eval_y=valid["trips"],
        categorical_feature=["zone_id"],
        callbacks=[lgb.early_stopping(50, verbose=False)],
    )  # fmt: skip
    seen, known = valid["trips"].to_numpy(float), model.predict(valid[features])
    weight = min(
        WEIGHTS, key=lambda w: wape(seen, w * known + (1 - w) * valid[rule].to_numpy(float))
    )
    raw = model.predict(test[features])
    blend = weight * raw + (1 - weight) * test[rule].to_numpy(float)
    actual = test["trips"].to_numpy(float)
    return blend, {
        "trees": int(model.best_iteration_ or PARAMS["n_estimators"]),
        "model_weight": weight,
        "wape": {
            **{name: round(wape(actual, test[c].to_numpy(float)), 4) for name, c in RULES.items()},
            "lightgbm": round(wape(actual, raw), 4),
            "retenu": round(wape(actual, blend), 4),
        },
        "bias": round(float(blend.sum() / actual.sum() - 1), 4),
    }


def fit(examples: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    examples = examples.assign(usual_corrected=examples["same_hour_4w"] * examples["surprise_3h"])
    train = examples[examples["hour_ts"] < VALID_START]
    valid = examples[examples["hour_ts"].between(VALID_START, TEST_START, inclusive="left")]
    test = examples[examples["hour_ts"] >= TEST_START].copy()
    day, day_metrics = fit_horizon(train, valid, test, demand.DAY_AHEAD, "same_hour_4w")
    hour, hour_metrics = fit_horizon(train, valid, test, demand.HOUR_AHEAD, "usual_corrected")
    # Two rules read the last hours: they are no option when the day is planned at midnight
    for name in ("heure_precedente", "moyenne_4_semaines_corrigee"):
        del day_metrics["wape"][name]
    test["predicted_day_ahead"], test["predicted_hour_ahead"] = day, hour
    return test, {
        "zones": int(test["zone_id"].nunique()),
        "rows": {"train": len(train), "valid": len(valid), "test": len(test)},
        "test_trips": int(test["trips"].sum()),
        "day_ahead": day_metrics,
        "hour_ahead": hour_metrics,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=["tlc", "trino"], default="tlc")
    parser.add_argument("--months", default="2023-09..2024-04")
    parser.add_argument("--data", type=Path, default=Path("data/tlc"))
    parser.add_argument("--memory", default="2GB", help="Memory limit of DuckDB.")
    parser.add_argument("--publish", action="store_true", help="Write the forecast to Iceberg.")
    args = parser.parse_args()
    connection = duckdb.connect()
    connection.execute(f"set memory_limit = '{args.memory}'")
    if args.source == "tlc":
        hourly_from_tlc(connection, parse_months(args.months), args.data)
    else:
        hourly_from_trino(connection)
    demand.build(connection)
    forecast, metrics = fit(demand.load(connection))
    metrics["source"] = args.source
    Path("ml/results").mkdir(parents=True, exist_ok=True)
    Path("ml/results/metrics.json").write_text(
        json.dumps(metrics, indent=2) + "\n", encoding="utf-8"
    )
    print(json.dumps(metrics, indent=2))
    if args.publish:
        from ml import publish

        table = publish.write(publish.get_catalog(), forecast)
        print(f"{'.'.join(table.name())} : {table.scan().count()} lignes")


if __name__ == "__main__":
    main()
