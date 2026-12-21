"""Tests for the eval report. Pure, with made-up questions."""

from __future__ import annotations

import re
from dataclasses import replace

import pytest

from vehicle_data_agent.agent import AgentResult, Decline, ModelCall
from vehicle_data_agent.grading import AnswerGrade, RefusalGrade
from vehicle_data_agent.report import MAX_ROWS_SHOWN, Evaluation, Outcome, Stop, render_report

CALL = ModelCall(1_000, 100, 20, 30, latency_seconds=1.0, cost_usd=0.25)
RESULT = AgentResult(
    question="", model="m", attempts=(), sql="SELECT secret_sql", rows=[{"secret_column": 7}],
    bytes_processed=1_000, declined=None, answer="secret answer", numbers=(),
    untraceable_numbers=(), description_only_numbers=(), hedges=(), calls=(CALL,),
    latency_seconds=2.0, cost_usd=0.25,
)
DECLINED = replace(
    RESULT, sql=None, rows=[], bytes_processed=None, latency_seconds=4.0,
    declined=Decline("other_data", "secret reason"), answer="secret reason",
)
WARNED = replace(
    RESULT, untraceable_numbers=("98", "99"), description_only_numbers=("8",), hedges=("cirka",)
)
STOP = Stop("RateLimitError", "secret message")


def answerable(qid, rows=True, text=True, result=RESULT, **more):
    grade = AnswerGrade(rows, text, "secret expected", "secret found")
    return Outcome(qid, "secret question", False, grade, result, **more)


def refusal(qid, correct=True, category=True, result=DECLINED, **more):
    grade = RefusalGrade(correct, category)
    return Outcome(qid, "secret question", True, grade, result, **more)


OUTCOMES = (
    answerable("id-right"),
    answerable("id-text-wrong", text=False),
    answerable("id-both-wrong", rows=False, text=False),
    answerable("id-declined", rows=False, text=False, result=DECLINED),
    answerable("id-warned", result=WARNED),
    answerable("id-failed", rows=False, text=False, result=None, agent_error="secret failure"),
    answerable("id-rerun", stops=(STOP,), rerun=True),
    Outcome("id-stopped", "secret question", False, None, None, None, (STOP, STOP), True),
    refusal("id-refused"),
    refusal("id-category-wrong", category=False),
    refusal("id-refusal-wrong", correct=False, category=None, result=RESULT),
)


def evaluation(outcomes=OUTCOMES, *, held_out=False, planned=None, stopped_by=None):
    planned = len(outcomes) if planned is None else planned
    return Evaluation("m", held_out, planned, tuple(outcomes), (CALL,) * 4, stopped_by)


def value(report: str, label: str, section: str = "") -> str:
    """The value on the first line with this label, after the section's heading."""
    return re.search(rf"^ +{re.escape(label)} {{2,}}(.+)$", report[report.index(section):], re.M)[1]


# ----------------------------------------------------------------- totals

@pytest.mark.parametrize("held_out", [False, True])
def test_totals(held_out):
    report = render_report(evaluation(held_out=held_out))
    assert "Questions that ran: 11 of 11" in report
    assert "INCOMPLETE" not in report
    first, second = "Answerable questions", "Refusal questions"
    assert value(report, "Correct (rows and text)", first) == "3 of 8 (38 %)"
    assert value(report, "Rows correct", first) == "4 of 8 (50 %)"
    assert value(report, "Text correct", first) == "3 of 8 (38 %)"
    assert value(report, "Declined, counted as wrong", first) == "1"
    assert value(report, "Not answered", first) == "1"
    assert value(report, "Correct (main score)", second) == "2 of 3 (67 %)"
    assert value(report, "Right category, of those declined", second) == "1 of 2 (50 %)"
    assert value(report, "Not answered", second) == "0"


def test_stopped_runs_are_reported_separately():
    report = render_report(evaluation())
    assert value(report, "Stopped runs") == "3"
    assert value(report, "RateLimitError") == "3"
    assert value(report, "Questions rerun") == "2"


def test_checks_on_the_answers_are_counted():
    report = render_report(evaluation())
    assert value(report, "Numbers without a known source") == "2 in 1 of 9 answers"
    assert value(report, "Numbers only in the description") == "1 in 1 of 9 answers"
    assert value(report, "Hedge words") == "1 in 1 of 9 answers"
    assert value(report, "Failures by the agent itself") == "1"


