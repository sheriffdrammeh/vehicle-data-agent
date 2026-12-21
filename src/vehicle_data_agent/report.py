"""Turn the outcomes of an eval run into the report, as eval/RULES.md says.

Pure: no network and no files. A held-out report is built only from counts, so
that nothing about a single question can end up in it.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import median
from textwrap import indent

from vehicle_data_agent.agent import (
    AgentResult,
    ModelCall,
    render_warnings,
    rows_as_json,
    total_cost,
)
from vehicle_data_agent.grading import AnswerGrade, RefusalGrade

MAX_ROWS_SHOWN = 5  # per question, in the dev details


@dataclass(frozen=True)
class Stop:
    """A run stopped by an infrastructure error."""

    error: str  # the type, the only part a held-out report may show
    message: str


@dataclass(frozen=True)
class Outcome:
    """What came of one question, after any rerun."""

    qid: str
    question: str
    is_refusal: bool
    grade: AnswerGrade | RefusalGrade | None  # None when the question was not answered
    result: AgentResult | None  # None when stopped, or when the agent itself failed
    agent_error: str | None = None
    stops: tuple[Stop, ...] = ()
    rerun: bool = False

    @property
    def correct(self) -> bool:
        return self.grade is not None and self.grade.correct

    @property
    def needs_details(self) -> bool:
        """Whether RULES.md lets the question be shown, which is only ever done for dev."""
        warned = self.result is not None and bool(render_warnings(self.result))
        return not self.correct or bool(self.stops) or warned or self.wrong_category

    @property
    def wrong_category(self) -> bool:
        """Declined, which is correct, but with the wrong category."""
        return isinstance(self.grade, RefusalGrade) and self.grade.category_correct is False


@dataclass(frozen=True)
class Evaluation:
    """One run of the eval."""

    model: str
    held_out: bool
    planned: int  # questions that should run
    outcomes: tuple[Outcome, ...]  # one per question that ran
    calls: tuple[ModelCall, ...]  # every model call, also from stopped runs
    stopped_by: str | None = None  # why the eval ended early

    @property
    def incomplete(self) -> bool:
        return self.stopped_by is not None or len(self.outcomes) < self.planned


# ----------------------------------------------------------------- totals

def _line(label: str, value: object) -> str:
    return f"  {label:<36}{value}"


def _share(part: int, whole: int) -> str:
    return f"{part} of {whole}" + (f" ({100 * part / whole:.0f} %)" if whole else "")


def _count(items: Iterable) -> int:
    return sum(map(bool, items))


def _score_lines(outcomes: tuple[Outcome, ...]) -> list[str]:
    answerable = [o for o in outcomes if not o.is_refusal]
    refusals = [o for o in outcomes if o.is_refusal]
    answers = [o.grade for o in answerable if o.grade is not None]
    declined = [
        o.grade for o in refusals if o.grade is not None and o.grade.category_correct is not None
    ]

    def share_of_answerable(score: str) -> str:
        return _share(_count(getattr(grade, score) for grade in answers), len(answerable))

    return [
        "Answerable questions",
        _line("Correct (rows and text)", share_of_answerable("correct")),
        _line("Rows correct", share_of_answerable("rows_correct")),
        _line("Text correct", share_of_answerable("text_correct")),
        _line(
            "Declined, counted as wrong",
            _count(o.result and o.result.declined for o in answerable),
        ),
        _line("Not answered", _count(o.grade is None for o in answerable)),
        "",
        "Refusal questions",
        _line("Correct (main score)", _share(_count(o.correct for o in refusals), len(refusals))),
        _line(
            "Right category, of those declined",
            _share(_count(g.category_correct for g in declined), len(declined)),
        ),
        _line("Not answered", _count(o.grade is None for o in refusals)),
    ]


def _stop_lines(outcomes: tuple[Outcome, ...]) -> list[str]:
    types = Counter(stop.error for o in outcomes for stop in o.stops)
    return [
        "Runs stopped by infrastructure errors",
        _line("Stopped runs", sum(types.values())),
        *(_line(f"  {error}", number) for error, number in sorted(types.items())),
        _line("Questions rerun", _count(o.rerun for o in outcomes)),
    ]


def _check_lines(outcomes: tuple[Outcome, ...]) -> list[str]:
    results = [o.result for o in outcomes if o.result is not None]

    def found(field: str) -> str:
        per_answer = [len(getattr(result, field)) for result in results]
        return f"{sum(per_answer)} in {_count(per_answer)} of {len(results)} answers"

    return [
        "Checks on the answers",
        _line("Numbers without a known source", found("untraceable_numbers")),
        _line("Numbers only in the description", found("description_only_numbers")),
        _line("Hedge words", found("hedges")),
        _line("Failures by the agent itself", _count(o.agent_error for o in outcomes)),
    ]


def _usage_lines(evaluation: Evaluation) -> list[str]:
    calls = evaluation.calls
    results = [o.result for o in evaluation.outcomes if o.result is not None]
    bytes_processed = sum(result.bytes_processed or 0 for result in results)
    cost = total_cost(calls)
    lines = [
        "Cost and time",
        _line("Model calls", len(calls)),
        _line("Input tokens, not cached", f"{sum(c.input_tokens for c in calls):,}"),
        _line("Cache write tokens", f"{sum(c.cache_write_tokens for c in calls):,}"),
        _line("Cache read tokens", f"{sum(c.cache_read_tokens for c in calls):,}"),
        _line("Output tokens", f"{sum(c.output_tokens for c in calls):,}"),
        _line("Estimated cost", "unknown" if cost is None else f"${cost:.4f}"),
        _line("BigQuery bytes, successful queries", f"{bytes_processed:,}"),
    ]
    if results:
        seconds = median(result.latency_seconds for result in results)
        lines.append(_line("Median time per question", f"{seconds:.1f} s"))
    return lines


# ----------------------------------------------------------- dev details

def _verdict(outcome: Outcome) -> str:
    grade = outcome.grade
    if grade is None:
        return "not answered"
    if isinstance(grade, AnswerGrade) and not grade.correct:
        rows = "correct" if grade.rows_correct else "wrong"
        text = "correct" if grade.text_correct else "wrong"
        return f"rows {rows}, text {text}"
    if outcome.wrong_category:
        return "declined, wrong category"
    return "correct" if grade.correct else "wrong"


def _details(outcome: Outcome) -> str:
    result, grade = outcome.result, outcome.grade
    lines = [f"Question: {outcome.question}"]
    if isinstance(grade, AnswerGrade):
        lines += [f"Expected: {grade.expected}", f"Graded on: {grade.found}"]
    if outcome.agent_error:
        lines.append(f"The agent failed: {outcome.agent_error}")
    if result is not None:
        lines += [f"Answer: {result.answer}", *render_warnings(result)]
        if result.declined:
            lines.append(f"Declined: {result.declined.category}")
        if result.sql is not None:
            lines += [f"SQL: {result.sql.strip()}", f"Rows ({len(result.rows)}):"]
            lines += [rows_as_json([row])[1:-1] for row in result.rows[:MAX_ROWS_SHOWN]]
    lines += [f"Stopped by {stop.error}: {stop.message}" for stop in outcome.stops]
    return f"{outcome.qid}: {_verdict(outcome)}\n" + indent("\n".join(lines), "  ")


# ----------------------------------------------------------------- report

def render_report(evaluation: Evaluation) -> str:
    """The whole report. For held-out questions only totals, and no scores if incomplete."""
    outcomes = evaluation.outcomes
    header = [
        f"Eval on {'held-out' if evaluation.held_out else 'dev'} questions with {evaluation.model}",
        f"Questions that ran: {len(outcomes)} of {evaluation.planned}",
    ]
    if evaluation.incomplete:
        header += [
            f"INCOMPLETE: {evaluation.stopped_by or 'not every question ran'}.",
            "Do not compare it with a complete run.",
        ]

    sections = [header]
    if not (evaluation.held_out and evaluation.incomplete):
        sections += [_score_lines(outcomes), _check_lines(outcomes)]
    sections += [_stop_lines(outcomes), _usage_lines(evaluation)]
    report = "\n\n".join("\n".join(section) for section in sections)
    if evaluation.held_out:
        return report

    shown = [_details(outcome) for outcome in outcomes if outcome.needs_details]
    note = "Dev questions: wrong, stopped, with a warning or declined with the wrong category"
    return "\n\n".join([report, f"{note}: {len(shown)}", *shown])
