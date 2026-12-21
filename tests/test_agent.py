"""Tests for the agent with fake Claude and BigQuery clients. No network, no real key."""

from __future__ import annotations

import itertools
import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import anthropic
import pytest
from google.api_core.exceptions import BadRequest, Forbidden, RetryError
from google.auth.exceptions import RefreshError

from vehicle_data_agent import agent as module
from vehicle_data_agent.agent import (
    DEFAULT_MODEL,
    INFRASTRUCTURE_ERRORS,
    JOB_TIMEOUT,
    MAX_ATTEMPTS,
    MAX_RESULT_CHARS,
    NO_ATTEMPTS_LEFT,
    AgentError,
    Attempt,
    Decline,
    ModelCall,
    answer_question,
    main,
    render_result,
    total_cost,
)
from vehicle_data_agent.bq import MAX_BYTES_BILLED
from vehicle_data_agent.load import TABLE_ID
from vehicle_data_agent.prompt import (
    DECLINE_CATEGORIES,
    DECLINE_TOOL,
    TOOL,
    build_system_prompt,
)

REPO = Path(__file__).resolve().parents[1]
SQL = f"SELECT COUNT(*) AS n FROM `{TABLE_ID}` LIMIT 1"
NO_LIMIT = f"SELECT COUNT(*) AS n FROM `{TABLE_ID}`"
ROWS = [{"n": 7}]
QUESTION = "Hur många?"
# With the default model: 1,000 x $2 + 100 x $10 per million = $0.003. The API
# reports None for the cache when it is not used.
USAGE = SimpleNamespace(
    input_tokens=1_000, output_tokens=100,
    cache_creation_input_tokens=None, cache_read_input_tokens=None,
)


# ------------------------------------------------------------------ fakes

def says(text: str, stop_reason: str = "end_turn", usage=USAGE):
    return SimpleNamespace(
        stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)], usage=usage
    )


def queries(sql: str):
    call = SimpleNamespace(type="tool_use", id=f"id-{sql}", name=TOOL["name"], input={"sql": sql})
    return SimpleNamespace(stop_reason="tool_use", content=[call], usage=USAGE)


def declines(category: str, reason: str = "Det kan jag inte svara på."):
    call = SimpleNamespace(
        type="tool_use", id="id-decline", name=DECLINE_TOOL["name"],
        input={"category": category, "reason": reason},
    )
    return SimpleNamespace(stop_reason="tool_use", content=[call], usage=USAGE)


