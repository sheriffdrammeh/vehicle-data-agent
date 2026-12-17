"""Load the cleaned vehicles Parquet into BigQuery as vehicle-data-agent.vehicles.listings.

Runs as your own Google user through Application Default Credentials, never as
the agent's service account. Every run replaces the table (WRITE_TRUNCATE),
including its schema, column descriptions and table description.

Usage:
    gcloud auth application-default login   # without --impersonate-service-account
    uv run python -m vehicle_data_agent.load data/processed/vehicles.parquet
"""

from __future__ import annotations

import argparse
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import google.auth
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq
from google.cloud import bigquery
from google.oauth2.credentials import Credentials as UserCredentials

from vehicle_data_agent.transform import (
    MAX_ODOMETER_MILES,
    MAX_PRICE_USD,
    MIN_PRICE_USD,
    NEW_CONDITION,
    PLACEHOLDER_MODEL_YEAR,
)

PROJECT_ID = "vehicle-data-agent"
TABLE_ID = f"{PROJECT_ID}.vehicles.listings"
LOCATION = "EU"
SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)

# ------------------------------------------------------------- descriptions
# The only place table and column descriptions are defined. They are written
# for an LLM that generates SQL: units, allowed values and what NULL means.
# Cutoffs come from the transform constants so the text follows the rules.
# Allowed values and the posted_at range are checked against the Parquet
# before loading, so the text cannot drift from the data.

# First and last posting date, inclusive, as UTC dates (docs/data-profile.md, Posting date).
POSTED_AT_FIRST_DATE = date(2021, 4, 4)
POSTED_AT_LAST_DATE = date(2021, 5, 5)

# Every value a categorical column may hold. Descriptions are built from this,
# and check_allowed_values() refuses to load data with any other value.
ALLOWED_VALUES: dict[str, tuple[str, ...]] = {
    "condition": ("new", "like new", "excellent", "good", "fair", "salvage"),
    "cylinders": (
        "3 cylinders", "4 cylinders", "5 cylinders", "6 cylinders",
        "8 cylinders", "10 cylinders", "12 cylinders", "other",
    ),
    "fuel": ("gas", "diesel", "hybrid", "electric", "other"),
    "title_status": ("clean", "rebuilt", "salvage", "lien", "missing", "parts only"),
    "transmission": ("automatic", "manual", "other"),
    "drive": ("4wd", "fwd", "rwd"),
    "size": ("sub-compact", "compact", "mid-size", "full-size"),
    "type": (
        "sedan", "suv", "pickup", "truck", "coupe", "hatchback", "wagon", "van",
        "mini-van", "convertible", "offroad", "bus", "other",
    ),
    "paint_color": (
        "black", "blue", "brown", "custom", "green", "grey", "orange", "purple",
        "red", "silver", "white", "yellow",
    ),
    "state": (
        "ak", "al", "ar", "az", "ca", "co", "ct", "dc", "de", "fl", "ga", "hi", "ia",
        "id", "il", "in", "ks", "ky", "la", "ma", "md", "me", "mi", "mn", "mo", "ms",
        "mt", "nc", "nd", "ne", "nh", "nj", "nm", "nv", "ny", "oh", "ok", "or", "pa",
        "ri", "sc", "sd", "tn", "tx", "ut", "va", "vt", "wa", "wi", "wv", "wy",
    ),
}


def _one_of(column: str) -> str:
    """'one of: 'a', 'b', ...' for a column's allowed values."""
    return "one of: " + ", ".join(f"'{v}'" for v in ALLOWED_VALUES[column])


POSTED_AT_RANGE = (
    f"from {POSTED_AT_FIRST_DATE.isoformat()} to {POSTED_AT_LAST_DATE.isoformat()} UTC"
)
BLANK = "NULL when the seller left it blank."

TABLE_DESCRIPTION = (
    f"Used-vehicle listings from Craigslist in the United States, posted in "
    f"{POSTED_AT_FIRST_DATE:%B}–{POSTED_AT_LAST_DATE:%B %Y} (posted_at {POSTED_AT_RANGE}). "
    "One row per listing; id is unique. "
    "price_usd is the seller's asking price in US dollars (USD), not a sale price. "
    "odometer_miles is in miles. posted_at is a UTC timestamp. "
    "Cleaning never dropped rows: implausible values were set to NULL instead, so COUNT(*) "
    "counts every listing, while AVG, MIN and MAX skip the NULLs. Each column description "
    "says what NULL means. Text categories are lowercase unless a column says otherwise. "
    "Not included: free-text descriptions, VINs, coordinates and URLs. "
    "Source: Craigslist used cars dataset (CC BY 4.0)."
)

