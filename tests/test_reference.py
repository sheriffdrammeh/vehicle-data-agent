"""Tests for the pure parts of reference. No BigQuery calls, no network, synthetic data only."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from types import SimpleNamespace

import pytest

from vehicle_data_agent import reference as module
from vehicle_data_agent.bq import MAX_BYTES_BILLED, build_job_config
from vehicle_data_agent.load import TABLE_ID
from vehicle_data_agent.reference import (
    answer_rows,
    check_reference,
    check_result,
    entry_problems,
    main,
    ranking_problems,
    render_expected,
    run_reference,
)
from vehicle_data_agent.split import sha256_hex

ENTRY = {"sql": "SELECT 1 AS n", "notes": ["A note."]}
QUESTIONS = {"answerable": [{"id": "a"}, {"id": "b"}], "refusal": [{"id": "r"}]}


def ranked(*counts: int) -> list[dict]:
    """Rows as a top-list query returns them."""
    return [{"name": f"name-{i}", "listings": n} for i, n in enumerate(counts, start=1)]


class FakeClient:
    """Stands in for bigquery.Client: canned rows per SQL text, and a log of the calls."""

    def __init__(self, rows_by_sql: dict[str, list[dict]]):
        self.rows_by_sql = rows_by_sql
        self.calls = []

    def query(self, sql, job_config):
        self.calls.append((sql, job_config))
        return SimpleNamespace(result=lambda: self.rows_by_sql[sql], total_bytes_processed=1_000)

    def get_table(self, table_id):
        assert table_id == TABLE_ID
        return SimpleNamespace(num_rows=3, modified=datetime(2021, 6, 1, tzinfo=UTC))


# --------------------------------------------------------- reference file

@pytest.mark.parametrize("extra", [
    {}, {"top_n": 1}, {"top_n": 3, "ordered": False}, {"top_n": 3, "ordered": True},
], ids=["plain", "top_1", "unordered", "ordered"])
def test_valid_entries_have_no_problems(extra):
    assert entry_problems(ENTRY | extra) == []


@pytest.mark.parametrize(("entry", "problem"), [
    ({"notes": ["A note."]}, "missing ['sql']"),
    ({"sql": "SELECT 1"}, "missing ['notes']"),
    (ENTRY | {"topn": 3}, "unknown ['topn']"),
    (ENTRY | {"sql": "  \n"}, "sql must be non-empty text"),
    (ENTRY | {"notes": []}, "notes must be a non-empty list of non-empty texts"),
    (ENTRY | {"notes": [" "]}, "notes must be a non-empty list of non-empty texts"),
    (ENTRY | {"notes": "A note."}, "notes must be a non-empty list of non-empty texts"),
    (ENTRY | {"top_n": 0}, "top_n must be a positive integer"),
    (ENTRY | {"top_n": True}, "top_n must be a positive integer"),
    (ENTRY | {"top_n": 3}, "top_n above 1 needs ordered = true or false"),
    (ENTRY | {"top_n": 1, "ordered": True}, "ordered only applies when top_n is above 1"),
    (ENTRY | {"ordered": False}, "ordered only applies when top_n is above 1"),
])
def test_invalid_entries_name_their_problem(entry, problem):
    assert entry_problems(entry) == [problem]


def test_reference_with_one_entry_per_answerable_question_passes():
    check_reference(QUESTIONS, {"a": ENTRY, "b": ENTRY})


@pytest.mark.parametrize(("ids", "message"), [
    (["a"], r"missing: \['b'\]"),
    (["a", "b", "r"], r"unknown: \['r'\]"),
    (["b", "a"], "in the same order"),
], ids=["missing", "refusal_question", "reordered"])
def test_reference_ids_must_match_the_answerable_questions(ids, message):
    with pytest.raises(SystemExit, match=message):
        check_reference(QUESTIONS, dict.fromkeys(ids, ENTRY))


def test_every_invalid_entry_is_reported_with_its_id():
    with pytest.raises(SystemExit) as excinfo:
        check_reference(QUESTIONS, {"a": {"sql": "SELECT 1"}, "b": ENTRY | {"top_n": 0}})
    assert "a: missing ['notes']" in str(excinfo.value)
    assert "b: top_n must be a positive integer" in str(excinfo.value)


# ------------------------------------------------------------------- ties

@pytest.mark.parametrize("ordered", [False, True])
@pytest.mark.parametrize(("counts", "top_n"), [((9, 7, 5, 3), 3), ((9, 7), 1)])
def test_distinct_counts_are_not_a_tie(counts, top_n, ordered):
    assert ranking_problems(ranked(*counts), top_n, ordered) == []


@pytest.mark.parametrize("ordered", [False, True])
@pytest.mark.parametrize(("counts", "top_n"), [((9, 7, 5, 5), 3), ((9, 9), 1)])
def test_tie_at_the_cutoff_is_always_found(counts, top_n, ordered):
    (problem,) = ranking_problems(ranked(*counts), top_n, ordered)
    assert problem.startswith(f"tie between rank {top_n} and {top_n + 1}: ")
    assert f"name-{top_n}'" in problem and f"name-{top_n + 1}'" in problem


@pytest.mark.parametrize(("counts", "rank"), [((9, 9, 5, 3), 1), ((9, 7, 7, 3), 2)])
def test_tie_inside_the_list_matters_only_when_ordered(counts, rank):
    assert ranking_problems(ranked(*counts), 3, ordered=False) == []
    (problem,) = ranking_problems(ranked(*counts), 3, ordered=True)
    assert problem.startswith(f"tie between rank {rank} and {rank + 1}: ")


def test_every_tied_boundary_of_an_ordered_list_is_reported():
    assert len(ranking_problems(ranked(5, 5, 5, 5), 3, ordered=True)) == 3


@pytest.mark.parametrize("counts", [(9, 7, 5), (9, 7, 5, 3, 1)], ids=["too_few", "too_many"])
def test_a_top_list_needs_exactly_one_row_after_the_cutoff(counts):
    (problem,) = ranking_problems(ranked(*counts), 3, ordered=False)
    assert problem.startswith("expected 4 rows")


def test_unsorted_rows_are_refused():
    (problem,) = ranking_problems(ranked(5, 9, 7, 3), 3, ordered=False)
    assert "not sorted" in problem


@pytest.mark.parametrize("row", [{"name": "x"}, {"name": "x", "listings": 5.0}])
def test_rank_column_must_be_an_integer_count(row):
    (problem,) = ranking_problems([row, row], 1, ordered=False)
    assert "integer 'listings' column" in problem


# ---------------------------------------------------------------- results

def test_result_without_rows_or_with_null_is_a_problem():
    assert check_result(ENTRY, []) == ["the query returned no rows"]
    assert check_result(ENTRY, [{"median": None, "n": 0}]) == ["NULL in ['median']"]
    assert check_result(ENTRY, [{"n": 0}]) == []  # zero is an answer


def test_check_result_applies_the_tie_rules_of_the_entry():
    rows = ranked(9, 9, 5, 3)
    assert check_result(ENTRY | {"top_n": 3, "ordered": False}, rows) == []
    assert len(check_result(ENTRY | {"top_n": 3, "ordered": True}, rows)) == 1
    assert len(check_result(ENTRY | {"top_n": 1}, rows[:2])) == 1


def test_only_the_tie_check_row_is_left_out_of_the_answer():
    rows = ranked(9, 7, 5, 3)
    assert answer_rows(ENTRY | {"top_n": 3, "ordered": False}, rows) == rows[:3]
    assert answer_rows(ENTRY, rows) == rows


def test_rendering_writes_dates_as_iso_and_keeps_numbers():
    rows = [{"day": date(2021, 4, 5), "listings": 7, "mean": 12.35, "name": "é"}]
    text = render_expected("ref", "que", {}, {"a": {"rows": rows}})
    assert json.loads(text)["results"]["a"]["rows"] == [
        {"day": "2021-04-05", "listings": 7, "mean": 12.35, "name": "é"}
    ]


@pytest.mark.parametrize(("value", "error"), [
    (datetime(2021, 4, 5, tzinfo=UTC), TypeError),
    (float("nan"), ValueError),
], ids=["timestamp", "nan"])
def test_rendering_refuses_values_without_a_decided_form(value, error):
    with pytest.raises(error):
        render_expected("ref", "que", {}, {"a": {"rows": [{"x": value}]}})


# ---------------------------------------------------------------- running

def test_job_config_caps_the_cost_and_skips_the_cache():
    config = build_job_config()
    assert config.maximum_bytes_billed == MAX_BYTES_BILLED == 100_000_000
    assert config.use_query_cache is False
    assert config.use_legacy_sql is False


def test_run_returns_answer_and_bytes_and_caps_every_query():
    client = FakeClient({"one": [{"n": 1}], "top": ranked(9, 7)})
    reference = {"a": ENTRY | {"sql": "one"}, "b": ENTRY | {"sql": "top", "top_n": 1}}
    assert run_reference(client, reference) == {
        "a": {"bytes_processed": 1_000, "rows": [{"n": 1}]},
        "b": {"bytes_processed": 1_000, "rows": ranked(9)},
    }
    assert [sql for sql, _ in client.calls] == ["one", "top"]
    assert all(c.maximum_bytes_billed == MAX_BYTES_BILLED for _, c in client.calls)


def test_run_reports_the_problems_of_every_query():
    client = FakeClient({"empty": [], "tie": ranked(9, 9)})
    reference = {"a": ENTRY | {"sql": "empty"}, "b": ENTRY | {"sql": "tie", "top_n": 1}}
    with pytest.raises(SystemExit) as excinfo:
        run_reference(client, reference)
    assert "a: the query returned no rows" in str(excinfo.value)
    assert "b: tie between rank 1 and 2" in str(excinfo.value)


# -------------------------------------------------------------------- CLI

QUESTIONS_TOML = '[[answerable]]\nid = "a"\n'
REFERENCE_TOML = '[a]\nsql = "top"\ntop_n = 1\nnotes = ["A note."]\n'


@pytest.fixture
def run_main(tmp_path, monkeypatch):
    """Run main on small files with a fake client; returns the output path."""
    questions, reference = tmp_path / "questions.toml", tmp_path / "reference.toml"
    expected = tmp_path / "expected.json"
    questions.write_bytes(QUESTIONS_TOML.encode())
    reference.write_bytes(REFERENCE_TOML.encode())

    def _run(rows: list[dict]):
        monkeypatch.setattr(module, "make_client", lambda: FakeClient({"top": rows}))
        main([str(questions), str(reference), str(expected)])
        return expected

    _run.expected = expected
    return _run


def test_cli_writes_hashes_table_and_results(run_main):
    assert json.loads(run_main(ranked(9, 7)).read_text(encoding="utf-8")) == {
        "generated_by": "vehicle_data_agent.reference. Do not edit.",
        "reference_sha256": sha256_hex(REFERENCE_TOML.encode()),
        "questions_sha256": sha256_hex(QUESTIONS_TOML.encode()),
        "table": {"id": TABLE_ID, "num_rows": 3, "modified": "2021-06-01T00:00:00+00:00"},
        "results": {"a": {"bytes_processed": 1_000, "rows": ranked(9)}},
    }


def test_cli_run_twice_gives_an_identical_file(run_main):
    first = run_main(ranked(9, 7)).read_bytes()
    assert run_main(ranked(9, 7)).read_bytes() == first


def test_cli_leaves_the_existing_file_untouched_on_a_tie(run_main):
    run_main.expected.write_text("previous")
    with pytest.raises(SystemExit, match="Nothing written"):
        run_main(ranked(9, 9))
    assert run_main.expected.read_text() == "previous"