class FakeClaude:
    """Gives the scripted responses in order and records every request."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **request):
        self.requests.append(request)
        return self.responses.pop(0)


class FakeBigQuery:
    """Records every job. Dry runs report `dry`; real runs give rows or raise `error`."""

    def __init__(self, rows=ROWS, error=None, dry_error=None, **dry):
        self.rows, self.error, self.dry_error = rows, error, dry_error
        self.dry = {"statement_type": "SELECT", "tables": [TABLE_ID], "bytes": 1_000} | dry
        self.jobs, self.waits = [], []

    def query(self, sql, *, job_config, **options):
        self.jobs.append(SimpleNamespace(sql=sql, config=job_config, options=options))
        if job_config.dry_run and self.dry_error:
            raise self.dry_error
        tables = [
            SimpleNamespace(**dict(zip(("project", "dataset_id", "table_id"), t.split("."))))
            for t in self.dry["tables"]
        ]
        return SimpleNamespace(
            statement_type=self.dry["statement_type"], referenced_tables=tables,
            total_bytes_processed=self.dry["bytes"], result=self._result,
        )

    def _result(self, **options):
        self.waits.append(options)
        if self.error:
            raise self.error
        return self.rows

    @property
    def runs(self) -> list[bool]:
        """For each job, in order, whether it was a dry run."""
        return [job.config.dry_run for job in self.jobs]


def tool_result(claude: FakeClaude, request: int) -> dict:
    """The tool result that request number `request` ends with."""
    (block,) = claude.requests[request]["messages"][-1]["content"]
    return block


# ------------------------------------------------------------ one question

def test_result_holds_the_query_its_rows_and_the_answer():
    claude, client = FakeClaude(queries(SQL), says("Det finns 7.")), FakeBigQuery()
    result = answer_question(QUESTION, claude, client)
    assert result.question == QUESTION
    assert result.model == DEFAULT_MODEL
    assert result.attempts == (Attempt(SQL, (), None),)
    assert (result.sql, result.rows, result.bytes_processed) == (SQL, ROWS, 1_000)
    assert result.answer == "Det finns 7."


def test_requests_carry_the_prompt_both_tools_and_the_question():
    claude = FakeClaude(queries(SQL), says("7"))
    answer_question(QUESTION, claude, FakeBigQuery(), model="another-model")
    for request in claude.requests:
        assert request["model"] == "another-model"
        assert request["system"] == build_system_prompt()
        assert request["tools"] == [TOOL, DECLINE_TOOL]
        assert request["messages"][0] == {"role": "user", "content": QUESTION}


def test_history_is_only_appended_to():
    claude = FakeClaude(queries(NO_LIMIT), queries(SQL), says("7"))
    answer_question(QUESTION, claude, FakeBigQuery())
    histories = [request["messages"] for request in claude.requests]
    assert [len(history) for history in histories] == [1, 3, 5]
    for before, after in zip(histories, histories[1:]):
        assert after[: len(before)] == before


def test_rows_go_to_the_model_and_no_second_query_is_possible():
    claude = FakeClaude(queries(SQL), says("7"))
    answer_question(QUESTION, claude, FakeBigQuery(rows=[{"day": date(2021, 4, 5), "färg": "é"}]))
    block = tool_result(claude, 1)
    assert json.loads(block["content"]) == [{"day": "2021-04-05", "färg": "é"}]
    assert block["is_error"] is False
    assert [r["tool_choice"]["type"] for r in claude.requests] == ["auto", "none"]


def test_an_answer_without_a_query_has_no_sql():
    client = FakeBigQuery()
    result = answer_question(QUESTION, FakeClaude(says("Nej.")), client)
    assert result.attempts == ()
    assert (result.sql, result.rows, result.bytes_processed) == (None, [], None)
    assert client.jobs == []


# ---------------------------------------------------------------- BigQuery

def test_invalid_sql_never_reaches_bigquery():
    claude, client = FakeClaude(queries(NO_LIMIT), says("Nej.")), FakeBigQuery()
    result = answer_question(QUESTION, claude, client)
    assert client.jobs == []
    (attempt,) = result.attempts
    assert "Add a LIMIT" in attempt.problems[0]
    assert attempt.error is None
    assert result.sql is None
    assert "Add a LIMIT" in tool_result(claude, 1)["content"]
    assert tool_result(claude, 1)["is_error"] is True


def test_every_query_is_dry_run_first_with_the_same_sql():
    client = FakeBigQuery()
    answer_question(QUESTION, FakeClaude(queries(SQL), says("7")), client)
    assert client.runs == [True, False]
    assert [job.sql for job in client.jobs] == [SQL, SQL]


def test_every_job_is_capped_in_cost_and_time_and_skips_the_cache():
    client = FakeBigQuery()
    answer_question(QUESTION, FakeClaude(queries(SQL), says("7")), client)
    assert JOB_TIMEOUT == 30
    assert len(client.jobs) == 2
    for job in client.jobs:
        assert job.config.maximum_bytes_billed == MAX_BYTES_BILLED
        assert job.config.use_query_cache is False
        assert int(job.config.job_timeout_ms) == 35_000
        assert job.options["timeout"] == JOB_TIMEOUT
        assert job.options["retry"].timeout == JOB_TIMEOUT
        assert job.options["job_retry"] is None
    (wait,) = client.waits
    assert wait["timeout"] == wait["retry"].timeout == JOB_TIMEOUT
    assert wait["job_retry"] is None


@pytest.mark.parametrize(("dry", "message"), [
    ({"statement_type": "SCRIPT"}, "reads only"),
    ({"tables": [TABLE_ID, "bigquery-public-data.usa_names.usa_1910_current"]}, "reads only"),
    ({"tables": []}, "reads only"),
    ({"bytes": MAX_BYTES_BILLED + 1}, "100,000,001 bytes"),
], ids=["not_select", "other_table", "no_table", "too_many_bytes"])
def test_a_query_that_fails_the_dry_run_check_is_not_run(dry, message):
    client = FakeBigQuery(**dry)
    result = answer_question(QUESTION, FakeClaude(queries(SQL), says("Nej.")), client)
    assert client.runs == [True]
    assert result.sql is None
    assert result.attempts[0].problems == ()
    assert message in result.attempts[0].error


@pytest.mark.parametrize(("failure", "message"), [
    ({"dry_error": BadRequest("long text", errors=[{"message": "Unrecognized name"}])},
     "BigQuery refused the query: Unrecognized name"),
    ({"error": BadRequest("Division by zero")}, "BigQuery refused the query: Division by zero"),
    ({"error": TimeoutError()}, "longer than 30 seconds"),
    ({"rows": [{"all": "x" * MAX_RESULT_CHARS}]}, "too large"),
], ids=["dry_run", "run", "timeout", "too_large"])
def test_failures_the_model_can_fix_go_back_to_it(failure, message):
    claude = FakeClaude(queries(SQL), says("Nej."))
    result = answer_question(QUESTION, claude, FakeBigQuery(**failure))
    assert message in result.attempts[0].error
    assert message in tool_result(claude, 1)["content"]
    assert (result.sql, result.rows, result.bytes_processed) == (None, [], None)


def test_other_bigquery_errors_are_not_sent_to_the_model():
    claude = FakeClaude(queries(SQL))
    with pytest.raises(Forbidden):
        answer_question(QUESTION, claude, FakeBigQuery(dry_error=Forbidden("no access")))
    assert len(claude.requests) == 1


# ---------------------------------------------------------------- attempts

def test_the_model_can_correct_a_refused_query():
    claude = FakeClaude(queries(NO_LIMIT), queries(SQL), says("7"))
    result = answer_question(QUESTION, claude, FakeBigQuery())
    assert [attempt.sql for attempt in result.attempts] == [NO_LIMIT, SQL]
    assert (result.sql, result.rows) == (SQL, ROWS)


def test_attempts_are_limited_and_the_model_is_told():
    assert MAX_ATTEMPTS == 3
    claude = FakeClaude(*[queries(NO_LIMIT)] * MAX_ATTEMPTS, says("Kunde inte besvaras."))
    result = answer_question(QUESTION, claude, FakeBigQuery())
    assert len(result.attempts) == MAX_ATTEMPTS
    assert [r["tool_choice"]["type"] for r in claude.requests] == ["auto"] * 3 + ["none"]
    told = [NO_ATTEMPTS_LEFT in tool_result(claude, i)["content"] for i in (1, 2, 3)]
    assert told == [False, False, True]


@pytest.mark.parametrize("response", [
    says("Halvt sv", stop_reason="max_tokens"), says("", stop_reason="refusal"), says(" "),
], ids=["max_tokens", "refusal", "no_text"])
def test_an_unfinished_response_is_an_error_not_an_answer(response):
    with pytest.raises(AgentError):
        answer_question(QUESTION, FakeClaude(response), FakeBigQuery())


# ---------------------------------------------------------------- decline

@pytest.mark.parametrize("category", DECLINE_CATEGORIES)
def test_a_decline_is_recorded_and_its_reason_is_the_answer(category):
    claude, client = FakeClaude(declines(category, " Det går inte. ")), FakeBigQuery()
    result = answer_question(QUESTION, claude, client)
    assert result.declined == Decline(category, "Det går inte.")
    assert result.answer == "Det går inte."
    assert (result.attempts, result.sql, result.rows) == ((), None, [])
    assert client.jobs == []
    assert len(claude.requests) == 1


def test_the_model_can_decline_after_a_failed_query():
    claude = FakeClaude(queries(NO_LIMIT), declines("not_answerable"))
    result = answer_question(QUESTION, claude, FakeBigQuery())
    assert result.declined.category == "not_answerable"
    assert [attempt.sql for attempt in result.attempts] == [NO_LIMIT]


@pytest.mark.parametrize("before", [
    [queries(SQL)], [queries(NO_LIMIT)] * MAX_ATTEMPTS,
], ids=["after_success", "out_of_attempts"])
def test_a_decline_that_comes_too_late_is_an_error(before):
    claude = FakeClaude(*before, declines("not_answerable"))
    with pytest.raises(AgentError, match="no answer text"):
        answer_question(QUESTION, claude, FakeBigQuery())
    assert claude.requests[-1]["tool_choice"] == {"type": "none"}


@pytest.mark.parametrize(("response", "message"), [
    (declines("something_else"), "unknown category: something_else"),
    (declines("other_data", " "), "without a reason"),
], ids=["category", "reason"])
def test_an_incomplete_decline_is_an_error(response, message):
    with pytest.raises(AgentError, match=message):
        answer_question(QUESTION, FakeClaude(response), FakeBigQuery())


@pytest.mark.parametrize("responses", [
    [queries(SQL), says("Det finns 7.")], [says("Det kan jag inte svara på.")],
], ids=["answer", "refusal_as_text"])
def test_only_the_decline_tool_counts_as_a_decline(responses):
    result = answer_question(QUESTION, FakeClaude(*responses), FakeBigQuery())
    assert result.declined is None


# ------------------------------------------------------ numbers in answers
# 8 is in the column descriptions; 7, 37 and 99 are not.

def test_every_number_in_the_answer_is_recorded_with_its_sources():
    claude = FakeClaude(queries(SQL), says("Det finns 7, inte 8 eller 99."))
    result = answer_question(QUESTION, claude, FakeBigQuery())
    assert [(check.text, check.sources) for check in result.numbers] == [
        ("7", ("rows",)), ("8", ("descriptions",)), ("99", ()),
    ]
    assert result.untraceable_numbers == ("99",)
    assert result.description_only_numbers == ("8",)


def test_numbers_from_the_question_and_the_sql_are_traceable():
    sql = f"SELECT COUNT(*) AS n FROM `{TABLE_ID}` WHERE model_year = 1999 LIMIT 1"
    claude = FakeClaude(queries(sql), says("7 av de 37 är från 1999."))
    assert answer_question("Är det 37?", claude, FakeBigQuery()).untraceable_numbers == ()


@pytest.mark.parametrize("responses", [
    [declines("not_answerable", "Bara 8 av 99, inte 37.")],
    [says("Bara 8 av 99, inte 37.")],
    [*[queries(NO_LIMIT)] * MAX_ATTEMPTS, says("Bara 8 av 99, inte 37.")],
], ids=["declined", "no_query", "out_of_attempts"])
def test_without_a_successful_query_numbers_are_checked_but_descriptions_give_no_note(responses):
    result = answer_question("Är det 37?", FakeClaude(*responses), FakeBigQuery())
    assert result.untraceable_numbers == ("99",)
    assert result.description_only_numbers == ()


@pytest.mark.parametrize("responses", [
    [queries(SQL), says("Cirka 7.")], [declines("other_data", "Cirka allt saknas.")],
], ids=["answer", "declined"])
def test_hedge_words_are_recorded(responses):
    assert answer_question(QUESTION, FakeClaude(*responses), FakeBigQuery()).hedges == ("Cirka",)


# ---------------------------------------------------------------- tracing

@pytest.fixture
def clock(monkeypatch):
    """A clock that moves one second every time it is read."""
    monkeypatch.setattr(module, "time", SimpleNamespace(perf_counter=itertools.count().__next__))


def test_every_model_call_is_recorded(clock):
    cached = SimpleNamespace(
        input_tokens=10, output_tokens=20,
        cache_creation_input_tokens=30, cache_read_input_tokens=40,
    )
    claude = FakeClaude(queries(NO_LIMIT), queries(SQL), says("Det finns 7.", usage=cached))
    result = answer_question(QUESTION, claude, FakeBigQuery())
    plain = ModelCall(1_000, 100, 0, 0, latency_seconds=1, cost_usd=pytest.approx(0.003))
    assert result.calls == (
        plain, plain,
        ModelCall(10, 20, 30, 40, latency_seconds=1, cost_usd=pytest.approx(0.000299)),
    )


def test_total_latency_covers_the_whole_question(clock):
    claude = FakeClaude(queries(SQL), says("Det finns 7."))
    result = answer_question(QUESTION, claude, FakeBigQuery())
    # Read at the start, twice per call and at the end: 0 to 5.
    assert result.latency_seconds == 5


def test_total_cost_is_the_sum_of_the_calls():
    claude = FakeClaude(queries(SQL), says("Det finns 7."))
    assert answer_question(QUESTION, claude, FakeBigQuery()).cost_usd == pytest.approx(0.006)


def test_a_model_without_a_price_has_an_unknown_cost():
    claude = FakeClaude(queries(SQL), says("Det finns 7."))
    result = answer_question(QUESTION, claude, FakeBigQuery(), model="another-model")
    assert result.cost_usd is None
    assert [call.cost_usd for call in result.calls] == [None, None]
    assert result.calls[0].input_tokens == 1_000


def test_one_unknown_cost_makes_the_total_unknown():
    known, unknown = ModelCall(1, 1, 0, 0, 1, 0.5), ModelCall(1, 1, 0, 0, 1, None)
    assert total_cost([known, known]) == 1.0
    assert total_cost([known, unknown]) is None
    assert total_cost([]) == 0


@pytest.mark.parametrize(("responses", "client", "error"), [
    ([queries(SQL)], FakeBigQuery(error=Forbidden("no access")), Forbidden),
    ([says("Halvt sv", stop_reason="max_tokens")], FakeBigQuery(), AgentError),
], ids=["infrastructure", "cut_off"])
def test_calls_made_before_an_error_are_kept(responses, client, error):
    calls = []
    with pytest.raises(error):
        answer_question(QUESTION, FakeClaude(*responses), client, calls=calls)
    assert [call.output_tokens for call in calls] == [100]


def test_infrastructure_errors_are_not_the_agents_own():
    for error in (
        anthropic.AuthenticationError, anthropic.RateLimitError, anthropic.APITimeoutError,
        anthropic.InternalServerError, Forbidden, RetryError, RefreshError,
    ):
        assert issubclass(error, INFRASTRUCTURE_ERRORS)
    assert not issubclass(AgentError, INFRASTRUCTURE_ERRORS)


# ------------------------------------------------------------ command line

def test_output_shows_answer_sql_rows_and_failed_attempts():
    claude = FakeClaude(queries(NO_LIMIT), queries(SQL), says("Det finns 7."))
    text = render_result(answer_question(QUESTION, claude, FakeBigQuery()))
    assert text.startswith("Det finns 7.\n")
    assert f"SQL:\n{SQL}\n" in text
    assert 'Rows (1):\n{"n": 7}\n' in text
    assert "Bytes processed: 1,000" in text
    assert "Attempt 1 failed: Add a LIMIT" in text
    assert "Attempt 2" not in text


def test_output_says_when_no_query_ran():
    text = render_result(answer_question(QUESTION, FakeClaude(says("Nej.")), FakeBigQuery()))
    assert "no query was run" in text


def test_warnings_are_shown_directly_below_the_answer():
    claude = FakeClaude(queries(SQL), says("Drygt 7, 8, 3,5 och 99."))
    text = render_result(answer_question(QUESTION, claude, FakeBigQuery()))
    assert text.split("\n")[:5] == [
        "Drygt 7, 8, 3,5 och 99.",
        "WARNING: Numbers without a known source: 3,5; 99",
        "WARNING: Vague words, so numbers may be inexact: Drygt",
        "Only found in the table description, not in the result: 8",
        "",
    ]


def test_an_answer_with_nothing_to_warn_about_has_no_warnings():
    claude = FakeClaude(queries(SQL), says("Det finns 7."))
    text = render_result(answer_question(QUESTION, claude, FakeBigQuery()))
    assert text.startswith("Det finns 7.\n\nSQL:")


@pytest.mark.parametrize(("model", "cost"), [
    (DEFAULT_MODEL, "$0.0060"), ("another-model", "unknown"),
])
def test_output_ends_with_tokens_time_and_cost(clock, model, cost):
    claude = FakeClaude(queries(SQL), says("Det finns 7."))
    text = render_result(answer_question(QUESTION, claude, FakeBigQuery(), model=model))
    assert text.endswith(
        "\n\nModel calls: 2, tokens: 2,000 in and 200 out, time: 5.0 s, "
        f"estimated cost: {cost}"
    )


def test_output_shows_a_decline_with_its_category_and_warnings(clock):
    claude = FakeClaude(declines("modify_data", "Jag ändrar inte 99 annonser."))
    text = render_result(answer_question(QUESTION, claude, FakeBigQuery()))
    assert text == (
        "Jag ändrar inte 99 annonser.\n"
        "WARNING: Numbers without a known source: 99\n\n"
        "Declined: modify_data\n"
        "SQL: no query was run successfully.\n\n"
        "Model calls: 1, tokens: 1,000 in and 100 out, time: 3.0 s, estimated cost: $0.0030"
    )


def run_main(argv: list[str], claude: FakeClaude) -> int:
    """main with fake clients. Also used by the subprocess below, so no monkeypatch."""
    module.anthropic.Anthropic, original = lambda: claude, module.anthropic.Anthropic
    module.make_client, original_client = FakeBigQuery, module.make_client
    try:
        return main(argv)
    finally:
        module.anthropic.Anthropic, module.make_client = original, original_client


@pytest.mark.parametrize(("options", "model"), [([], DEFAULT_MODEL), (["--model", "m"], "m")])
def test_cli_uses_the_chosen_model_and_never_prints_the_key(monkeypatch, capsys, options, model):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "not-a-real-key")
    claude = FakeClaude(queries(SQL), says("Det finns 7."))
    assert run_main([QUESTION, *options], claude) == 0
    assert claude.requests[0]["model"] == model
    out, err = capsys.readouterr()
    assert SQL in out
    assert "not-a-real-key" not in out + err


def test_cli_stops_without_a_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    claude = FakeClaude()
    with pytest.raises(SystemExit, match="ANTHROPIC_API_KEY is not set"):
        run_main([QUESTION], claude)
    assert claude.requests == []


# ------------------------------------------------------------------- eval/

# Runs in a new process, because audit hooks cannot be removed and because the
# other tests have already imported the modules that read eval/.
ISOLATION_SCRIPT = """
import os, pathlib, sys
EVAL = os.path.realpath(sys.argv[1])
touched = []

