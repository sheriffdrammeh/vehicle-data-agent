"""Tests for the transform rules. Small in-memory frames only, never the real CSV."""

from __future__ import annotations

import io

import pandas as pd
import pytest

from vehicle_data_agent.schema import EXCLUDED_COLUMNS
from vehicle_data_agent.transform import (
    DROPPED_COLUMNS,
    READ_DTYPES,
    clean,
    read_raw,
    rule_masks,
)

EXPECTED_COLUMNS = [
    "id", "region", "price_usd", "model_year", "manufacturer", "model", "condition",
    "cylinders", "fuel", "odometer_miles", "title_status", "transmission", "drive",
    "size", "type", "paint_color", "state", "posted_at",
]


def values(s: pd.Series) -> list:
    """Series values with every kind of null as None, for plain list comparison."""
    return [None if pd.isna(v) else v for v in s]


# ------------------------------------------------------------------- price

def test_price_below_1000_is_null_and_1000_is_kept(make_raw):
    out = clean(make_raw(price=[999.0, 1_000.0]))
    assert values(out["price_usd"]) == [None, 1_000]


def test_price_above_200000_is_null_and_200000_is_kept(make_raw):
    out = clean(make_raw(price=[200_000.0, 200_001.0]))
    assert values(out["price_usd"]) == [200_000, None]


def test_price_zero_is_null(make_raw):
    out = clean(make_raw(price=[0.0]))
    assert values(out["price_usd"]) == [None]


# ---------------------------------------------------------------- odometer

def test_odometer_zero_is_kept_only_when_condition_is_new(make_raw):
    out = clean(make_raw(odometer=[0.0, 0.0, 0.0], condition=["new", "good", None]))
    assert values(out["odometer_miles"]) == [0, None, None]


def test_odometer_above_500000_is_null_and_500000_is_kept(make_raw):
    out = clean(make_raw(odometer=[500_000.0, 500_001.0]))
    assert values(out["odometer_miles"]) == [500_000, None]


# -------------------------------------------------------------------- year

def test_year_1900_is_null_and_1901_is_kept(make_raw):
    out = clean(make_raw(year=[1900.0, 1901.0]))
    assert values(out["model_year"]) == [None, 1901]


# -------------------------------------------------------------------- type

def test_type_is_lowercased_and_nulls_stay_null(make_raw):
    out = clean(make_raw(type=["SUV", "sedan", None]))
    assert values(out["type"]) == ["suv", "sedan", None]


# ------------------------------------------------------------ posting date

def test_posting_date_becomes_utc_timestamp(make_raw):
    out = clean(make_raw(posting_date=[
        "2021-04-15T10:00:00-0400",
        "2021-04-15T10:00:00-1000",
        None,
        "not a date",
    ]))
    assert str(out["posted_at"].dtype) == "datetime64[us, UTC]"
    assert values(out["posted_at"]) == [
        pd.Timestamp("2021-04-15T14:00:00Z"),
        pd.Timestamp("2021-04-15T20:00:00Z"),
        None,
        None,
    ]


def test_unparseable_posting_date_is_counted_but_source_null_is_not(make_raw):
    masks = {label: m for (_, label), m in rule_masks(make_raw(
        posting_date=["2021-04-15T10:00:00-0400", None, "not a date"],
    )).items()}
    assert masks["posting_date unparseable"].tolist() == [False, False, True]


# ------------------------------------------------------- types and columns

def test_integer_columns_are_nullable_int64(make_raw):
    out = clean(make_raw(price=[15_000.0, None], odometer=[80_000.0, None], year=[2015.0, None]))
    for column in ("price_usd", "odometer_miles", "model_year"):
        assert str(out[column].dtype) == "Int64"
        assert values(out[column])[1] is None


def test_non_integral_number_raises_instead_of_rounding(make_raw):
    with pytest.raises((TypeError, ValueError)):
        clean(make_raw(price=[15_000.5]))


def test_output_columns_are_renamed_in_source_order(make_raw):
    assert list(clean(make_raw()).columns) == EXPECTED_COLUMNS


def test_other_columns_pass_through_unchanged(make_raw):
    raw = make_raw(region=["boston", "denver"], model=["f-150", None], state=["ma", "co"])
    out = clean(raw)
    untouched = [c for c in EXPECTED_COLUMNS if c in raw.columns and c != "type"]
    pd.testing.assert_frame_equal(out[untouched], raw[untouched])


def test_clean_does_not_modify_its_input(make_raw):
    raw = make_raw(price=[999.0], type=["SUV"])
    before = raw.copy()
    clean(raw)
    pd.testing.assert_frame_equal(raw, before)


# --------------------------------------------------------------- row count

def test_row_count_never_changes_even_when_every_rule_fires(make_raw):
    raw = make_raw(
        price=[999.0, 200_001.0, 15_000.0, 15_000.0, 15_000.0, 15_000.0],
        odometer=[80_000.0, 80_000.0, 0.0, 500_001.0, 80_000.0, 80_000.0],
        year=[2015.0, 2015.0, 2015.0, 2015.0, 1900.0, 2015.0],
        posting_date=["2021-04-15T10:00:00-0400"] * 5 + ["not a date"],
    )
    assert all(m.any() for m in rule_masks(raw).values())
    out = clean(raw)
    assert len(out) == len(raw)
    assert out["id"].tolist() == raw["id"].tolist()


# ------------------------------------------------------- data minimisation

def test_excluded_and_dropped_columns_are_absent_from_output(make_raw):
    raw = make_raw()
    for column in EXCLUDED_COLUMNS:
        raw[column] = "sensitive"
    out = clean(raw)
    for column in (*EXCLUDED_COLUMNS, *DROPPED_COLUMNS):
        assert column not in out.columns


def test_read_raw_never_loads_excluded_or_dropped_columns(make_raw):
    raw = make_raw()
    for column in EXCLUDED_COLUMNS:
        raw[column] = "sensitive"
    df = read_raw(io.StringIO(raw.to_csv(index=False)))
    assert list(df.columns) == list(READ_DTYPES)
    for column in (*EXCLUDED_COLUMNS, *DROPPED_COLUMNS):
        assert column not in df.columns


def test_read_raw_raises_when_a_schema_column_is_missing():
    header = [c for c in READ_DTYPES if c != "price"]
    with pytest.raises(ValueError, match="price"):
        read_raw(io.StringIO(",".join(header) + "\n"))
