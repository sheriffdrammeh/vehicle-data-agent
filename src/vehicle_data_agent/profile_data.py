"""Profile the raw Craigslist used-vehicles CSV.

Produces an aggregate-only Markdown report (no individual rows, no free text)
so that cleaning and BigQuery schema decisions rest on measured facts.

The report is deterministic: it only changes when the data or the code changes.
Run-specific diagnostics (timestamp, memory, timing) go to stderr instead.

Usage:
    uv run python -m vehicle_data_agent.profile_data data/raw/vehicles.csv
"""

from __future__ import annotations

import argparse
import resource
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import pyarrow as pa

# Never read (data minimisation): free text, vehicle identifiers,
# precise location and URLs.
EXCLUDED_COLUMNS = ("description", "VIN", "lat", "long", "url", "region_url", "image_url")

# Explicit dtypes for every loaded column. Numeric measures are float64 because
# the source contains nulls and values such as "2014.0"; integrality is measured
# in the report instead of assumed.
DTYPES: dict[str, str] = {
    "id": "Int64",
    "region": "category",
    "price": "float64",
    "year": "float64",
    "manufacturer": "category",
    "model": "str",
    "condition": "category",
    "cylinders": "category",
    "fuel": "category",
    "odometer": "float64",
    "title_status": "category",
    "transmission": "category",
    "drive": "category",
    "size": "category",
    "type": "category",
    "paint_color": "category",
    "county": "category",
    "state": "category",
    "posting_date": "str",
}

NUMERIC_COLUMNS = ("price", "year", "odometer")
TOP_N = 15
TOP_N_COLUMNS = (
    "manufacturer", "condition", "fuel", "title_status",
    "transmission", "drive", "type", "state",
)
LARGE_VALUE = 1_000_000
DEFAULT_OUTPUT = Path("docs/data-profile.md")


# ---------------------------------------------------------------- formatting

def fmt_num(value: float, thousands: bool = True) -> str:
    if pd.isna(value):
        return "—"
    value = float(value)
    if value.is_integer():
        return f"{int(value):,}" if thousands else str(int(value))
    return f"{value:,.2f}" if thousands else f"{value:.2f}"


def fmt_pct(part: int, whole: int) -> str:
    return f"{(100 * part / whole) if whole else 0:.2f} %"


def fmt_bytes(n: float) -> str:
    for unit in ("B", "KiB", "MiB", "GiB"):
        if n < 1024:
            return f"{n:,.1f} {unit}"
        n /= 1024
    return f"{n:,.1f} TiB"


def md_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def md_table(headers: list[str], rows: list[list[object]], align: str) -> str:
    """align: one char per column, 'l' or 'r'."""
    sep = ["---:" if a == "r" else ":---" for a in align]
    lines = ["| " + " | ".join(headers) + " |", "| " + " | ".join(sep) + " |"]
    lines += ["| " + " | ".join(md_cell(c) for c in row) + " |" for row in rows]
    return "\n".join(lines)


def peak_rss_bytes() -> int:
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return rss if sys.platform == "darwin" else rss * 1024  # Linux reports KiB


# ------------------------------------------------------------------- loading

def load(path: Path) -> tuple[pd.DataFrame, list[str]]:
    header = list(pd.read_csv(path, nrows=0).columns)
    missing = [c for c in DTYPES if c not in header]
    if missing:
        raise SystemExit(f"Expected columns missing from CSV header: {missing}")
    df = pd.read_csv(path, usecols=list(DTYPES), dtype=DTYPES, engine="c")
    return df, header


# ---------------------------------------------------------------- sections

def section_overview(path: Path, header: list[str], df: pd.DataFrame) -> str:
    loaded = [c for c in header if c in DTYPES]
    skipped = [c for c in header if c not in DTYPES]
    ids = df["id"]
    dup_rows = int(ids.duplicated(keep="first").sum())
    dup_ids = int((ids.value_counts() > 1).sum())
    rows = [
        ["Source file", path.name],
        ["File size", f"{fmt_bytes(path.stat().st_size)} ({path.stat().st_size:,} bytes)"],
        ["Columns in header", len(header)],
        ["Columns loaded", len(loaded)],
        ["Columns never read", ", ".join(f"`{c}`" for c in skipped)],
        ["Parsed rows", fmt_num(len(df))],
        ["Null `id`", fmt_num(int(ids.isna().sum()))],
        ["Distinct `id`", fmt_num(int(ids.nunique()))],
        ["Duplicate rows by `id` (beyond first occurrence)", fmt_num(dup_rows)],
        ["`id` values occurring more than once", fmt_num(dup_ids)],
    ]
    return "## Overview\n\n" + md_table(["Metric", "Value"], rows, "lr")


