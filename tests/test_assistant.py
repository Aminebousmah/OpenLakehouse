from types import SimpleNamespace

import pytest

pytest.importorskip("sqlglot")

from assistant.ask import SqlAnswer, ask, describe
from assistant.guard import MAX_ROWS, RefusedQuery, check


@pytest.mark.parametrize(
    "sql",
    [
        "select count(*) from fct_trip",
        "select z.borough, count(*) from gold.fct_trip t join iceberg.gold.dim_zone z "
        "on t.pickup_zone_id = z.zone_id group by 1 order by 2 desc limit 5",
        "with s as (select service, count(*) n from fct_trip group by 1) select * from s",
        "select zone_name from dim_zone union select vendor_name from dim_vendor",
    ],
)
def test_plain_reads_are_allowed(sql):
    assert "gold." in check(sql)


@pytest.mark.parametrize(
    "sql",
    [
        "delete from fct_trip",
        "drop table gold.fct_trip",
        "insert into gold.dim_zone select * from gold.dim_zone",
        "create table gold.x as select * from fct_trip",
        "update gold.dim_zone set borough = 'x'",
        "select 1; drop table gold.fct_trip",
        "select * from silver.trips",
        "select * from hive.gold.fct_trip",
        "select * from system.runtime.queries",
        "select * from information_schema.columns",
        "select * from fct_trip where trip_id in (select trip_id from silver.trips)",
        "with fct_trip as (select * from silver.trips) select * from fct_trip",
        "select 1",
        "grant select on gold.fct_trip to analyst",
        "call system.runtime.kill_query('x')",
        "set session query_max_run_time = '1h'",
        "not sql at all (",
        "",
    ],
)
def test_everything_else_is_refused(sql):
    with pytest.raises(RefusedQuery):
        check(sql)


@pytest.mark.parametrize("sql", ["select * from read_csv('/etc/passwd')", "from read_text('x')"])
def test_file_functions_are_refused(sql):
    with pytest.raises(RefusedQuery):
        check(sql, "duckdb")


@pytest.mark.parametrize("limit", ["", " limit 999999", " limit all"])
def test_the_result_is_always_bounded(limit):
    assert check(f"select * from fct_trip{limit}").endswith(f"LIMIT {MAX_ROWS}")


def test_a_small_limit_is_kept():
    assert check("select * from fct_trip limit 5").endswith("LIMIT 5")


class FakeClient:
    """Answers in order, and keeps what it was sent."""

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []
        self.beta = SimpleNamespace(messages=SimpleNamespace(parse=self.parse))

    def parse(self, **request):
        self.calls.append({**request, "messages": list(request["messages"])})
        answer = self.answers.pop(0)
        return SimpleNamespace(stop_reason="end_turn", parsed_output=answer, content=["block"])


def reply(sql, answerable=True):
    return SqlAnswer(answerable=answerable, sql=sql, explanation="x")


def test_a_refused_query_goes_back_once_with_the_reason():
    client = FakeClient(reply("select * from silver.trips"), reply("select 1 from fct_trip"))
    result = ask(client, "q", "system", lambda sql: [(1,)])
    assert result.rows == [(1,)]
    assert "silver.trips" in client.calls[1]["messages"][-1]["content"]


def test_nothing_runs_when_both_queries_are_refused():
    client = FakeClient(reply("drop table fct_trip"), reply("delete from fct_trip"))
    ran = []
    with pytest.raises(RefusedQuery):
        ask(client, "q", "system", ran.append)
    assert ran == []


def test_a_question_without_an_answer_runs_nothing():
    ran = []
    result = ask(FakeClient(reply("", answerable=False)), "météo ?", "system", ran.append)
    assert not result.answerable and ran == []


def test_the_prompt_carries_the_dbt_descriptions():
    prompt = describe({"fct_trip": [("source_month", "varchar")]}, "Trino")
    assert "Mois du fichier TLC d'origine" in prompt
