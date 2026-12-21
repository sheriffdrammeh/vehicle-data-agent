"""Tests for the SQL validator. Pure: no Claude, no BigQuery, no network."""

from __future__ import annotations

import pytest
import sqlglot

from vehicle_data_agent.load import TABLE_ID
from vehicle_data_agent.validate import DIALECT, MAX_LIMIT, _function_problems, sql_problems

T = f"`{TABLE_ID}`"
PUBLIC = "`bigquery-public-data.usa_names.usa_1910_current`"

ONE_STATEMENT = "exactly one statement"
ONLY_SELECT = "Only a single SELECT"
NOT_ALLOWED = "is not allowed; use only"
MUST_READ = "The query must read"
AS_IT_IS = "without time travel or sampling"
ADD_LIMIT = "Add a LIMIT"
LIMIT_VALUE = "The outermost LIMIT must be"


# ---------------------------------------------------------------- allowed

@pytest.mark.parametrize("sql", [
    f"SELECT COUNT(*) AS n FROM {T} LIMIT 1",
    f"SELECT COUNT(*) AS n FROM {TABLE_ID} LIMIT 1;",
    f"SELECT id FROM `vehicle-data-agent`.vehicles.listings LIMIT {MAX_LIMIT}",
    f"WITH a AS (SELECT state FROM {T}) SELECT state FROM A LIMIT 5",
    f"SELECT n FROM (SELECT COUNT(*) AS n FROM {T}) LIMIT 1",
    f"SELECT l.id FROM {T} AS l WHERE l.state IN ('ca', 'wa') LIMIT 5 OFFSET 5",
    f"SELECT PERCENTILE_CONT(price_usd, 0.5) OVER () AS m FROM {T} LIMIT 1",
    f"SELECT SAFE.SQRT(price_usd) AS r FROM {T} LIMIT 1",
    f"SELECT v FROM {T}, UNNEST([1, 2]) AS v LIMIT 2",
    f"SELECT id FROM {T} WHERE model = 'a; DROP TABLE x |> ML.PREDICT(' LIMIT 1",
    f"SELECT id FROM {T} -- a comment\nLIMIT 1",
], ids=[
    "backticks", "bare_name_and_semicolon", "max_limit", "cte_in_other_case", "subquery",
    "alias_and_offset", "median", "safe_function", "unnest", "sql_inside_text", "comment",
])
def test_valid_sql_has_no_problems(sql):
    assert sql_problems(sql) == []


# ---------------------------------------------------------------- refused
# Each query breaks one rule, and the test asserts that only that rule is
# reported. That way no other rule can hide a broken one.