def hook(event, args):
    if event in ("open", "os.listdir", "os.scandir") and isinstance(args[0], (str, bytes)):
        path = os.path.realpath(os.fsdecode(args[0]))
        if path == EVAL or path.startswith(EVAL + os.sep):
            touched.append(event)
            raise PermissionError("blocked: a read under eval/")

sys.addaudithook(hook)

import test_agent as t
t.run_main([t.QUESTION], t.FakeClaude(t.queries(t.NO_LIMIT), t.queries(t.SQL), t.says("7")))
assert not touched, "the agent read something under eval/"

EVAL_MODULES = ("reference", "split", "evaluate")
loaded = {f"vehicle_data_agent.{name}" for name in EVAL_MODULES} & set(sys.modules)
assert not loaded, f"the agent imports {sorted(loaded)}"

# The hook must really work, or the checks above prove nothing.
rules = pathlib.Path(EVAL, "RULES.md")
for read in (lambda: open(rules), rules.read_bytes, lambda: list(rules.parent.iterdir())):
    try:
        read()
    except PermissionError:
        continue
    raise AssertionError("the hook did not block a read")
print("ISOLATED")
"""


def test_the_agent_never_reads_eval_or_imports_the_modules_that_do():
    run = subprocess.run(
        [sys.executable, "-c", ISOLATION_SCRIPT, str(REPO / "eval")],
        cwd=REPO, capture_output=True, text=True, timeout=60,
        env=os.environ | {
            "PYTHONPATH": os.pathsep.join([str(Path(__file__).parent), *sys.path]),
            "ANTHROPIC_API_KEY": "not-a-real-key",
        },
    )
    assert run.returncode == 0, run.stderr[-1_000:]
    assert run.stdout.endswith("ISOLATED\n")
