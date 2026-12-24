"""Ask a question about the trips.

    uv run --group assistant python -m assistant.ask "Quelle zone a le plus de départs le samedi ?"

Needs credentials for the Claude API and the running stack.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field

from assistant.guard import RefusedQuery, check

MODEL = "claude-opus-5-6"
DBT_SCHEMA = Path(__file__).resolve().parent.parent / "dbt" / "models" / "gold" / "schema.yml"
Rows = list[tuple[Any, ...]]


class SqlAnswer(BaseModel):
    answerable: bool = Field(description="False si les tables ne permettent pas de répondre.")
    sql: str = Field(description="Une seule requête SELECT, vide si la question est sans réponse.")
    explanation: str = Field(
        description="Une phrase : ce que la requête calcule, ou ce qui manque."
    )


@dataclass
class Result:
    answerable: bool
    explanation: str
    sql: str = ""
    rows: Rows | None = None


def describe(columns: dict[str, list[tuple[str, str]]], dialect: str) -> str:
    """System prompt: the real columns of the engine, with the descriptions written for dbt."""
    models = yaml.safe_load(DBT_SCHEMA.read_text(encoding="utf-8"))["models"]
    notes = {m["name"]: m for m in models}
    lines = []
    for table in sorted(columns):
        note = notes.get(table, {})
        lines.append(f"\ngold.{table} : {' '.join(note.get('description', '').split())}")
        described = {c["name"]: c.get("description", "") for c in note.get("columns", [])}
        for name, kind in columns[table]:
            text = described.get(name)
            lines.append(f"  - {name} {kind}" + (f" : {text}" if text else ""))
    return (
        f"Tu traduis des questions sur les taxis et VTC de New York en SQL {dialect}.\n"
        "Tables disponibles, en lecture seule :\n" + "\n".join(lines) + "\n\n"
        "Règles :\n"
        "- Une seule requête SELECT, sur ces tables uniquement.\n"
        "- fct_trip est partitionnée par mois de pickup_date : filtre dessus dès que la question "
        "porte sur une période.\n"
        "- Ne devine pas : si une donnée manque, réponds answerable = false et dis laquelle.\n"
        "- Ne renvoie que les colonnes demandées."
    )


def ask(
    client: Any, question: str, system: str, run: Callable[[str], Rows], dialect: str = "trino"
) -> Result:
    """One question, one query. If it is refused or fails, the reason goes back once."""
    messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
    for attempt in range(2):
        response = client.beta.messages.parse(
            model=MODEL,
            max_tokens=16_000,
            system=system,
            messages=messages,
            output_format=SqlAnswer,
            output_config={"effort": "medium"},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason != "end_turn" or response.parsed_output is None:
            raise RuntimeError(f"pas de réponse exploitable : {response.stop_reason}")
        answer = response.parsed_output
        if not answer.answerable:
            return Result(False, answer.explanation)
        try:
            sql = check(answer.sql, dialect)
            return Result(True, answer.explanation, sql, run(sql))
        except Exception as error:  # the guard or the engine: both messages help the model
            if attempt == 1:
                raise
            kind = "refusée" if isinstance(error, RefusedQuery) else "en échec"
            messages += [
                {"role": "assistant", "content": response.content},
                {"role": "user", "content": f"Requête {kind} : {error}\nCorrige-la."},
            ]
    raise AssertionError("unreachable")


def trino_session() -> tuple[Callable[[str], Rows], dict[str, list[tuple[str, str]]]]:
    import trino

    connection = trino.dbapi.connect(
        host="localhost", port=8080, user="analyst", catalog="iceberg", schema="gold",
        session_properties={"query_max_run_time": "60s"},
    )  # fmt: skip

    def run(sql: str) -> Rows:
        cursor = connection.cursor()
        cursor.execute(sql)
        return [tuple(row) for row in cursor.fetchall()]

    columns: dict[str, list[tuple[str, str]]] = {}
    for table, name, kind in run(
        "select table_name, column_name, data_type from iceberg.information_schema.columns "
        "where table_schema = 'gold' order by table_name, ordinal_position"
    ):
        columns.setdefault(table, []).append((name, kind))
    return run, columns


def main() -> None:
    import anthropic

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("question")
    args = parser.parse_args()
    run, columns = trino_session()
    result = ask(anthropic.Anthropic(), args.question, describe(columns, "Trino"), run)
    print(result.explanation)
    if result.answerable:
        print(f"\n{result.sql}\n")
        for row in result.rows or []:
            print(*row, sep="\t")


if __name__ == "__main__":
    main()
