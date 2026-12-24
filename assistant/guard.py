"""What generated SQL may do: read the gold tables, one query at a time, with a bounded result.

The model's good will is not a control. The query is parsed, checked on its syntax tree, then run
with the read-only `analyst` role of Trino, which would refuse on its own anything that slips by.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError

ALLOWED_TABLES = frozenset({"fct_trip", "dim_zone", "dim_date", "dim_payment", "dim_vendor"})
MAX_ROWS = 1_000
FORBIDDEN = (exp.DML, exp.DDL, exp.Command, exp.Into, exp.Lock)


class RefusedQuery(ValueError):
    """The query is not a plain bounded read of the gold tables."""


def check(sql: str, dialect: str = "trino") -> str:
    """Return the query to run, with its row limit, or raise RefusedQuery."""
    try:
        statements = [s for s in sqlglot.parse(sql, read=dialect) if s is not None]
    except SqlglotError as error:
        raise RefusedQuery(f"requête illisible : {error}") from error
    if len(statements) != 1:
        raise RefusedQuery("une seule requête à la fois")
    query = statements[0]
    if not isinstance(query, exp.Query):
        raise RefusedQuery("seule la lecture est permise")
    for node in query.walk():
        if isinstance(node, FORBIDDEN) and not isinstance(node, exp.Query):
            raise RefusedQuery("seule la lecture est permise")

    ctes = {cte.alias_or_name.lower() for cte in query.find_all(exp.CTE)}
    read_gold = False
    for table in query.find_all(exp.Table):
        # read_csv('...') and the like parse as a table that wraps a function
        if not isinstance(table.this, exp.Identifier):
            raise RefusedQuery("les fonctions de table sont interdites")
        name, schema, catalog = table.name.lower(), table.db.lower(), table.catalog.lower()
        if not schema and name in ctes:
            continue
        if catalog not in ("", "iceberg") or schema not in ("", "gold"):
            raise RefusedQuery(f"hors de la couche gold : {table.sql(dialect)}")
        if name not in ALLOWED_TABLES:
            raise RefusedQuery(f"table inconnue : {name}")
        table.set("db", exp.to_identifier("gold"))
        read_gold = True
    if not read_gold:
        raise RefusedQuery("la requête ne lit aucune table gold")

    limit = query.args.get("limit")
    literal = limit.expression if isinstance(limit, exp.Limit) else None
    if not (isinstance(literal, exp.Literal) and literal.is_int and int(literal.this) <= MAX_ROWS):
        query = query.limit(MAX_ROWS)
    return query.sql(dialect=dialect)