SCHEMA: tuple[bigquery.SchemaField, ...] = (
    bigquery.SchemaField("id", "INTEGER", description=(
        "Craigslist listing id. Unique, never NULL. An identifier only; it has no order or meaning."
    )),
    bigquery.SchemaField("region", "STRING", description=(
        "Craigslist region (local site) the listing was posted on, as Craigslist names it, "
        "e.g. 'boston'; about 400 values, not all lowercase. Never NULL. Finer-grained than state."
    )),
    bigquery.SchemaField("price_usd", "INTEGER", description=(
        f"Asking price in whole US dollars (USD). NULL when the listed price was below "
        f"{MIN_PRICE_USD:,} USD (mostly 0, or down or monthly payments rather than a vehicle price) "
        f"or above {MAX_PRICE_USD:,} USD (implausible for a used-vehicle listing). The source had "
        f"no missing prices, so NULL always means one of these two cutoffs."
    )),
    bigquery.SchemaField("model_year", "INTEGER", description=(
        f"Model year of the vehicle, e.g. 2015. NULL when missing in the source or when it was "
        f"the placeholder year {PLACEHOLDER_MODEL_YEAR}. May be one year after the year of "
        f"posted_at, because next year's models go on sale early."
    )),
    bigquery.SchemaField("manufacturer", "STRING", description=(
        "Vehicle make, lowercase, e.g. 'ford', 'chevrolet', 'mercedes-benz'. " + BLANK
    )),
    bigquery.SchemaField("model", "STRING", description=(
        "Model as typed by the seller: free text, not standardised, often with trim or extra "
        "words and inconsistent spelling and case. Match with LOWER(model) LIKE '%...%' rather "
        "than equality. " + BLANK
    )),
    bigquery.SchemaField("condition", "STRING", description=(
        f"Condition stated by the seller, {_one_of('condition')}. " + BLANK
    )),
    bigquery.SchemaField("cylinders", "STRING", description=(
        f"Engine cylinders as text, {_one_of('cylinders')}. For a number use "
        "SAFE_CAST(REGEXP_EXTRACT(cylinders, r'^(\\d+)') AS INT64). " + BLANK
    )),
    bigquery.SchemaField("fuel", "STRING", description=(
        f"Fuel type, {_one_of('fuel')}. " + BLANK
    )),
    bigquery.SchemaField("odometer_miles", "INTEGER", description=(
        f"Odometer reading in miles. NULL when missing in the source, when above "
        f"{MAX_ODOMETER_MILES:,} miles (implausible), or when 0 and condition is not "
        f"'{NEW_CONDITION}' (0 miles is only plausible for a new vehicle; a NULL condition "
        f"counts as not new)."
    )),
    bigquery.SchemaField("title_status", "STRING", description=(
        f"Legal title status, {_one_of('title_status')}. 'clean' is the normal case. " + BLANK
    )),
    bigquery.SchemaField("transmission", "STRING", description=(
        f"Transmission, {_one_of('transmission')}. " + BLANK
    )),
    bigquery.SchemaField("drive", "STRING", description=(
        f"Drivetrain, {_one_of('drive')}. " + BLANK
    )),
    bigquery.SchemaField("size", "STRING", description=(
        f"Size class, {_one_of('size')}. Mostly NULL. " + BLANK
    )),
    bigquery.SchemaField("type", "STRING", description=(
        f"Body type, lowercased during cleaning, {_one_of('type')}. "
        "Note 'pickup' and 'truck' are separate values. " + BLANK
    )),
    bigquery.SchemaField("paint_color", "STRING", description=(
        f"Exterior colour, {_one_of('paint_color')}. " + BLANK
    )),
    bigquery.SchemaField("state", "STRING", description=(
        f"US state as a lowercase two-letter postal code ('dc' is the District of Columbia), "
        f"{_one_of('state')}. Never NULL."
    )),
    bigquery.SchemaField("posted_at", "TIMESTAMP", description=(
        f"When the listing was posted, in UTC; {POSTED_AT_RANGE}. The seller's local time "
        f"zone is not stored. NULL when missing in the source or unparseable."
    )),
)


# ------------------------------------------------------------------ checks

def check_user_credentials(credentials: object) -> None:
    """Refuse anything but end-user OAuth credentials (no service account, no impersonation)."""
    if not isinstance(credentials, UserCredentials):
        kind = f"{type(credentials).__module__}.{type(credentials).__name__}"
        raise SystemExit(
            f"Refusing to load: Application Default Credentials are {kind}, not your own user. "
            "Run `gcloud auth application-default login` without "
            "--impersonate-service-account, and unset GOOGLE_APPLICATION_CREDENTIALS."
        )


