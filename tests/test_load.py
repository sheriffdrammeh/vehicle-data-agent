"""Tests for the pure parts of load. No BigQuery calls, no network, never the real Parquet."""

from __future__ import annotations

from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from google.auth import impersonated_credentials
from google.auth.credentials import AnonymousCredentials
from google.oauth2 import credentials as user_credentials
from google.oauth2 import service_account

from vehicle_data_agent.load import (
    ALLOWED_VALUES,
    POSTED_AT_FIRST_DATE,
    POSTED_AT_LAST_DATE,
    SCHEMA,
    SCOPES,
    TABLE_DESCRIPTION,
    build_job_config,
    check_allowed_values,
    check_parquet,
    check_posted_at_range,
    check_row_count,
    check_user_credentials,
)
from vehicle_data_agent.transform import (
    MAX_ODOMETER_MILES,
    MAX_PRICE_USD,
    MIN_PRICE_USD,
    NEW_CONDITION,
    PLACEHOLDER_MODEL_YEAR,
    clean,
)

DESCRIPTIONS = {field.name: field.description for field in SCHEMA}
SA_EMAIL = "sa@example.iam.gserviceaccount.com"


@pytest.fixture
def write_parquet(tmp_path, make_raw):
    """Write clean(make_raw(**columns)) to a Parquet file the way transform does."""

    def _write(**columns: list) -> Path:
        path = tmp_path / "vehicles.parquet"
        clean(make_raw(**columns)).to_parquet(path, engine="pyarrow", index=False)
        return path

    return _write


def bigquery_type(arrow_type: pa.DataType) -> str:
    """The BigQuery type a Parquet column of this Arrow type loads as."""
    if pa.types.is_dictionary(arrow_type):
        arrow_type = arrow_type.value_type
    if pa.types.is_int64(arrow_type):
        return "INTEGER"
    if pa.types.is_string(arrow_type) or pa.types.is_large_string(arrow_type):
        return "STRING"
    if pa.types.is_timestamp(arrow_type) and arrow_type.tz == "UTC":
        return "TIMESTAMP"
    raise AssertionError(f"No BigQuery type mapped for Arrow type {arrow_type}")


# ------------------------------------------------------------ descriptions

def test_every_transform_output_column_has_a_description_in_order(make_raw):
    assert list(DESCRIPTIONS) == list(clean(make_raw()).columns)


def test_every_description_is_non_empty_and_within_bigquery_limits():
    for name, description in DESCRIPTIONS.items():
        assert description and description.strip(), name
        assert len(description) <= 1024, name
    assert len(TABLE_DESCRIPTION) <= 16384


def test_table_description_states_source_period_and_units():
    for phrase in ("Craigslist", "United States", "April–May 2021", "USD", "miles", "UTC"):
        assert phrase in TABLE_DESCRIPTION, phrase


def test_null_descriptions_state_the_transform_cutoffs():
    assert f"{MIN_PRICE_USD:,}" in DESCRIPTIONS["price_usd"]
    assert f"{MAX_PRICE_USD:,}" in DESCRIPTIONS["price_usd"]
    assert f"{MAX_ODOMETER_MILES:,}" in DESCRIPTIONS["odometer_miles"]
    assert f"'{NEW_CONDITION}'" in DESCRIPTIONS["odometer_miles"]
    assert str(PLACEHOLDER_MODEL_YEAR) in DESCRIPTIONS["model_year"]


def test_declared_types_match_the_parquet_transform_writes(write_parquet):
    path = write_parquet(price=[15_000.0, None], model=["f-150", None])
    arrow_schema = pq.read_schema(path)
    for field in SCHEMA:
        assert field.field_type == bigquery_type(arrow_schema.field(field.name).type), field.name


# ---------------------------------------------------------- allowed values

def test_allowed_values_are_for_string_columns_of_the_schema():
    types = {field.name: field.field_type for field in SCHEMA}
    for column in ALLOWED_VALUES:
        assert types.get(column) == "STRING", column


def test_every_allowed_value_is_listed_in_its_description():
    for column, allowed in ALLOWED_VALUES.items():
        for value in allowed:
            assert f"'{value}'" in DESCRIPTIONS[column], (column, value)


def test_check_allowed_values_passes_on_listed_values_and_nulls(write_parquet):
    path = write_parquet(fuel=["gas", None], type=["SUV", None], state=["ma", "dc"])
    check_allowed_values(path)


