"""One-off, local measurement to choose the lower price cutoff.

For listings priced below 15,000, count how many descriptions mention down
payment / financing terms, per price band, against a 5,000–14,999 baseline. Reads only id, price and
description; prints counts and percentages only, never any text; writes
nothing to disk. Not part of the package.

Usage:
    uv run python scripts/measure_price_text.py data/raw/vehicles.csv
"""

from __future__ import annotations

import sys

import pandas as pd

# 5,000–14,999 is a baseline: dealers mention financing regardless of price.
BANDS = ((0, 0), (1, 99), (100, 499), (500, 999), (1_000, 1_999), (5_000, 14_999))
TERMS = (r"\bdown\b", r"per month", r"/mo\b", r"\bmonthly\b", r"financ", r"payments?")
PRICE_LIMIT = 15_000


def load(path: str) -> pd.DataFrame:
    chunks = pd.read_csv(
        path,
        usecols=["id", "price", "description"],
        dtype={"id": "Int64", "price": "float64", "description": "string"},
        chunksize=100_000,
    )
    return pd.concat(c[c["price"] < PRICE_LIMIT] for c in chunks)


def main(path: str) -> None:
    df = load(path)
    text = df["description"]
    hits = pd.DataFrame(
        {t: text.str.contains(t, case=False, regex=True, na=False) for t in TERMS}
    )
    hits["any term"] = hits.any(axis=1)

    labels = [f"{lo:,}" if lo == hi else f"{lo:,}–{hi:,}" for lo, hi in BANDS]
    masks = [df["price"].between(lo, hi) for lo, hi in BANDS]

    def row(name: str, counts: list[int], totals: list[int]) -> str:
        cells = [f"{c:,} ({100 * c / t if t else 0:.1f} %)" for c, t in zip(counts, totals)]
        return f"| {name} | " + " | ".join(cells) + " |"

    totals = [int(m.sum()) for m in masks]
    print("| Price band | " + " | ".join(labels) + " |")
    print("| :--- |" + " ---: |" * len(labels))
    print("| Rows | " + " | ".join(f"{t:,}" for t in totals) + " |")
    print(row("Null description", [int((m & text.isna()).sum()) for m in masks], totals))
    for col in hits.columns:
        name = "**any term**" if col == "any term" else f"`{col}`"
        print(row(name, [int((m & hits[col]).sum()) for m in masks], totals))
    print("\n% is of rows in the band; ids are unique, so rows = listings.")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/raw/vehicles.csv")