def section_columns(df: pd.DataFrame, posting_ts: pd.Series) -> str:
    n = len(df)
    rows = []
    for col in df.columns:
        s = posting_ts if col == "posting_date" else df[col]
        nulls = int(s.isna().sum())
        rows.append([f"`{col}`", str(s.dtype), fmt_num(nulls), fmt_pct(nulls, n), fmt_num(int(s.nunique()))])
    note = (
        "`posting_date` is shown after parsing to UTC timestamps; "
        "nulls there include unparseable values (see Posting date)."
    )
    return "## Columns\n\n" + md_table(
        ["Column", "Dtype", "Nulls", "Null %", "Distinct (non-null)"], rows, "llrrr"
    ) + "\n\n" + note


def section_numeric(df: pd.DataFrame, posting_year: pd.Series) -> str:
    stat_rows = []
    for col in NUMERIC_COLUMNS:
        s = df[col].dropna()
        q = s.quantile([0.01, 0.5, 0.99])
        thousands = col != "year"
        non_integer = int((s != s.round()).sum())
        stat_rows.append([
            f"`{col}`", fmt_num(len(s)),
            fmt_num(s.min(), thousands), fmt_num(q[0.01], thousands),
            fmt_num(q[0.5], thousands), fmt_num(q[0.99], thousands),
            fmt_num(s.max(), thousands), fmt_num(non_integer),
        ])
    stats = md_table(
        ["Column", "Non-null", "Min", "P1", "P50", "P99", "Max", "Non-integer values"],
        stat_rows, "lrrrrrrr",
    )

    n = len(df)
    price, odo, year = df["price"], df["odometer"], df["year"]
    comparable = year.notna() & posting_year.notna()
    checks = [
        ("`price` = 0", int((price == 0).sum())),
        (f"`price` > {LARGE_VALUE:,}", int((price > LARGE_VALUE).sum())),
        ("`odometer` = 0", int((odo == 0).sum())),
        (f"`odometer` > {LARGE_VALUE:,}", int((odo > LARGE_VALUE).sum())),
        ("`year` < 1900", int((year < 1900).sum())),
        ("`year` > posting year (local)", int((year[comparable] > posting_year[comparable]).sum())),
        ("`year` not comparable (year or posting date missing)", int((~comparable).sum())),
    ]
    sus = md_table(
        ["Check", "Rows", "% of rows"],
        [[label, fmt_num(c), fmt_pct(c, n)] for label, c in checks], "lrr",
    )
    return "## Numeric columns\n\n" + stats + "\n\n### Suspicious values\n\n" + sus


def section_posting_date(raw: pd.Series, ts: pd.Series) -> str:
    n = len(raw)
    raw_nulls = int(raw.isna().sum())
    unparseable = int(ts.isna().sum()) - raw_nulls
    rows = [
        ["Earliest (UTC)", ts.min().isoformat() if ts.notna().any() else "—"],
        ["Latest (UTC)", ts.max().isoformat() if ts.notna().any() else "—"],
        ["Null in source", f"{fmt_num(raw_nulls)} ({fmt_pct(raw_nulls, n)})"],
        ["Present but unparseable", fmt_num(unparseable)],
    ]
    offsets = (
        raw.str.extract(r"([+-]\d{2}:?\d{2}|Z)$", expand=False)
        .value_counts(dropna=False)
    )
    offset_rows = [
        ["_(none / null)_" if pd.isna(k) else f"`{k}`", fmt_num(v), fmt_pct(v, n)]
        for k, v in offsets.items()
    ]
    return (
        "## Posting date\n\n" + md_table(["Metric", "Value"], rows, "lr")
        + "\n\n### UTC offsets in source strings\n\n"
        + md_table(["Offset", "Rows", "% of rows"], offset_rows, "lrr")
    )


def section_top_values(df: pd.DataFrame) -> str:
    n = len(df)
    parts = ["## Top values"]
    for col in TOP_N_COLUMNS:
        vc = df[col].value_counts(dropna=False)
        top = vc.head(TOP_N)
        rows = [
            ["_(null)_" if pd.isna(k) else k, fmt_num(v), fmt_pct(v, n)]
            for k, v in top.items()
        ]
        rest = int(vc.iloc[TOP_N:].sum())
        if rest:
            rows.append([f"_(other {len(vc) - TOP_N} values)_", fmt_num(rest), fmt_pct(rest, n)])
        parts.append(f"### `{col}`\n\n" + md_table(["Value", "Rows", "% of rows"], rows, "lrr"))
    return "\n\n".join(parts)


def _count_row(label: str, mask: pd.Series, n: int) -> list[object]:
    c = int(mask.sum())
    return [label, fmt_num(c), fmt_pct(c, n)]


