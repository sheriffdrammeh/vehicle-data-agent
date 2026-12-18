"""Run the reviewed reference SQL against BigQuery and save the expected results.

Runs as the agent's read-only service account, by impersonation from your own
login, so it cannot change the table. Nothing is written unless every query
succeeds and every check passes. The output holds no run timestamps: running
again on the same table and the same files must give an identical file.

Treats all questions the same way and never reads the split.

Usage:
    gcloud auth application-default login   # without --impersonate-service-account
    uv run python -m vehicle_data_agent.reference \\
        eval/questions.toml eval/reference.toml eval/expected.json
"""

from __future__ import annotations

import argparse
import json
import sys
import tomllib
from datetime import date
from pathlib import Path

import google.auth
from google.auth import impersonated_credentials
from google.cloud import bigquery

from vehicle_data_agent.load import (
    LOCATION,
    PROJECT_ID,
    SCOPES,
    TABLE_ID,
    check_user_credentials,
)
from vehicle_data_agent.split import sha256_hex

AGENT_SERVICE_ACCOUNT = f"data-agent-reader@{PROJECT_ID}.iam.gserviceaccount.com"
MAX_BYTES_BILLED = 100_000_000  # per query

# Top-list queries must return the ranked count under this name.
RANK_COLUMN = "listings"
REQUIRED_KEYS = {"sql", "notes"}
# top_n: length of the top list. ordered: whether the question asks for an order.
# For the eval runner: when ordered is false, compare the agent's answer with the
# expected rows as a set, not as an ordered list.
OPTIONAL_KEYS = {"top_n", "ordered"}


# --------------------------------------------------------- reference file

def entry_problems(entry: dict) -> list[str]:
    """Everything wrong with one reference entry; empty when it is valid."""
    problems = []
    if missing := REQUIRED_KEYS - set(entry):
        problems.append(f"missing {sorted(missing)}")
    if unknown := set(entry) - REQUIRED_KEYS - OPTIONAL_KEYS:
        problems.append(f"unknown {sorted(unknown)}")

    sql = entry.get("sql", "-")
    if not isinstance(sql, str) or not sql.strip():
        problems.append("sql must be non-empty text")
    notes = entry.get("notes", ["-"])
    if not isinstance(notes, list) or not notes or not all(
        isinstance(note, str) and note.strip() for note in notes
    ):
        problems.append("notes must be a non-empty list of non-empty texts")

    top_n = entry.get("top_n")
    if top_n is not None and (type(top_n) is not int or top_n < 1):
        problems.append("top_n must be a positive integer")
    elif top_n is not None and top_n > 1:
        # No default: whether the question asks for an order is a reviewed choice.
        if type(entry.get("ordered")) is not bool:
            problems.append("top_n above 1 needs ordered = true or false")
    elif "ordered" in entry:
        problems.append("ordered only applies when top_n is above 1")
    return problems


def check_reference(questions: dict, reference: dict) -> None:
    """Fail unless there is one valid entry per answerable question, in the same order."""
    expected = [q["id"] for q in questions["answerable"]]
    if list(reference) != expected:
        raise SystemExit(
            "reference.toml must have one entry per answerable question, in the same order.\n"
            f"  missing: {sorted(set(expected) - set(reference))}\n"
            f"  unknown: {sorted(set(reference) - set(expected))}"
        )
    problems = [
        f"  {qid}: {problem}" for qid, entry in reference.items() for problem in entry_problems(entry)
    ]
    if problems:
        raise SystemExit("Invalid entries in reference.toml:\n" + "\n".join(problems))


# ---------------------------------------------------------------- results

def result_problems(rows: list[dict]) -> list[str]:
    """An answer is at least one row without NULLs; anything else means wrong SQL."""
    if not rows:
        return ["the query returned no rows"]
    nulls = sorted({column for row in rows for column, value in row.items() if value is None})
    return [f"NULL in {nulls}"] if nulls else []


def ranking_problems(rows: list[dict], top_n: int, ordered: bool) -> list[str]:
    """Why these top_n + 1 rows do not give one unambiguous top list; empty when they do.

    A tie at the cutoff (ranks N and N+1) is always a problem. Ties between
    ranks inside the list only matter when the question asks for an order.
    """
    if len(rows) != top_n + 1:
        return [
            f"expected {top_n + 1} rows (top_n + 1, to check for a tie at the cutoff), "
            f"got {len(rows)}"
        ]
    if any(type(row.get(RANK_COLUMN)) is not int for row in rows):
        return [f"every row needs an integer {RANK_COLUMN!r} column"]
    counts = [row[RANK_COLUMN] for row in rows]
    if counts != sorted(counts, reverse=True):
        return [f"rows are not sorted by {RANK_COLUMN} from high to low"]

    first_boundary = 1 if ordered else top_n
    return [
        f"tie between rank {rank} and {rank + 1}: {rows[rank - 1]} and {rows[rank]}"
        for rank in range(first_boundary, top_n + 1)
        if counts[rank - 1] == counts[rank]
    ]


