"""Tests for the prompt and the tool definition. Pure: no Claude, no BigQuery, no network."""

from __future__ import annotations

from google.cloud.bigquery import SchemaField

from vehicle_data_agent import prompt as module
from vehicle_data_agent.load import SCHEMA, TABLE_DESCRIPTION, TABLE_ID
from vehicle_data_agent.prompt import (
    EXAMPLE_SQL,
    LIMIT_RULE,
    TOOL,
    build_system_prompt,
    render_columns,
)
from vehicle_data_agent.validate import MAX_LIMIT, sql_problems


# ---------------------------------------------------- the table, from load

def test_prompt_describes_the_table_and_every_column_in_order():
    prompt = build_system_prompt()
    assert TABLE_ID in prompt
    assert TABLE_DESCRIPTION in prompt
    assert render_columns() in prompt
    assert render_columns().split("\n") == [
        f"- {field.name} ({field.field_type}): {field.description}" for field in SCHEMA
    ]


def test_prompt_follows_a_change_in_load(monkeypatch):
    """A copy of today's descriptions would pass the test above, but not this one."""
    monkeypatch.setattr(module, "TABLE_DESCRIPTION", "A new table description.")
    monkeypatch.setattr(module, "SCHEMA", (SchemaField("doors", "INTEGER", description="Doors."),))
    prompt = build_system_prompt()
    assert "A new table description." in prompt
    assert prompt.endswith("Columns:\n- doors (INTEGER): Doors.\n")
    assert TABLE_DESCRIPTION not in prompt


# ------------------------------------------------------------------- LIMIT

def test_limit_rule_covers_single_row_aggregates_and_the_validators_maximum():
    assert "Always" in LIMIT_RULE
    assert f"from 1 to {MAX_LIMIT}" in LIMIT_RULE
    assert "aggregates that return a single row" in LIMIT_RULE
    assert "use LIMIT 1" in LIMIT_RULE


def test_limit_rule_is_in_both_the_prompt_and_the_tool():
    assert LIMIT_RULE in build_system_prompt()
    assert LIMIT_RULE in TOOL["description"]


def test_example_is_an_aggregate_that_the_validator_accepts():
    assert EXAMPLE_SQL in build_system_prompt()
    assert "COUNT(*)" in EXAMPLE_SQL
    assert sql_problems(EXAMPLE_SQL) == []


# -------------------------------------------------------------------- tool

def test_tool_takes_exactly_one_sql_text_and_is_strict():
    schema = TOOL["input_schema"]
    assert TOOL["strict"] is True
    assert {name: spec["type"] for name, spec in schema["properties"].items()} == {"sql": "string"}
    assert schema["required"] == ["sql"]
    assert schema["additionalProperties"] is False


def test_prompt_names_the_tool():
    assert f"Call {TOOL['name']} " in build_system_prompt()
