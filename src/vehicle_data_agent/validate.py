"""Check SQL written by the model before anything is sent to BigQuery.

Pure: no network and no files. An allowlist: whatever is not recognised as a
plain SELECT on the listings table is refused. IAM already stops writes, but
not reads of public datasets (docs/agent-permissions.md), so the table rule
here is what keeps the agent to its own table.
"""

from __future__ import annotations

import sqlglot
from sqlglot import exp
from sqlglot.errors import SqlglotError
from sqlglot.tokens import Token, TokenType

from vehicle_data_agent.load import TABLE_ID

DIALECT = "bigquery"
MAX_LIMIT = 100  # every returned row is sent to the model

# The parts of a table reference that may be used. Others, such as time travel
# (FOR SYSTEM_TIME) and TABLESAMPLE, change which rows are read.
TABLE_ARGS = {"this", "db", "catalog", "alias", "joins", "pivots"}


def sql_problems(sql: str) -> list[str]:
    """Everything wrong with the SQL, worded for the model; empty when it may run."""
    try:
        tokens = sqlglot.tokenize(sql, dialect=DIALECT)
        statements = [s for s in sqlglot.parse(sql, dialect=DIALECT) if s is not None]
    except SqlglotError as error:
        return [f"The SQL could not be parsed: {_first_line(error)}"]

    if len(statements) != 1:
        return [f"Write exactly one statement, found {len(statements)}."]
    (statement,) = statements
    if type(statement) is not exp.Select:
        return ["Only a single SELECT statement is allowed."]

    return [
        *_syntax_problems(statement, tokens),
        *_table_problems(statement),
        *_function_problems(tokens),
        *_limit_problems(statement),
    ]


def _first_line(error: SqlglotError) -> str:
    return str(error).partition("\n")[0]


def _syntax_problems(statement: exp.Select, tokens: list[Token]) -> list[str]:
    problems = []
    if statement.find(exp.SetOperation):
        problems.append("UNION, INTERSECT and EXCEPT are not allowed.")
    # sqlglot rewrites pipes into a normal SELECT and can put LIMIT in the wrong
    # place: "LIMIT 1 |> CROSS JOIN t" would look like a query limited to 1 row.
    if any(token.token_type is TokenType.PIPE_GT for token in tokens):
        problems.append("Pipe syntax (|>) is not allowed.")
    return problems


def _table_problems(statement: exp.Select) -> list[str]:
    """Only the listings table, by its full name, and the query's own CTEs."""
    problems = []
    cte_names = {cte.alias.lower() for cte in statement.find_all(exp.CTE)}
    # A CTE named like the full table would hide the real one.
    if any("." in name for name in cte_names):
        problems.append("CTE names must not contain dots.")

    reads_listings = False
    for table in statement.find_all(exp.Table):
        if not isinstance(table.this, exp.Identifier):
            problems.append("Table functions are not allowed.")
            continue
        name = ".".join(part for part in (table.catalog, table.db, table.name) if part)
        if name == TABLE_ID:
            reads_listings = True
        elif "." in name or name.lower() not in cte_names:
            problems.append(f"Table `{name}` is not allowed; use only `{TABLE_ID}`.")
        if {arg for arg, value in table.args.items() if value} - TABLE_ARGS:
            problems.append(f"Read `{name}` as it is, without time travel or sampling.")
    if not reads_listings:
        problems.append(f"The query must read `{TABLE_ID}`.")
    return problems


def _function_problems(tokens: list[Token]) -> list[str]:
    """No functions called by a dotted name, except SAFE.*.

    These are stored functions, and namespaces such as ML and AI that reach
    other resources. Works on tokens because sqlglot gives each kind of call
    its own node type.
    """
    problems = []
    for i, token in enumerate(tokens[:-1]):
        if tokens[i + 1].token_type is not TokenType.L_PAREN:
            continue
        parts = [token.text]
        while i >= 2 and tokens[i - 1].token_type is TokenType.DOT:
            i -= 2
            parts.insert(0, tokens[i].text)
        name = ".".join(parts)
        # Exactly SAFE.x: not SAFE.ML.x, and not `safe.x`, a function in a dataset "safe".
        is_safe = len(parts) == 2 and parts[0].upper() == "SAFE" and "." not in parts[1]
        if "." in name and not is_safe:
            problems.append(f"Function {name} is not allowed.")
    return problems


def _limit_problems(statement: exp.Select) -> list[str]:
    """A plain LIMIT on the outermost query; one in a subquery does not count."""
    limit = statement.args.get("limit")
    if limit is None:
        return [f"Add a LIMIT from 1 to {MAX_LIMIT} to the outermost query."]
    value = limit.expression if isinstance(limit, exp.Limit) else None
    if not (
        isinstance(value, exp.Literal) and value.is_int and 1 <= int(value.this) <= MAX_LIMIT
    ):
        return [f"The outermost LIMIT must be a whole number from 1 to {MAX_LIMIT}."]
    return []
