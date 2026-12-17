"""Clean the raw Craigslist used-vehicles CSV into a Parquet file for BigQuery.

Every row is kept: invalid values become null, rows are never dropped, so
counts stay correct. Rules and their evidence are the constants below.

Usage:
    uv run python -m vehicle_data_agent.transform data/raw/vehicles.csv data/processed/vehicles.parquet
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pandas as pd

from vehicle_data_agent.schema import DTYPES

# -------------------------------------------------------------------- rules

# 100 % null (docs/data-profile.md, Columns).
DROPPED_COLUMNS = ("county",)
# Below this, prices look like down or monthly payments (docs/price-cutoff.md, Conclusion).
MIN_PRICE_USD = 1_000
# Judgement, not measured: listings thin out sharply above 100,000 and include placeholder values up to 3.7 billion; 124 listings above (docs/data-profile.md, Cutoff candidates / price).
MAX_PRICE_USD = 200_000
# Judgement, not measured: heavy-duty diesel trucks can plausibly exceed 300,000 miles, so the cutoff is set higher; 1,386 listings above (docs/data-profile.md, Cutoff candidates / odometer).
MAX_ODOMETER_MILES = 500_000
# 12 listings at this placeholder year (docs/data-profile.md, Cutoff candidates / year).
PLACEHOLDER_MODEL_YEAR = 1900
# Odometer 0 is plausible only for this condition; 8 such listings (docs/data-profile.md, Cutoff candidates / odometer).
NEW_CONDITION = "new"

READ_DTYPES = {c: t for c, t in DTYPES.items() if c not in DROPPED_COLUMNS}
RENAMES = {
    "price": "price_usd",
    "odometer": "odometer_miles",
    "year": "model_year",
    "posting_date": "posted_at",
}
INTEGER_COLUMNS = ("price", "odometer", "year")


# ------------------------------------------------------------------ reading

def read_raw(source) -> pd.DataFrame:
    """Read only the schema's columns minus DROPPED_COLUMNS; raises if any is missing."""
    return pd.read_csv(source, usecols=list(READ_DTYPES), dtype=READ_DTYPES, engine="c")


# --------------------------------------------------------------- cleaning

def _parse_posting_date(s: pd.Series) -> pd.Series:
    return pd.to_datetime(s, utc=True, format="ISO8601", errors="coerce").dt.as_unit("us")


def rule_masks(df: pd.DataFrame) -> dict[tuple[str, str], pd.Series]:
    """Per rule, keyed (raw column, label): True where the rule nulls a value."""
    price, odo, year = df["price"], df["odometer"], df["year"]
    not_new = ~(df["condition"] == NEW_CONDITION)  # null condition counts as not new
    raw_dates = df["posting_date"]
    return {
        ("price", f"price < {MIN_PRICE_USD:,}"): price < MIN_PRICE_USD,
        ("price", f"price > {MAX_PRICE_USD:,}"): price > MAX_PRICE_USD,
        ("odometer", "odometer = 0, condition not new"): (odo == 0) & not_new,
        ("odometer", f"odometer > {MAX_ODOMETER_MILES:,}"): odo > MAX_ODOMETER_MILES,
        ("year", f"year = {PLACEHOLDER_MODEL_YEAR}"): year == PLACEHOLDER_MODEL_YEAR,
        ("posting_date", "posting_date unparseable"):
            raw_dates.notna() & _parse_posting_date(raw_dates).isna(),
    }


def clean(df: pd.DataFrame) -> pd.DataFrame:
    """Apply every rule to a raw frame; returns a new frame with the same rows."""
    out = df[list(READ_DTYPES)].copy()  # also drops any column outside the schema
    for (column, _), mask in rule_masks(df).items():
        out[column] = out[column].mask(mask)
    for column in INTEGER_COLUMNS:
        out[column] = out[column].astype("Int64")  # raises on non-integral values
    out["type"] = out["type"].str.lower().astype("category")
    out["posting_date"] = _parse_posting_date(out["posting_date"])
    return out.rename(columns=RENAMES)


# --------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Clean the raw vehicles CSV into Parquet.")
    parser.add_argument("csv", type=Path, help="Path to vehicles.csv")
    parser.add_argument("parquet", type=Path, help="Output Parquet path")
    args = parser.parse_args(argv)

    if not args.csv.is_file():
        parser.error(f"file not found: {args.csv}")

    raw = read_raw(args.csv)
    masks = rule_masks(raw)
    cleaned = clean(raw)
    if len(cleaned) != len(raw):
        raise SystemExit(f"Row count changed: {len(raw):,} -> {len(cleaned):,}")

    args.parquet.parent.mkdir(parents=True, exist_ok=True)
    cleaned.to_parquet(args.parquet, engine="pyarrow", index=False)

    type_changed = int((raw["type"].astype("string") != cleaned["type"].astype("string")).sum())
    print(f"Rows read: {len(raw):,}", file=sys.stderr)
    print(f"Rows written: {len(cleaned):,}", file=sys.stderr)
    print("Values nulled per rule:", file=sys.stderr)
    for (_, label), mask in masks.items():
        print(f"  {label:<34}{int(mask.sum()):>10,}", file=sys.stderr)
    print(f"Values changed by lowercasing type: {type_changed:,}", file=sys.stderr)
    print(f"Parquet written to {args.parquet}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