def check_parquet(path: Path) -> int:
    """Check the Parquet columns match SCHEMA by name and order; return its row count.

    Reads only the file footer.
    """
    parquet = pq.ParquetFile(path)
    actual = parquet.schema_arrow.names
    expected = [field.name for field in SCHEMA]
    if actual != expected:
        raise SystemExit(
            f"Parquet columns do not match the BigQuery schema.\n"
            f"  expected: {expected}\n  found:    {actual}"
        )
    return parquet.metadata.num_rows


def check_allowed_values(path: Path) -> None:
    """Fail when a non-null value of an ALLOWED_VALUES column is not in its list.

    Reads only those columns. Their descriptions list the allowed values, so a
    value outside the list would make the descriptions wrong for the LLM.
    """
    table = pq.read_table(path, columns=list(ALLOWED_VALUES))
    problems = []
    for column, allowed in ALLOWED_VALUES.items():
        found = pc.unique(table[column].cast(pa.string())).drop_null().to_pylist()
        unexpected = sorted(set(found) - set(allowed))
        if unexpected:
            problems.append(f"  {column}: {unexpected}")
    if problems:
        raise SystemExit(
            "Values outside ALLOWED_VALUES; the column descriptions would be wrong. "
            "Review them and update ALLOWED_VALUES in load.py:\n" + "\n".join(problems)
        )


def check_posted_at_range(path: Path) -> None:
    """Fail when a non-null posted_at falls outside the range the descriptions state.

    Reads only posted_at. The range is POSTED_AT_FIRST_DATE to POSTED_AT_LAST_DATE,
    inclusive, as UTC dates.
    """
    column = pq.read_table(path, columns=["posted_at"])["posted_at"]
    start = datetime.combine(POSTED_AT_FIRST_DATE, time(), tzinfo=UTC)
    end = datetime.combine(POSTED_AT_LAST_DATE + timedelta(days=1), time(), tzinfo=UTC)
    outside = pc.or_(pc.less(column, pa.scalar(start, column.type)),
                     pc.greater_equal(column, pa.scalar(end, column.type)))
    count = pc.sum(outside).as_py() or 0
    if count:
        found = pc.min_max(column).as_py()
        raise SystemExit(
            f"{count:,} posted_at value(s) outside the described range {POSTED_AT_RANGE}; "
            f"found {found['min']} to {found['max']}. The descriptions would be wrong. "
            "Review and update POSTED_AT_FIRST_DATE and POSTED_AT_LAST_DATE in load.py."
        )


def check_row_count(expected: int, actual: int | None) -> None:
    """Fail loudly when the table does not hold exactly the Parquet's rows."""
    if actual != expected:
        raise SystemExit(
            f"Row count mismatch for {TABLE_ID}: Parquet has {expected:,} rows, the table has "
            f"{actual if actual is None else format(actual, ',')}. WRITE_TRUNCATE has already "
            f"replaced the table; do not use it until this is resolved."
        )


# ---------------------------------------------------------------- loading

def build_job_config() -> bigquery.LoadJobConfig:
    """Load job that replaces the table with an explicit, described schema."""
    return bigquery.LoadJobConfig(
        source_format=bigquery.SourceFormat.PARQUET,
        write_disposition=bigquery.WriteDisposition.WRITE_TRUNCATE,
        schema=list(SCHEMA),
        destination_table_description=TABLE_DESCRIPTION,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=f"Load the vehicles Parquet into {TABLE_ID}.")
    parser.add_argument("parquet", type=Path, help="Path to vehicles.parquet")
    args = parser.parse_args(argv)

    if not args.parquet.is_file():
        parser.error(f"file not found: {args.parquet}")

    expected_rows = check_parquet(args.parquet)
    check_allowed_values(args.parquet)
    check_posted_at_range(args.parquet)

    credentials, _ = google.auth.default(scopes=SCOPES)
    check_user_credentials(credentials)
    client = bigquery.Client(project=PROJECT_ID, credentials=credentials, location=LOCATION)

    print(f"Loading {expected_rows:,} rows into {TABLE_ID} ({LOCATION})...", file=sys.stderr)
    with args.parquet.open("rb") as source:
        job = client.load_table_from_file(
            source, TABLE_ID, job_config=build_job_config(), location=LOCATION
        )
    job.result()  # waits; raises if the job failed

    table = client.get_table(TABLE_ID)
    check_row_count(expected_rows, table.num_rows)

    print(f"Rows loaded: {table.num_rows:,}", file=sys.stderr)
    print(f"Table: {TABLE_ID}", file=sys.stderr)
    print(f"Bytes stored: {table.num_bytes:,}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
