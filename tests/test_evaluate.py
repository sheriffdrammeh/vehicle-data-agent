"""Tests for the eval runner with fakes and made-up questions. No Claude, no BigQuery.

Only one test touches the real split, and it asserts on counts, never on ids.
"""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest
from google.api_core.exceptions import Forbidden, ServiceUnavailable
from google.auth.exceptions import RefreshError

from vehicle_data_agent import evaluate as module
from vehicle_data_agent.agent import DEFAULT_MODEL, AgentError, AgentResult, Decline, ModelCall
from vehicle_data_agent.answer_check import check_numbers
from vehicle_data_agent.evaluate import (
    EVAL_DIR,
    HELD_OUT_LOG,
    Question,
    clean_commit,
    load_questions,
    main,
    run_eval,
    worst_case_cost,
)
from vehicle_data_agent.grading import AnswerGrade, RefusalGrade
from vehicle_data_agent.pricing import PRICES
from vehicle_data_agent.split import sha256_hex

CALL = ModelCall(1_000, 100, 0, 0, latency_seconds=1.0, cost_usd=0.25)
MODIFIED = datetime(2026, 1, 1, tzinfo=UTC)


def answered(n: int) -> AgentResult:
    answer, rows, sql = f"Det finns {n}.", [{"n": n}], "SELECT 1"
    return AgentResult(
        question="", model="m", attempts=(), sql=sql, rows=rows, bytes_processed=1, declined=None,
        answer=answer, numbers=check_numbers(answer, "", rows, sql), untraceable_numbers=(),
        description_only_numbers=(), hedges=(), calls=(CALL,), latency_seconds=1.0, cost_usd=0.25,
    )


def declined() -> AgentResult:
    return AgentResult(
        question="", model="m", attempts=(), sql=None, rows=[], bytes_processed=None,
        declined=Decline("modify_data", "Nej."), answer="Nej.", numbers=(), untraceable_numbers=(),
        description_only_numbers=(), hedges=(), calls=(CALL,), latency_seconds=1.0, cost_usd=0.25,
    )


def claude_error(kind, status: int):
    response = SimpleNamespace(status_code=status, headers={}, request=None)
    return kind("secret message", response=response, body=None)


FATAL = [
    claude_error(anthropic.AuthenticationError, 401),
    claude_error(anthropic.PermissionDeniedError, 403),
    claude_error(anthropic.BadRequestError, 400),
    RefreshError("secret message"),
    Forbidden("secret message"),
]
TRANSIENT = [
    claude_error(anthropic.RateLimitError, 429),
    claude_error(anthropic.InternalServerError, 500),
    anthropic.APITimeoutError(request=None),
    ServiceUnavailable("secret message"),
]


class FakeAgent:
    """Gives the scripted results in order, or raises them. Every question costs $0.25."""

    def __init__(self, *script):
        self.script, self.asked = list(script), []

    def __call__(self, text, calls):
        self.asked.append(text)
        calls.append(CALL)
        step = self.script.pop(0)
        if isinstance(step, BaseException):
            raise step
        return step


def ask_for(n: int) -> list[Question]:
    """Questions 1 to n; the right answer to number i is 100 + i."""
    return [
        Question(f"id-{i}", f"text {i}", None, [{"listings": 100 + i}]) for i in range(1, n + 1)
    ]


def run(questions, agent, *, held_out=False, max_cost=100.0):
    return run_eval(questions, agent, None, model="m", held_out=held_out, max_cost=max_cost)


# ------------------------------------------------------------ one by one

def test_every_question_is_asked_once_and_graded():
    questions = [*ask_for(2), Question("id-r", "refuse", "A", [])]
    agent = FakeAgent(answered(101), answered(999), declined())
    evaluation = run(questions, agent)
    assert agent.asked == ["text 1", "text 2", "refuse"]
    assert [o.correct for o in evaluation.outcomes] == [True, False, True]
    assert [o.is_refusal for o in evaluation.outcomes] == [False, False, True]
    assert evaluation.calls == (CALL,) * 3
    assert not evaluation.incomplete


def test_a_failure_by_the_agent_is_wrong_and_not_rerun():
    questions = [*ask_for(1), Question("id-r", "refuse", "A", [])]
    agent = FakeAgent(AgentError("cut off"), AgentError("cut off"))
    first, second = run(questions, agent).outcomes
    assert first.grade == AnswerGrade(False, False, "101", "nothing")
    assert second.grade == RefusalGrade(False, None)
    assert first.agent_error == "cut off"
    assert len(agent.asked) == 2