def test_cost_counts_every_call_also_from_stopped_runs():
    report = render_report(evaluation())
    assert value(report, "Model calls") == "4"
    assert value(report, "Input tokens, not cached") == "4,000"
    assert value(report, "Cache write tokens") == "80"
    assert value(report, "Cache read tokens") == "120"
    assert value(report, "Output tokens") == "400"
    assert value(report, "Estimated cost") == "$1.0000"
    assert value(report, "BigQuery bytes, successful queries") == "6,000"
    assert value(report, "Median time per question") == "2.0 s"


def test_a_run_without_results_can_be_reported():
    report = render_report(evaluation((), planned=5, stopped_by="AuthenticationError"))
    assert "Questions that ran: 0 of 5" in report
    assert "Median" not in report


# ----------------------------------------------------------- dev details

def shown_ids(report: str) -> list[str]:
    return re.findall(r"^(id-[\w-]+):", report, re.M)


def test_only_the_dev_questions_allowed_by_the_rules_are_shown():
    report = render_report(evaluation())
    assert shown_ids(report) == [
        "id-text-wrong", "id-both-wrong", "id-declined", "id-warned", "id-failed", "id-rerun",
        "id-stopped", "id-category-wrong", "id-refusal-wrong",
    ]
    for hidden in ("id-right", "id-refused"):
        assert hidden not in report


def details(outcome: Outcome) -> str:
    return render_report(evaluation([outcome])).partition("wrong category: 1\n\n")[2]


def test_details_of_a_wrong_answer():
    assert details(answerable("id-1", text=False)) == (
        "id-1: rows correct, text wrong\n"
        "  Question: secret question\n"
        "  Expected: secret expected\n"
        "  Graded on: secret found\n"
        "  Answer: secret answer\n"
        "  SQL: SELECT secret_sql\n"
        "  Rows (1):\n"
        '  {"secret_column": 7}'
    )


def test_details_show_warnings_declines_failures_and_stops():
    assert "WARNING: Numbers without a known source: 98; 99" in details(OUTCOMES[4])
    assert "Declined: other_data" in details(OUTCOMES[3])
    assert "The agent failed: secret failure" in details(OUTCOMES[5])
    assert details(OUTCOMES[9]).startswith("id-category-wrong: declined, wrong category\n")
    stopped = details(OUTCOMES[7])
    assert stopped.startswith("id-stopped: not answered\n")
    assert stopped.count("Stopped by RateLimitError: secret message") == 2


def test_details_show_only_the_first_rows():
    many = replace(RESULT, rows=[{"n": n} for n in range(MAX_ROWS_SHOWN + 5)])
    text = details(answerable("id-1", rows=False, result=many))
    assert "Rows (10):" in text
    assert text.count('{"n":') == MAX_ROWS_SHOWN


# --------------------------------------------------------------- held-out

@pytest.mark.parametrize("stopped_by", [None, "the cost limit was reached"])
def test_a_held_out_report_says_nothing_about_a_single_question(stopped_by):
    report = render_report(evaluation(held_out=True, stopped_by=stopped_by))
    for text in ("id-", "secret", "other_data", "98", "cirka", "WARNING"):
        assert text not in report
    assert "RateLimitError" in report


def test_details_do_not_change_a_held_out_report():
    """Whatever the questions, answers and ids are, the same counts give the same report."""
    others = [
        replace(o, qid=f"other-{n}", question="another question") for n, o in enumerate(OUTCOMES)
    ]
    assert render_report(evaluation(others[::-1], held_out=True)) == render_report(
        evaluation(held_out=True)
    )


# ------------------------------------------------------------- incomplete

@pytest.mark.parametrize(("planned", "stopped_by", "reason"), [
    (20, "the cost limit was reached", "the cost limit was reached"),
    (11, "the cost limit was reached", "the cost limit was reached"),  # reruns were left
    (20, None, "not every question ran"),
])
def test_an_incomplete_run_is_marked(planned, stopped_by, reason):
    report = render_report(evaluation(planned=planned, stopped_by=stopped_by))
    assert f"Questions that ran: 11 of {planned}" in report
    assert f"INCOMPLETE: {reason}." in report
    assert "Correct (rows and text)" in report  # dev still shows its scores


def test_an_incomplete_held_out_run_shows_no_scores():
    report = render_report(evaluation(held_out=True, planned=20))
    assert "Questions that ran: 11 of 20" in report
    assert value(report, "Estimated cost") == "$1.0000"
    for text in ("orrect", "Declined", "Not answered", "Checks"):
        assert text not in report
