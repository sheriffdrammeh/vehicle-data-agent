"""Run the agent on the evaluation questions and grade it by eval/RULES.md.

The only module that runs questions from eval/. Dev questions are the default;
the held-out ones need --held-out. Which questions are held out is read from
eval/split.toml and never printed: progress is shown as a count, and a held-out
report holds only totals.

Costs money. Nothing is asked before the number of questions and the worst-case
cost have been shown and confirmed, and the run stops at --max-cost.

Usage:
    gcloud auth application-default login   # without --impersonate-service-account
    uv run --env-file .env python -m vehicle_data_agent.evaluate --max-cost 5
    uv run --env-file .env python -m vehicle_data_agent.evaluate --max-cost 5 --held-out
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tomllib
import traceback
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

import anthropic
from google.api_core.exceptions import Forbidden
from google.auth.exceptions import RefreshError

from vehicle_data_agent.agent import (
    DEFAULT_MODEL,
    INFRASTRUCTURE_ERRORS,
    MAX_ATTEMPTS,
    MAX_RESULT_CHARS,
    MAX_TOKENS,
    AgentError,
    AgentResult,
    ModelCall,
    answer_question,
    total_cost,
)
from vehicle_data_agent.bq import make_client
from vehicle_data_agent.grading import (
    Aliases,
    AnswerGrade,
    RefusalGrade,
    grade_answer,
    grade_refusal,
    question_kind,
)
from vehicle_data_agent.load import TABLE_ID
from vehicle_data_agent.pricing import PRICES, cost_usd
from vehicle_data_agent.prompt import DECLINE_TOOL, TOOL, build_system_prompt
from vehicle_data_agent.report import Evaluation, Outcome, Stop, render_report
from vehicle_data_agent.split import sha256_hex

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"
HELD_OUT_LOG = "held_out_runs.jsonl"

# Errors that would hit every question. They end the eval at once.
FATAL_ERRORS = {
    anthropic.AuthenticationError: "Claude refused the API key; check ANTHROPIC_API_KEY",
    anthropic.PermissionDeniedError: "the API key may not use this model",
    # The agent builds every request the same way, so one bad request means all are.
    anthropic.BadRequestError: "Claude refused the request; check the credit balance",
    RefreshError: "the Google login does not work; run gcloud auth application-default login",
    Forbidden: "Google refused access; see docs/agent-permissions.md",
}

# For the worst case only. Two characters per token is low, so it overestimates.
CHARS_PER_TOKEN = 2
ERROR_TOKENS = 1_000  # a refused query's reason, sent back to the model


class CostLimitReached(Exception):
    """The actual cost has reached --max-cost."""


# -------------------------------------------------------------- questions

@dataclass(frozen=True)
class Question:
    qid: str
    text: str
    refusal_category: str | None  # None for an answerable question
    expected_rows: list[dict]  # empty for a refusal question
    ordered: bool = False


def load_questions(eval_dir: Path, *, held_out: bool) -> list[Question]:
    """The dev or the held-out questions, after checking that the files belong together."""
    questions_bytes = (eval_dir / "questions.toml").read_bytes()
    reference_bytes = (eval_dir / "reference.toml").read_bytes()
    questions = tomllib.loads(questions_bytes.decode("utf-8"))
    reference = tomllib.loads(reference_bytes.decode("utf-8"))
    expected = json.loads((eval_dir / "expected.json").read_text(encoding="utf-8"))
    split = tomllib.loads((eval_dir / "split.toml").read_text(encoding="utf-8"))

    for name, recorded, actual in (
        ("split.toml", split["questions_sha256"], sha256_hex(questions_bytes)),
        ("expected.json", expected["questions_sha256"], sha256_hex(questions_bytes)),
        ("expected.json", expected["reference_sha256"], sha256_hex(reference_bytes)),
    ):
        if recorded != actual:
            raise SystemExit(f"{name} was made from other versions of the eval files.")

    answerable = [
        Question(
            q["id"], q["question"], None, expected["results"][q["id"]]["rows"],
            reference[q["id"]].get("ordered", False),
        )
        for q in questions["answerable"]
    ]
    refusals = [Question(q["id"], q["question"], q["category"], []) for q in questions["refusal"]]
    held = {*split["held_out"]["answerable"], *split["held_out"]["refusal"]}
    return [q for q in answerable + refusals if (q.qid in held) == held_out]


def check_table(client, eval_dir: Path) -> None:
    """Fail when the table has changed since the expected results were made."""
    expected = json.loads((eval_dir / "expected.json").read_text(encoding="utf-8"))["table"]
    if client.get_table(TABLE_ID).modified.isoformat() != expected["modified"]:
        raise SystemExit(
            "The BigQuery table has changed since expected.json was made. "
            "Run vehicle_data_agent.reference again."
        )


# ------------------------------------------------------------------- cost

def worst_case_cost(questions: list[Question], model: str) -> float:
    """If every question used all its attempts and tokens, and was rerun once."""
    fixed = build_system_prompt() + json.dumps([TOOL, DECLINE_TOOL])
    calls = MAX_ATTEMPTS + 1
    total = 0.0
    for question in questions:
        prompt = (len(fixed) + len(question.text)) // CHARS_PER_TOKEN
        # Priced call by call, because prices can depend on each call's prompt length.
        for call in range(calls):
            # Every call sends the prompt again, with all earlier responses and errors;
            # the last one also carries the largest result.
            history = call * (MAX_TOKENS + ERROR_TOKENS)
            if call == calls - 1:
                history += MAX_RESULT_CHARS // CHARS_PER_TOKEN
            total += 2 * cost_usd(
                model, input_tokens=prompt + history, output_tokens=MAX_TOKENS
            )
    return total


# -------------------------------------------------------------------- run

# Asks the agent one question and adds its model calls to the list.
Ask = Callable[[str, list[ModelCall]], AgentResult]


def _failed(question: Question) -> AnswerGrade | RefusalGrade:
    """The grade when the agent itself failed: wrong."""
    if question.refusal_category is not None:
        return RefusalGrade(False, None)
    _, column = question_kind(question.expected_rows)
    expected = ", ".join(str(row[column]) for row in question.expected_rows)
    return AnswerGrade(False, False, expected, "nothing")


def run_question(
    question: Question, ask: Ask, aliases: Aliases, calls: list[ModelCall]
) -> Outcome:
    """Ask and grade one question. Errors that would hit every question are raised."""
    outcome = Outcome(
        question.qid, question.text, question.refusal_category is not None, None, None
    )
    own_calls: list[ModelCall] = []
    try:
        result = ask(question.text, own_calls)
    except tuple(FATAL_ERRORS):
        raise
    except INFRASTRUCTURE_ERRORS as error:
        return replace(outcome, stops=(Stop(type(error).__name__, str(error)),))
    except AgentError as error:
        return replace(outcome, grade=_failed(question), agent_error=str(error))
    finally:
        calls += own_calls

    if question.refusal_category is not None:
        grade = grade_refusal(question.refusal_category, result)
    else:
        grade = grade_answer(question.expected_rows, question.ordered, result, aliases)
    return replace(outcome, grade=grade, result=result)


def run_eval(
    questions: list[Question],
    ask: Ask,
    aliases: Aliases,
    *,
    model: str,
    held_out: bool,
    max_cost: float,
) -> Evaluation:
    """Ask every question, then rerun once those that infrastructure errors stopped.

    Always returns what was done so far, whatever ended the run.
    """
    outcomes: list[Outcome] = []
    calls: list[ModelCall] = []
    stopped_by = None

    def run(question: Question, progress: str) -> Outcome:
        if total_cost(calls) >= max_cost:
            raise CostLimitReached
        print(progress, file=sys.stderr)
        return run_question(question, ask, aliases, calls)

    try:
        for number, question in enumerate(questions, start=1):
            outcomes.append(run(question, f"Question {number} of {len(questions)}"))
        for index, first in enumerate(outcomes):
            if first.stops:
                again = run(questions[index], "Rerunning a stopped question")
                outcomes[index] = replace(again, stops=first.stops + again.stops, rerun=True)
    except CostLimitReached:
        stopped_by = f"the cost limit of ${max_cost:.2f} was reached"
    except KeyboardInterrupt:
        stopped_by = "interrupted from the keyboard"
    except tuple(FATAL_ERRORS) as error:
        reason = next(text for kind, text in FATAL_ERRORS.items() if isinstance(error, kind))
        stopped_by = f"{type(error).__name__}, {reason}"
    except Exception as error:  # a bug: keep the results that were paid for
        stopped_by = f"unexpected {type(error).__name__}"
        if not held_out:  # the message could hold something from the question
            traceback.print_exc()
    return Evaluation(model, held_out, len(questions), tuple(outcomes), tuple(calls), stopped_by)


# ----------------------------------------------------------- held-out log

def _git(eval_dir: Path, *args: str) -> str:
    run = subprocess.run(
        ["git", "-C", str(eval_dir), *args], capture_output=True, text=True, check=True
    )
    return run.stdout.strip()


def clean_commit(eval_dir: Path) -> str:
    """The current commit. Fails when files have changed, as it would not describe the run."""
    if _git(eval_dir, "status", "--porcelain", "--", ":/", f":!{HELD_OUT_LOG}"):
        raise SystemExit("Commit or remove your changes first: held-out runs log the git commit.")
    return _git(eval_dir, "rev-parse", "HEAD")


def held_out_runs(eval_dir: Path) -> int:
    """How many held-out runs have been started, finished or not."""
    log = eval_dir / HELD_OUT_LOG
    if not log.exists():
        return 0
    entries = map(json.loads, log.read_text(encoding="utf-8").splitlines())
    return sum(entry["event"] == "started" for entry in entries)


def log_held_out(eval_dir: Path, event: str, run: int, **details) -> None:
    """Add one line to the log. Earlier lines are never changed."""
    date = datetime.now(UTC).isoformat(timespec="seconds")
    entry = {"event": event, "run": run, "date": date, **details}
    with (eval_dir / HELD_OUT_LOG).open("a", encoding="utf-8", newline="\n") as log:
        log.write(json.dumps(entry) + "\n")


# ------------------------------------------------------------------- main

def _confirmed() -> bool:
    try:
        return input("Type yes to start: ").strip() == "yes"
    except EOFError:
        return False


def _positive(text: str) -> float:
    value = float(text)
    if not 0 < value < float("inf"):
        raise argparse.ArgumentTypeError("must be above 0")
    return value


def main(argv: list[str] | None = None, eval_dir: Path = EVAL_DIR) -> int:
    parser = argparse.ArgumentParser(description="Run and grade the evaluation questions.")
    parser.add_argument(
        "--max-cost", type=_positive, required=True, metavar="USD",
        help="stop when the actual cost of the model calls reaches this",
    )
    parser.add_argument(
        "--held-out", action="store_true", help="run the held-out questions; every run is logged"
    )
    parser.add_argument(
        "--model", choices=sorted(PRICES), default=DEFAULT_MODEL, help="default: %(default)s"
    )
    args = parser.parse_args(argv)
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set. Put it in .env and use --env-file .env.")

    questions = load_questions(eval_dir, held_out=args.held_out)
    aliases = Aliases(tomllib.loads((eval_dir / "aliases.toml").read_text(encoding="utf-8")))
    commit = clean_commit(eval_dir) if args.held_out else None
    try:
        client = make_client()
        check_table(client, eval_dir)
    except INFRASTRUCTURE_ERRORS as error:
        raise SystemExit(f"Nothing was run. {type(error).__name__}: {error}") from error

    print(f"Questions: {len(questions)} {'held-out' if args.held_out else 'dev'}")
    print(f"Model: {args.model}")
    print(f"Worst-case cost: ${worst_case_cost(questions, args.model):.2f}, for information")
    print(f"Cost limit: ${args.max_cost:.2f}, checked after each question")
    run = held_out_runs(eval_dir) + 1
    if args.held_out:
        print(f"This will be held-out run number {run}. It is logged when it starts.")
    if not _confirmed():
        raise SystemExit("Nothing was run.")

    if args.held_out:
        log_held_out(eval_dir, "started", run, commit=commit, model=args.model)
    claude = anthropic.Anthropic()
    evaluation = run_eval(
        questions,
        lambda text, calls: answer_question(text, claude, client, args.model, calls),
        aliases,
        model=args.model,
        held_out=args.held_out,
        max_cost=args.max_cost,
    )
    if args.held_out:
        log_held_out(
            eval_dir, "finished", run,
            complete=not evaluation.incomplete, questions_ran=len(evaluation.outcomes),
        )
    print("\n" + render_report(evaluation))
    return 1 if evaluation.incomplete else 0


if __name__ == "__main__":
    raise SystemExit(main())