# ----------------------------------------------------------------- reruns

@pytest.mark.parametrize("error", TRANSIENT, ids=lambda e: type(e).__name__)
def test_a_stopped_question_is_rerun_once_after_the_others(error):
    agent = FakeAgent(error, answered(102), answered(101))
    evaluation = run(ask_for(2), agent)
    assert agent.asked == ["text 1", "text 2", "text 1"]
    first, second = evaluation.outcomes
    assert first.correct and first.rerun
    assert [stop.error for stop in first.stops] == [type(error).__name__]
    assert second.correct and not second.rerun and second.stops == ()
    assert len(evaluation.calls) == 3
    assert not evaluation.incomplete


def test_a_question_stopped_twice_is_not_answered():
    agent = FakeAgent(TRANSIENT[0], TRANSIENT[3])
    (outcome,) = run(ask_for(1), agent).outcomes
    assert outcome.grade is None
    assert [stop.error for stop in outcome.stops] == ["RateLimitError", "ServiceUnavailable"]
    assert len(agent.asked) == 2


def test_a_wrong_answer_is_never_rerun():
    agent = FakeAgent(answered(999))
    run(ask_for(1), agent)
    assert len(agent.asked) == 1


# ------------------------------------------------- errors that end the run

@pytest.mark.parametrize("error", FATAL, ids=lambda e: type(e).__name__)
def test_an_error_that_hits_every_question_ends_the_run_at_once(error):
    agent = FakeAgent(answered(101), error)
    evaluation = run(ask_for(3), agent)
    assert agent.asked == ["text 1", "text 2"]
    assert len(evaluation.outcomes) == 1
    assert evaluation.stopped_by.startswith(f"{type(error).__name__}, ")
    assert "secret" not in evaluation.stopped_by
    assert len(evaluation.calls) == 2  # the call before the error is paid for too


def test_a_fatal_error_in_a_rerun_leaves_the_question_not_answered():
    evaluation = run(ask_for(1), FakeAgent(TRANSIENT[0], FATAL[0]))
    (outcome,) = evaluation.outcomes
    assert outcome.grade is None and not outcome.rerun
    assert evaluation.incomplete


@pytest.mark.parametrize("held_out", [False, True])
def test_an_unexpected_error_keeps_the_results_and_is_silent_for_held_out(capsys, held_out):
    evaluation = run(ask_for(2), FakeAgent(answered(101), KeyError("secret")), held_out=held_out)
    assert len(evaluation.outcomes) == 1
    assert evaluation.stopped_by == "unexpected KeyError"
    assert ("secret" in capsys.readouterr().err) is not held_out


def test_an_interrupted_run_keeps_the_results():
    evaluation = run(ask_for(2), FakeAgent(answered(101), KeyboardInterrupt()))
    assert len(evaluation.outcomes) == 1
    assert evaluation.stopped_by == "interrupted from the keyboard"


# ------------------------------------------------------------- cost limit

@pytest.mark.parametrize(("max_cost", "asked"), [(0.25, 1), (0.26, 2), (0.50, 2), (0.51, 3)])
def test_the_run_stops_when_the_cost_reaches_the_limit(max_cost, asked):
    agent = FakeAgent(*[answered(n) for n in (101, 102, 103, 104)])
    evaluation = run(ask_for(4), agent, max_cost=max_cost)
    assert len(agent.asked) == len(evaluation.outcomes) == asked
    assert evaluation.stopped_by == f"the cost limit of ${max_cost:.2f} was reached"


def test_reaching_the_limit_on_the_last_question_is_a_complete_run():
    assert not run(ask_for(1), FakeAgent(answered(101)), max_cost=0.25).incomplete


def test_reruns_are_skipped_at_the_limit():
    agent = FakeAgent(TRANSIENT[0])
    evaluation = run(ask_for(1), agent, max_cost=0.25)
    assert len(agent.asked) == 1
    assert evaluation.outcomes[0].grade is None and not evaluation.outcomes[0].rerun
    assert evaluation.incomplete


def test_worst_case_cost():
    one = worst_case_cost(ask_for(1), DEFAULT_MODEL)
    # 4 calls of 16,000 output tokens, twice, are $1.28 alone.
    assert 1.28 < one < 2.50
    assert worst_case_cost(ask_for(3), DEFAULT_MODEL) == pytest.approx(3 * one)


