"""Checks of the committed eval/expected.json: what it was made from, and that it agrees
with docs/data-profile.md.

The profile was computed with pandas from the raw CSV, the expected results with SQL in
BigQuery from the cleaned table, so agreement is an independent check. No BigQuery calls.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from vehicle_data_agent.split import sha256_hex

ROOT = Path(__file__).resolve().parents[1]
QUESTIONS_PATH = ROOT / "eval" / "questions.toml"
REFERENCE_PATH = ROOT / "eval" / "reference.toml"
EXPECTED_PATH = ROOT / "eval" / "expected.json"
PROFILE_PATH = ROOT / "docs" / "data-profile.md"


# ---------------------------------------------------------------- profile

def profile_table(heading: str) -> list[dict[str, str]]:
    """The first table under an exact heading line, one dict per row, keyed by column header."""
    lines = PROFILE_PATH.read_text(encoding="utf-8").splitlines()
    table = []
    for line in lines[lines.index(heading) + 1:]:
        if line.startswith("|"):
            table.append([cell.strip() for cell in line.strip("|").split("|")])
        elif table or line.startswith("#"):
            break
    header, _, *rows = table  # _ is the alignment row
    return [dict(zip(header, row, strict=True)) for row in rows]


def number(text: str) -> int:
    return int(text.replace(",", ""))


def profile_counts(heading: str, key: str = "Value") -> dict[str, int]:
    """Rows per value, in the profile's order, without the null and 'other values' rows."""
    return {
        row[key]: number(row["Rows"])
        for row in profile_table(heading)
        if not row[key].startswith("_(")
    }


def parsed_rows() -> int:
    overview = {row["Metric"]: row["Value"] for row in profile_table("## Overview")}
    return number(overview["Parsed rows"])


# -------------------------------------------------------------- provenance

@pytest.fixture(scope="module")
def expected() -> dict:
    return json.loads(EXPECTED_PATH.read_text(encoding="utf-8"))


@pytest.mark.parametrize(("key", "path"), [
    ("reference_sha256", REFERENCE_PATH),
    ("questions_sha256", QUESTIONS_PATH),
])
def test_expected_was_made_from_the_current_files(expected, key, path):
    assert expected[key] == sha256_hex(path.read_bytes()), (
        f"{path.name} changed after expected.json was made; run vehicle_data_agent.reference again"
    )


def test_expected_has_one_result_per_answerable_question(expected):
    questions = tomllib.loads(QUESTIONS_PATH.read_text(encoding="utf-8"))
    assert list(expected["results"]) == [q["id"] for q in questions["answerable"]]


def test_table_had_every_row_of_the_profiled_csv(expected):
    assert expected["table"]["num_rows"] == parsed_rows()


# ------------------------------------------------------------- cross-check

def test_counts_agree_with_the_profile(expected):
    condition = profile_counts("### `condition`")
    fuel = profile_counts("### `fuel`")
    transmission = profile_counts("### `transmission`")
    title_status = profile_counts("### `title_status`")
    # BigQuery stores type lowercased, so compare with the table after lowercasing.
    body_type = profile_counts("### `type` after lowercasing", key="Lowercased value")

    from_profile = {
        "q02": fuel["electric"],
        "q03": parsed_rows() - condition["new"],  # includes listings without a condition
        "q04": condition["like new"],
        "q05": transmission["automatic"],
        "q06": transmission["manual"],
        "q07": fuel["hybrid"],
        "q20": title_status["salvage"],
        "q25": body_type["truck"] + body_type["pickup"],
    }
    from_bigquery = {qid: expected["results"][qid]["rows"] for qid in from_profile}
    assert from_bigquery == {qid: [{"listings": n}] for qid, n in from_profile.items()}


def test_top_manufacturers_agree_with_the_profile(expected):
    top_five = list(profile_counts("### `manufacturer`").items())[:5]
    assert expected["results"]["q19"]["rows"] == [
        {"manufacturer": name, "listings": n} for name, n in top_five
    ]