@pytest.mark.parametrize(("sql", "problem"), [
    # one statement
    ("", ONE_STATEMENT),
    (f"SELECT id FROM {T} LIMIT 1; SELECT id FROM {T} LIMIT 1", ONE_STATEMENT),
    (f"SELECT id FROM {T} LIMIT 1; DROP TABLE {T}", ONE_STATEMENT),
    (f"DECLARE x INT64; SELECT id FROM {T} LIMIT 1", ONE_STATEMENT),
    # SELECT only
    (f"DELETE FROM {T} WHERE TRUE", ONLY_SELECT),
    (f"UPDATE {T} SET state = 'ca' WHERE TRUE", ONLY_SELECT),
    (f"INSERT INTO {T} (id) VALUES (1)", ONLY_SELECT),
    (f"CREATE TABLE x AS SELECT id FROM {T} LIMIT 1", ONLY_SELECT),
    (f"DROP TABLE {T}", ONLY_SELECT),
    (f"EXPORT DATA OPTIONS (uri = 'gs://x') AS SELECT id FROM {T} LIMIT 1", ONLY_SELECT),
    ("EXECUTE IMMEDIATE 'SELECT 1'", ONLY_SELECT),
    ("CALL some.proc()", ONLY_SELECT),
    (f"SELECT id FROM {T} UNION ALL SELECT id FROM {T} LIMIT 1", ONLY_SELECT),
    (f"SELECT id FROM (SELECT id FROM {T} UNION ALL SELECT 1) LIMIT 1", "UNION"),
    (f"SELECT id FROM {T} LIMIT 1 |> CROSS JOIN {T}", "Pipe syntax"),
    # tables
    (f"SELECT l.id FROM {T} AS l JOIN {PUBLIC} ON TRUE LIMIT 1", NOT_ALLOWED),
    (f"SELECT (SELECT COUNT(*) FROM {PUBLIC}) FROM {T} LIMIT 1", NOT_ALLOWED),
    (f"WITH a AS (SELECT name FROM {PUBLIC}) SELECT id FROM {T}, a LIMIT 1", NOT_ALLOWED),
    (f"SELECT l.id FROM {T} AS l, vehicles.listings LIMIT 1", NOT_ALLOWED),
    (f"SELECT l.id FROM {T} AS l, listings LIMIT 1", NOT_ALLOWED),
    (f"SELECT l.id FROM {T} AS l, `vehicle-data-agent.vehicles.list*` LIMIT 1", NOT_ALLOWED),
    (f"SELECT l.id FROM {T} AS l, `vehicle-data-agent.vehicles.INFORMATION_SCHEMA.TABLES` "
     "LIMIT 1", NOT_ALLOWED),
    (f"SELECT l.id FROM {T} AS l, EXTERNAL_QUERY('c', 'SELECT 1') LIMIT 1", "Table functions"),
    ("SELECT 1 AS n LIMIT 1", MUST_READ),
    (f"WITH {T} AS (SELECT 1 AS id) SELECT id FROM {T} LIMIT 1", "CTE names"),
    (f"SELECT id FROM {T} FOR SYSTEM_TIME AS OF TIMESTAMP '2021-01-01' LIMIT 1", AS_IT_IS),
    (f"SELECT id FROM {T} TABLESAMPLE SYSTEM (10 PERCENT) LIMIT 1", AS_IT_IS),
    # functions
    (f"SELECT `p.d.f`(id) FROM {T} LIMIT 1", "Function p.d.f"),
    (f"SELECT p.d.f(id) FROM {T} LIMIT 1", "Function p.d.f"),
    (f"SELECT AI.GENERATE(model) FROM {T} LIMIT 1", "Function AI.GENERATE"),
    # The SAFE exception must not open other namespaces.
    (f"SELECT SAFE.p.d.f(id) FROM {T} LIMIT 1", "Function SAFE.p.d.f"),
    (f"SELECT `safe.f`(id) FROM {T} LIMIT 1", "Function safe.f"),
    # Refused by the parser; the next test covers the function rule.
    (f"SELECT SAFE.ML.PREDICT(id) FROM {T} LIMIT 1", "could not be parsed"),
    (f"SELECT safe.ml.predict(id) FROM {T} LIMIT 1", "could not be parsed"),
    # limit
    (f"SELECT id FROM {T}", ADD_LIMIT),
    (f"SELECT id FROM (SELECT id FROM {T} LIMIT 5)", ADD_LIMIT),
    (f"SELECT id FROM {T} LIMIT 0", LIMIT_VALUE),
    (f"SELECT id FROM {T} LIMIT {MAX_LIMIT + 1}", LIMIT_VALUE),
    (f"SELECT id FROM {T} LIMIT 5 + 500", LIMIT_VALUE),
    (f"SELECT id FROM {T} LIMIT @n", LIMIT_VALUE),
    (f"SELECT id FROM {T} FETCH FIRST 5 ROWS ONLY", LIMIT_VALUE),
])
def test_invalid_sql_reports_only_the_rule_it_breaks(sql, problem):
    (found,) = sql_problems(sql)
    assert problem in found


@pytest.mark.parametrize("name", ["SAFE.ML.PREDICT", "safe.ml.predict"])
def test_safe_exception_does_not_open_other_namespaces(name):
    """The rule itself, without the parser, which another sqlglot version may change."""
    assert _function_problems(sqlglot.tokenize(f"SELECT {name}(id)", dialect=DIALECT)) == [
        f"Function {name} is not allowed."
    ]


@pytest.mark.parametrize("sql", [
    "SELECT FROM WHERE", "SELECT 'open", "SELECT " + "(" * 3_000 + "1" + ")" * 3_000,
], ids=["syntax", "open_quote", "too_deep"])
def test_sql_that_cannot_be_parsed_is_refused(sql):
    (found,) = sql_problems(sql)
    assert found.startswith("The SQL could not be parsed: ")
    assert "\n" not in found


def test_every_broken_rule_is_reported_at_once():
    problems = sql_problems(f"SELECT ML.F(name) FROM {PUBLIC}")
    assert len(problems) == 4  # table, listings not read, function, LIMIT


def test_max_limit_is_the_approved_value():
    assert MAX_LIMIT == 100