def test_worst_case_cost_prices_each_call_on_its_own():
    # Every call stays under Haiku's 100,000-token limit, so all pay its short
    # prices, which are 1/20 of Sonnet's. Summed into one request, they would not.
    sonnet = worst_case_cost(ask_for(1), "claude-sonnet-5-5")
    assert worst_case_cost(ask_for(1), "claude-haiku-5-5") == pytest.approx(sonnet / 20)


# ------------------------------------------------------------------ files

def write_eval_dir(path: Path) -> Path:
    """Four made-up questions, two of each kind; dev-1 and dev-r are dev."""
    questions = "".join(
        f'[[answerable]]\nid = "{qid}"\ncategory = 1\nquestion = "ask {qid}"\n'
        for qid in ("dev-1", "secret-1")
    ) + "".join(
        f'[[refusal]]\nid = "{qid}"\ncategory = "A"\nquestion = "ask {qid}"\n'
        for qid in ("dev-r", "secret-r")
    )
    reference = '[dev-1]\ntop_n = 2\nordered = true\n[secret-1]\n'
    (path / "questions.toml").write_text(questions)
    (path / "reference.toml").write_text(reference)
    questions_sha = sha256_hex(questions.encode())
    (path / "expected.json").write_text(json.dumps({
        "questions_sha256": questions_sha, "reference_sha256": sha256_hex(reference.encode()),
        "table": {"modified": MODIFIED.isoformat()},
        "results": {qid: {"rows": [{"listings": 101}]} for qid in ("dev-1", "secret-1")},
    }))
    (path / "split.toml").write_text(
        f'questions_sha256 = "{questions_sha}"\n'
        '[held_out]\nanswerable = ["secret-1"]\nrefusal = ["secret-r"]\n'
    )
    (path / "aliases.toml").write_bytes((EVAL_DIR / "aliases.toml").read_bytes())
    return path


def test_questions_are_loaded_by_split(tmp_path):
    write_eval_dir(tmp_path)
    assert load_questions(tmp_path, held_out=False) == [
        Question("dev-1", "ask dev-1", None, [{"listings": 101}], ordered=True),
        Question("dev-r", "ask dev-r", "A", []),
    ]
    assert [q.qid for q in load_questions(tmp_path, held_out=True)] == ["secret-1", "secret-r"]


@pytest.mark.parametrize(("changed", "blamed"), [
    ("questions.toml", "split.toml"), ("reference.toml", "expected.json"),
])
def test_files_that_do_not_belong_together_are_refused(tmp_path, changed, blamed):
    write_eval_dir(tmp_path)
    with (tmp_path / changed).open("a") as file:
        file.write("# changed\n")
    with pytest.raises(SystemExit, match=f"{blamed} was made from other versions"):
        load_questions(tmp_path, held_out=False)


def test_the_real_files_give_25_dev_and_15_held_out_questions():
    dev, held_out = (load_questions(EVAL_DIR, held_out=flag) for flag in (False, True))
    sizes = [len(dev), len(held_out), len({q.qid for q in dev + held_out})]
    refusals = [sum(q.refusal_category is not None for q in part) for part in (dev, held_out)]
    assert sizes == [25, 15, 40]
    assert refusals == [5, 5]


# ----------------------------------------------------------- command line

@pytest.fixture
def cli(tmp_path, monkeypatch):
    """main on the made-up questions. Set .agent and .reply; .run returns the exit code."""
    write_eval_dir(tmp_path)
    table = SimpleNamespace(modified=MODIFIED)
    state = SimpleNamespace(agent=FakeAgent(answered(101), declined()), reply="yes", table=table)
    state.log = tmp_path / HELD_OUT_LOG

    def ask(text, claude, client, model, calls):
        state.model = model
        state.log_when_asked = state.log.read_text() if state.log.exists() else ""
        return state.agent(text, calls)

    def reply(prompt):
        if isinstance(state.reply, BaseException):
            raise state.reply
        return state.reply

    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    monkeypatch.setattr(module, "answer_question", ask)
    monkeypatch.setattr(module.anthropic, "Anthropic", lambda: None)
    monkeypatch.setattr(
        module, "make_client", lambda: SimpleNamespace(get_table=lambda table_id: state.table)
    )
    monkeypatch.setattr(module, "clean_commit", lambda eval_dir: "abc123")
    monkeypatch.setattr("builtins.input", reply)
    state.run = lambda *argv: main(["--max-cost", "5", *argv], eval_dir=tmp_path)
    return state