def section_cutoff_candidates(df: pd.DataFrame, posting_year: pd.Series) -> str:
    """Counts at candidate cleaning thresholds, so cutoffs rest on committed evidence."""
    n = len(df)
    price, odo, year = df["price"], df["odometer"], df["year"]
    headers, align = ["Candidate", "Rows", "% of rows"], "lrr"

    price_rows = [
        _count_row("`price` = 0", price == 0, n),
        _count_row("`price` 1–99", price.between(1, 99), n),
        _count_row("`price` 100–499", price.between(100, 499), n),
        _count_row("`price` 500–999", price.between(500, 999), n),
    ] + [
        _count_row(f"`price` > {t:,}", price > t, n)
        for t in (100_000, 200_000, 300_000, 1_000_000)
    ]

    is_new = df["condition"] == "new"  # null condition compares False
    odo_rows = [
        _count_row("`odometer` = 0, `condition` = new", (odo == 0) & is_new, n),
        _count_row("`odometer` = 0, `condition` not new (other or null)", (odo == 0) & ~is_new, n),
    ] + [
        _count_row(f"`odometer` > {t:,}", odo > t, n)
        for t in (300_000, 500_000, 1_000_000)
    ]

    year_rows = [
        _count_row("`year` = 1900", year == 1900, n),
        _count_row("`year` 1901–1919", year.between(1901, 1919), n),
        _count_row("`year` 1920–1949", year.between(1920, 1949), n),
        _count_row("`year` = posting year (local) + 1", year == posting_year + 1, n),
        _count_row("`year` > posting year (local) + 1", year > posting_year + 1, n),
    ]

    raw_type = df["type"].astype("string")
    lowered = raw_type.str.lower()
    type_rows = []
    for key, sub in raw_type.groupby(lowered, dropna=False, sort=False):
        spellings = sorted(sub.dropna().unique())
        type_rows.append(("_(null)_" if pd.isna(key) else key, spellings, len(sub)))
    type_rows.sort(key=lambda r: (-r[2], r[0]))
    merged = sum(1 for _, s, _ in type_rows if len(s) > 1)
    type_summary = (
        f"{fmt_num(int(raw_type.nunique()))} distinct raw values become "
        f"{fmt_num(int(lowered.nunique()))} after lowercasing; "
        f"{merged} lowercased value(s) merge more than one raw spelling."
    )

    return "\n\n".join([
        "## Cutoff candidates",
        "Counts at candidate cleaning thresholds; % is of all parsed rows. "
        "Ranges are inclusive and disjoint; `>` thresholds are cumulative "
        "(each includes the rows of the higher ones).",
        "### `price`\n\n" + md_table(headers, price_rows, align),
        "### `odometer`\n\n" + md_table(headers, odo_rows, align),
        "### `year`\n\n" + md_table(headers, year_rows, align)
        + "\n\nPosting year is the local year from the `posting_date` string. "
        "A model year of posting year + 1 is normal in the car market "
        "(next year's models go on sale the year before), so it is reported "
        "separately from later years. Rows with `year` or `posting_date` "
        "missing are counted in neither of those two rows.",
        "### `type` after lowercasing\n\n" + type_summary + "\n\n"
        + md_table(
            ["Lowercased value", "Raw spellings", "Rows", "% of rows"],
            [[k, ", ".join(f"`{x}`" for x in s) or "—", fmt_num(c), fmt_pct(c, n)]
             for k, s, c in type_rows],
            "llrr",
        ),
    ])


# ---------------------------------------------------------------------- main

def build_report(path: Path) -> tuple[str, dict[str, str]]:
    """Return the deterministic Markdown report and run-specific diagnostics."""
    start = time.perf_counter()
    df, header = load(path)
    load_seconds = time.perf_counter() - start

    raw_dates = df["posting_date"]
    posting_ts = pd.to_datetime(raw_dates, utc=True, format="ISO8601", errors="coerce")
    # Local posting year taken from the string itself, unaffected by UTC conversion.
    posting_year = pd.to_numeric(raw_dates.str.slice(0, 4), errors="coerce")

    header_md = (
        "# Data profile: Craigslist used vehicles\n\n"
        f"Produced with pandas {pd.__version__}, pyarrow {pa.__version__}.  \n"
        "Source: Craigslist used cars dataset (CC BY 4.0).  \n"
        "Aggregates only: this report contains no individual rows and no free text. "
        "`model` is profiled by null rate and distinct count only."
    )
    sections = [
        header_md,
        section_overview(path, header, df),
        section_columns(df, posting_ts),
        section_numeric(df, posting_year),
        section_posting_date(raw_dates, posting_ts),
        section_top_values(df),
        section_cutoff_candidates(df, posting_year),
    ]
    report = "\n\n".join(sections) + "\n"

    diagnostics = {
        "Generated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC"),
        "Load time": f"{load_seconds:.1f} s",
        "Total time": f"{time.perf_counter() - start:.1f} s",
        "In-memory size of loaded frame": fmt_bytes(df.memory_usage(deep=True).sum()),
        "Peak process RSS": fmt_bytes(peak_rss_bytes()),
    }
    return report, diagnostics


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Profile the raw vehicles CSV.")
    parser.add_argument("csv", type=Path, help="Path to vehicles.csv")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help=f"Markdown output path (default: {DEFAULT_OUTPUT})")
    args = parser.parse_args(argv)

    if not args.csv.is_file():
        parser.error(f"file not found: {args.csv}")

    report, diagnostics = build_report(args.csv)
    print(report)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(report, encoding="utf-8")

    for key, value in diagnostics.items():
        print(f"{key}: {value}", file=sys.stderr)
    print(f"Report written to {args.output}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