def test_check_allowed_values_names_each_column_and_its_unexpected_values(write_parquet):
    path = write_parquet(fuel=["gas", "kerosene"], state=["ma", "zz"])
    with pytest.raises(SystemExit) as excinfo:
        check_allowed_values(path)
    message = str(excinfo.value)
    assert "fuel: ['kerosene']" in message
    assert "state: ['zz']" in message
    assert "type" not in message.split("\n", 1)[1]  # columns without problems are not named


# ---------------------------------------------------------- posted_at range

def test_posted_at_range_is_stated_in_both_descriptions():
    for description in (TABLE_DESCRIPTION, DESCRIPTIONS["posted_at"]):
        assert POSTED_AT_FIRST_DATE.isoformat() in description
        assert POSTED_AT_LAST_DATE.isoformat() in description


def test_check_posted_at_range_passes_on_both_boundaries_and_nulls(write_parquet):
    path = write_parquet(posting_date=[
        f"{POSTED_AT_FIRST_DATE.isoformat()}T00:00:00+0000",
        f"{POSTED_AT_LAST_DATE.isoformat()}T23:59:59+0000",
        None,
    ])
    check_posted_at_range(path)


def test_check_posted_at_range_passes_when_every_value_is_null(write_parquet):
    check_posted_at_range(write_parquet(posting_date=[None, None]))


@pytest.mark.parametrize("posting_date", [
    "2021-04-03T23:59:59+0000",  # one second before the first date
    "2021-05-06T00:00:00+0000",  # first second after the last date
    "2021-05-05T20:00:00-0400",  # local 5 May, but 6 May in UTC
], ids=["before", "after", "after_in_utc"])
def test_check_posted_at_range_fails_outside_the_range(write_parquet, posting_date):
    path = write_parquet(posting_date=["2021-04-15T10:00:00-0400", posting_date])
    with pytest.raises(SystemExit, match=r"^1 posted_at value\(s\) outside the described range"):
        check_posted_at_range(path)


# ------------------------------------------------------------ parquet file

def test_check_parquet_returns_the_row_count(write_parquet):
    assert check_parquet(write_parquet(id=[1, 2, 3])) == 3


@pytest.mark.parametrize("change", ["missing", "renamed", "reordered"])
def test_check_parquet_fails_when_columns_differ_from_schema(tmp_path, make_raw, change):
    frame = clean(make_raw())
    if change == "missing":
        frame = frame.drop(columns="model")
    elif change == "renamed":
        frame = frame.rename(columns={"price_usd": "price"})
    else:
        frame = frame[list(reversed(frame.columns))]
    path = tmp_path / "vehicles.parquet"
    frame.to_parquet(path, engine="pyarrow", index=False)
    with pytest.raises(SystemExit, match="do not match"):
        check_parquet(path)


# --------------------------------------------------------------- job config

def test_job_config_truncates_and_carries_schema_and_descriptions():
    config = build_job_config()
    assert config.write_disposition == "WRITE_TRUNCATE"
    assert config.source_format == "PARQUET"
    assert [(f.name, f.field_type, f.description) for f in config.schema] == [
        (f.name, f.field_type, f.description) for f in SCHEMA
    ]
    assert config.destination_table_description == TABLE_DESCRIPTION


# -------------------------------------------------------------- credentials

def test_user_credentials_are_accepted():
    check_user_credentials(user_credentials.Credentials(token="dummy"))


@pytest.mark.parametrize("make_credentials", [
    lambda: service_account.Credentials(
        signer=object(), service_account_email=SA_EMAIL,
        token_uri="https://oauth2.googleapis.com/token",
    ),
    lambda: impersonated_credentials.Credentials(
        source_credentials=user_credentials.Credentials(token="dummy"),
        target_principal=SA_EMAIL, target_scopes=list(SCOPES),
    ),
    AnonymousCredentials,
], ids=["service_account", "impersonated", "anonymous"])
def test_non_user_credentials_are_refused(make_credentials):
    with pytest.raises(SystemExit, match="Refusing to load"):
        check_user_credentials(make_credentials())


# ---------------------------------------------------------------- row count

def test_equal_row_counts_pass():
    check_row_count(426_880, 426_880)


@pytest.mark.parametrize("actual", [426_879, 0, None])
def test_unequal_or_unknown_row_count_fails_with_both_counts(actual):
    with pytest.raises(SystemExit, match="426,880") as excinfo:
        check_row_count(426_880, actual)
    assert "mismatch" in str(excinfo.value)