def test_dev_is_the_default_and_is_not_logged(cli, capsys):
    assert cli.run() == 0
    assert cli.agent.asked == ["ask dev-1", "ask dev-r"]
    assert cli.model == DEFAULT_MODEL
    out = capsys.readouterr().out
    assert "Questions: 2 dev" in out
    assert "Worst-case cost: $" in out
    assert "Cost limit: $5.00" in out
    assert "Eval on dev questions" in out
    assert not cli.log.exists()


@pytest.mark.parametrize("reply", ["", "y", "Yes", "no", EOFError()])
@pytest.mark.parametrize("options", [[], ["--held-out"]])
def test_nothing_runs_without_a_yes(cli, reply, options):
    cli.reply = reply
    with pytest.raises(SystemExit, match="Nothing was run"):
        cli.run(*options)
    assert cli.agent.asked == []
    assert not cli.log.exists()


def test_a_held_out_run_is_logged_before_the_first_question(cli):
    assert cli.run("--held-out") == 0
    assert cli.agent.asked == ["ask secret-1", "ask secret-r"]
    started, finished = map(json.loads, cli.log.read_text().splitlines())
    assert json.loads(cli.log_when_asked) == started
    assert datetime.fromisoformat(started.pop("date")).tzinfo is not None
    assert started == {"event": "started", "run": 1, "commit": "abc123", "model": DEFAULT_MODEL}
    assert finished.pop("date")
    assert finished == {"event": "finished", "run": 1, "complete": True, "questions_ran": 2}


def test_held_out_runs_are_numbered_also_after_an_interrupted_one(cli, capsys):
    cli.log.write_text('{"event": "started", "run": 1}\n')
    cli.run("--held-out")
    assert "held-out run number 2" in capsys.readouterr().out
    lines = cli.log.read_text().splitlines()
    assert lines[0] == '{"event": "started", "run": 1}'
    assert [json.loads(line)["run"] for line in lines] == [1, 2, 2]


@pytest.mark.parametrize("script", [
    [answered(999), answered(999)],
    [TRANSIENT[0], AgentError("secret"), TRANSIENT[0]],
    [answered(101), FATAL[-1]],
    [KeyError("secret")],
], ids=["wrong", "stopped", "fatal", "bug"])
def test_a_held_out_run_reveals_no_question(cli, capfd, script):
    cli.agent = FakeAgent(*script)
    cli.run("--held-out")
    output = "".join(capfd.readouterr()) + cli.log.read_text()
    for text in ("secret", "ask ", "101", "999"):
        assert text not in output


def test_an_incomplete_run_has_another_exit_code(cli, capsys):
    cli.agent = FakeAgent(FATAL[0])
    assert cli.run() == 1
    assert "INCOMPLETE: AuthenticationError, Claude refused the API key" in capsys.readouterr().out


def test_a_changed_table_is_refused(cli):
    cli.table = SimpleNamespace(modified=datetime(2026, 1, 2, tzinfo=UTC))
    with pytest.raises(SystemExit, match="table has changed"):
        cli.run()
    assert cli.agent.asked == []


def test_the_key_is_required(cli, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY is not set"):
        cli.run()


@pytest.mark.parametrize("argv", [
    [], ["--max-cost", "0"], ["--max-cost", "-1"], ["--max-cost", "inf"], ["--max-cost", "nan"],
    ["--max-cost", "5", "--model", "a-model-without-a-price"],
])
def test_a_limit_and_a_model_with_a_price_are_required(argv, capsys):
    with pytest.raises(SystemExit) as error:
        main(argv)
    assert error.value.code == 2
    assert "a-model-without-a-price" not in PRICES


# -------------------------------------------------------------------- git

def test_held_out_needs_a_clean_tree_apart_from_its_own_log(tmp_path):
    eval_dir = tmp_path / "eval"
    eval_dir.mkdir()

    def git(*args):
        identity = ["-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "-C", tmp_path, *identity, *args], check=True, capture_output=True)

    git("init")
    (eval_dir / "a.txt").write_text("1")
    (eval_dir / HELD_OUT_LOG).write_text("1")
    git("add", ".")
    git("commit", "--no-gpg-sign", "-m", "first")
    assert len(clean_commit(eval_dir)) == 40

    (eval_dir / HELD_OUT_LOG).write_text("2")
    assert len(clean_commit(eval_dir)) == 40

    outside = tmp_path / "code.py"
    outside.write_text("new")
    with pytest.raises(SystemExit, match="Commit or remove your changes"):
        clean_commit(eval_dir)
    outside.unlink()
    (eval_dir / "a.txt").write_text("2")
    with pytest.raises(SystemExit, match="Commit or remove your changes"):
        clean_commit(eval_dir)