def check_result(entry: dict, rows: list[dict]) -> list[str]:
    """All problems with one query's rows."""
    problems = result_problems(rows)
    if not problems and "top_n" in entry:
        problems = ranking_problems(rows, entry["top_n"], entry.get("ordered", False))
    return problems


def answer_rows(entry: dict, rows: list[dict]) -> list[dict]:
    """The rows that answer the question, without the extra row of the tie check."""
    return rows[: entry["top_n"]] if "top_n" in entry else rows


def _json_value(value: object) -> str:
    """Dates as ISO text. Any other type json cannot write is an error."""
    if type(value) is date:
        return value.isoformat()
    raise TypeError(f"no JSON form decided for {type(value).__name__}")


def render_expected(
    reference_sha256: str, questions_sha256: str, table: dict, results: dict
) -> str:
    """The exact contents of expected.json."""
    document = {
        "generated_by": "vehicle_data_agent.reference. Do not edit.",
        "reference_sha256": reference_sha256,
        "questions_sha256": questions_sha256,
        "table": table,
        "results": results,
    }
    return json.dumps(
        document, indent=2, ensure_ascii=False, allow_nan=False, default=_json_value
    ) + "\n"


# --------------------------------------------------------------- BigQuery

def build_job_config() -> bigquery.QueryJobConfig:
    """Capped cost, and no cache: a cache hit would report 0 bytes processed."""
    return bigquery.QueryJobConfig(
        maximum_bytes_billed=MAX_BYTES_BILLED,
        use_query_cache=False,
        use_legacy_sql=False,
    )


def make_client() -> bigquery.Client:
    """A client that acts as the agent's service account, from your own login."""
    source, _ = google.auth.default(scopes=SCOPES)
    check_user_credentials(source)
    credentials = impersonated_credentials.Credentials(
        source_credentials=source,
        target_principal=AGENT_SERVICE_ACCOUNT,
        target_scopes=list(SCOPES),
    )
    return bigquery.Client(project=PROJECT_ID, credentials=credentials, location=LOCATION)


def run_reference(client: bigquery.Client, reference: dict) -> dict:
    """Run every query; return results by id, or fail listing every problem found."""
    results, problems = {}, []
    for qid, entry in reference.items():
        print(f"{qid}: running", file=sys.stderr)
        job = client.query(entry["sql"], job_config=build_job_config())
        rows = [dict(row.items()) for row in job.result()]  # waits; raises if the job failed
        problems += [f"  {qid}: {problem}" for problem in check_result(entry, rows)]
        results[qid] = {
            "bytes_processed": job.total_bytes_processed,
            "rows": answer_rows(entry, rows),
        }
    if problems:
        raise SystemExit("Nothing written. Resolve these first:\n" + "\n".join(problems))
    return results


# ------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run the reference SQL and save the results.")
    parser.add_argument("questions", type=Path, help="Path to questions.toml")
    parser.add_argument("reference", type=Path, help="Path to reference.toml")
    parser.add_argument("expected", type=Path, help="Output path; replaced if it exists")
    args = parser.parse_args(argv)

    for path in (args.questions, args.reference):
        if not path.is_file():
            parser.error(f"file not found: {path}")

    # Hash and parse the same bytes.
    questions_bytes = args.questions.read_bytes()
    reference_bytes = args.reference.read_bytes()
    reference = tomllib.loads(reference_bytes.decode("utf-8"))
    check_reference(tomllib.loads(questions_bytes.decode("utf-8")), reference)

    client = make_client()
    table = client.get_table(TABLE_ID)
    results = run_reference(client, reference)

    text = render_expected(
        reference_sha256=sha256_hex(reference_bytes),
        questions_sha256=sha256_hex(questions_bytes),
        table={
            "id": TABLE_ID,
            "num_rows": table.num_rows,
            "modified": table.modified.isoformat(),
        },
        results=results,
    )
    args.expected.write_text(text, encoding="utf-8", newline="\n")

    total = sum(result["bytes_processed"] for result in results.values())
    print(f"Queries run: {len(results)}", file=sys.stderr)
    print(f"Bytes processed: {total:,}", file=sys.stderr)
    print(f"Expected results written to {args.expected}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
