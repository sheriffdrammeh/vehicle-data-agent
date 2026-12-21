"""Answer a question in Swedish about the listings by letting Claude write the SQL.

Every query is validated, dry-run, checked again from what BigQuery reports,
and only then run, as the read-only service account. Problems the model can
fix go back to it, for at most MAX_ATTEMPTS queries. After the first query that
succeeds, the model answers from its rows. Until then it may decline instead.

The numbers in every answer, also in a refusal, are traced to their sources.
Whatever cannot be traced is recorded and shown as a warning, never removed.
Every model call is recorded with its tokens, latency and estimated cost.

Never reads anything under eval/. The API key is read from the environment
only, and is never printed.

Usage:
    gcloud auth application-default login   # without --impersonate-service-account
    uv run --env-file .env python -m vehicle_data_agent.agent "Hur många annonser finns det?"
"""

from __future__ import annotations

import argparse
import json
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass

import anthropic
from google.api_core.exceptions import BadRequest, GoogleAPIError
from google.auth.exceptions import GoogleAuthError
from google.cloud import bigquery

from vehicle_data_agent.answer_check import (
    DESCRIPTIONS,
    NumberCheck,
    check_numbers,
    find_hedges,
)
from vehicle_data_agent.bq import MAX_BYTES_BILLED, build_job_config, make_client
from vehicle_data_agent.load import TABLE_ID
from vehicle_data_agent.pricing import cost_usd
from vehicle_data_agent.prompt import (
    DECLINE_CATEGORIES,
    DECLINE_NAME,
    DECLINE_TOOL,
    TOOL,
    build_system_prompt,
)
from vehicle_data_agent.validate import sql_problems

DEFAULT_MODEL = "claude-sonnet-5-5"
EFFORT = "medium"  # set explicitly, because the default differs between models
MAX_TOKENS = 16_000  # per response, including thinking

MAX_ATTEMPTS = 3  # queries per question, counting refused and failed ones
# LIMIT caps rows, but one row can hold a huge ARRAY_AGG or STRING_AGG.
MAX_RESULT_CHARS = 60_000

# Seconds to wait for each BigQuery job. BigQuery's own limit is best effort, so
# it is only the backstop that stops a job after the agent has given up on it.
JOB_TIMEOUT = 30
JOB_TIMEOUT_BACKSTOP_MS = (JOB_TIMEOUT + 5) * 1_000
RETRY = bigquery.DEFAULT_RETRY.with_timeout(JOB_TIMEOUT)  # the default retries for 10 minutes

NO_ATTEMPTS_LEFT = (
    "No attempts are left. Say that the question could not be answered, and give no numbers."
)


# Missing permissions, outages and API errors: not the agent's fault. The Google
# client turns network errors into these too, once its retries have run out.
INFRASTRUCTURE_ERRORS = (anthropic.APIError, GoogleAPIError, GoogleAuthError)


class AgentError(Exception):
    """The agent could not finish, for a reason that is not an answer to the question."""


class QueryError(Exception):
    """A query failed in a way the model may be able to fix. The text is for the model."""


# ----------------------------------------------------------------- result

@dataclass(frozen=True)
class Attempt:
    """One query the model asked for."""

    sql: str
    problems: tuple[str, ...]  # from the validator; empty when it accepted the SQL
    error: str | None = None  # why an accepted query still failed


@dataclass(frozen=True)
class Decline:
    """The model declined the question."""

    category: str  # one of DECLINE_CATEGORIES
    reason: str  # in Swedish; also the answer


@dataclass(frozen=True)
class ModelCall:
    """One response from the model, whatever came of it."""

    input_tokens: int  # not counting the cached ones below
    output_tokens: int
    cache_write_tokens: int
    cache_read_tokens: int
    latency_seconds: float  # including the client's own retries
    cost_usd: float | None  # estimated; None when the model has no price


@dataclass(frozen=True)
class AgentResult:
    """Everything about one question. sql, rows and bytes_processed belong together."""

    question: str
    model: str
    attempts: tuple[Attempt, ...]
    sql: str | None  # the query that ran and gave the rows; None when none did
    rows: list[dict]
    bytes_processed: int | None
    declined: Decline | None
    answer: str
    numbers: tuple[NumberCheck, ...]  # every number in the answer, with its sources
    untraceable_numbers: tuple[str, ...]  # those without a source
    # Those found only in the descriptions; always empty when no query succeeded.
    description_only_numbers: tuple[str, ...]
    hedges: tuple[str, ...]  # words such as "cirka" in the answer
    calls: tuple[ModelCall, ...]
    latency_seconds: float  # for the whole question, including BigQuery
    cost_usd: float | None  # for all calls together; BigQuery is not included


# --------------------------------------------------------------- BigQuery

def _job_config(*, dry_run: bool) -> bigquery.QueryJobConfig:
    config = build_job_config()
    config.dry_run = dry_run
    config.job_timeout_ms = JOB_TIMEOUT_BACKSTOP_MS
    return config


def _start(client: bigquery.Client, sql: str, *, dry_run: bool) -> bigquery.QueryJob:
    # job_retry=None: a job that failed is not started again behind our back.
    return client.query(
        sql, job_config=_job_config(dry_run=dry_run), timeout=JOB_TIMEOUT, retry=RETRY,
        job_retry=None,
    )


def check_dry_run(job: bigquery.QueryJob) -> None:
    """Check what BigQuery itself says the query does, in case sqlglot read it differently."""
    tables = {f"{t.project}.{t.dataset_id}.{t.table_id}" for t in job.referenced_tables}
    if job.statement_type != "SELECT" or tables != {TABLE_ID}:
        raise QueryError(f"The query must be a SELECT that reads only `{TABLE_ID}`.")
    if job.total_bytes_processed > MAX_BYTES_BILLED:
        raise QueryError(
            f"The query would read {job.total_bytes_processed:,} bytes; "
            f"the limit is {MAX_BYTES_BILLED:,}. Read fewer columns."
        )


def run_sql(client: bigquery.Client, sql: str) -> tuple[list[dict], int]:
    """Dry-run, check and run validated SQL; return its rows and the bytes processed.

    Raises QueryError for what the model may fix. Anything else, such as a
    missing permission or an outage, is not about the SQL and is left to fail.
    """
    try:
        check_dry_run(_start(client, sql, dry_run=True))
        job = _start(client, sql, dry_run=False)
        rows = [
            dict(row.items())
            for row in job.result(timeout=JOB_TIMEOUT, retry=RETRY, job_retry=None)
        ]
    except BadRequest as error:
        reason = error.errors[0]["message"] if error.errors else error.message
        raise QueryError(f"BigQuery refused the query: {reason}") from error
    except TimeoutError as error:
        raise QueryError(
            f"The query took longer than {JOB_TIMEOUT} seconds. Write a simpler one."
        ) from error
    if len(rows_as_json(rows)) > MAX_RESULT_CHARS:
        raise QueryError("The result is too large. Return fewer or shorter values.")
    return rows, job.total_bytes_processed


def rows_as_json(rows: list[dict]) -> str:
    """The rows as the model sees them. Dates and other types without a JSON form as text."""
    return json.dumps(rows, ensure_ascii=False, default=str)


# ----------------------------------------------------------------- Claude

def _record_call(model: str, usage, latency_seconds: float) -> ModelCall:
    tokens = {
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "cache_write_tokens": usage.cache_creation_input_tokens or 0,  # may be None
        "cache_read_tokens": usage.cache_read_input_tokens or 0,
    }
    return ModelCall(
        **tokens, latency_seconds=latency_seconds, cost_usd=cost_usd(model, **tokens)
    )


def total_cost(calls: Iterable[ModelCall]) -> float | None:
    """The cost of all calls; None when any of them has an unknown cost."""
    costs = [call.cost_usd for call in calls]
    return None if None in costs else sum(costs)


def _ask(
    claude: anthropic.Anthropic,
    model: str,
    messages: list,
    calls: list[ModelCall],
    *,
    may_call: bool,
):
    """One response from the model, recorded in calls. may_call: may it query or decline?"""
    start = time.perf_counter()
    response = claude.messages.create(
        model=model,
        max_tokens=MAX_TOKENS,
        system=build_system_prompt(),
        tools=[TOOL, DECLINE_TOOL],
        tool_choice=(
            {"type": "auto", "disable_parallel_tool_use": True} if may_call else {"type": "none"}
        ),
        output_config={"effort": EFFORT},
        messages=list(messages),
    )
    # Before the check below: a response that is cut off costs money too.
    calls.append(_record_call(model, response.usage, time.perf_counter() - start))
    if response.stop_reason not in ("end_turn", "tool_use"):
        raise AgentError(f"The model stopped early: {response.stop_reason}")
    return response


def _read_decline(call) -> Decline:
    """The decline the model asked for. Checked, because the category is counted later."""
    category, reason = call.input["category"], call.input["reason"].strip()
    if category not in DECLINE_CATEGORIES:
        raise AgentError(f"The model declined with an unknown category: {category}")
    if not reason:
        raise AgentError("The model declined without a reason")
    return Decline(category, reason)


def answer_question(
    question: str,
    claude: anthropic.Anthropic,
    client: bigquery.Client,
    model: str = DEFAULT_MODEL,
    calls: list[ModelCall] | None = None,
) -> AgentResult:
    """Let the model query until one query succeeds or it declines, then check its answer.

    Pass an empty list as calls to keep the calls that were made before an error.
    """
    start = time.perf_counter()
    calls = [] if calls is None else calls
    messages = [{"role": "user", "content": question}]
    attempts: list[Attempt] = []
    sql, rows, bytes_processed = None, [], None
    declined = None

    while True:
        may_call = sql is None and len(attempts) < MAX_ATTEMPTS
        response = _ask(claude, model, messages, calls, may_call=may_call)
        call = next((block for block in response.content if block.type == "tool_use"), None)
        if call is None or not may_call:
            break
        if call.name == DECLINE_NAME:
            declined = _read_decline(call)
            break

        candidate = call.input["sql"]
        problems, error = tuple(sql_problems(candidate)), None
        if not problems:
            try:
                rows, bytes_processed = run_sql(client, candidate)
                sql = candidate
            except QueryError as failure:
                error = str(failure)
        attempts.append(Attempt(candidate, problems, error))

        if sql is not None:
            content = rows_as_json(rows)
        else:
            content = "\n".join(problems) or error
            if len(attempts) == MAX_ATTEMPTS:
                content += f"\n{NO_ATTEMPTS_LEFT}"
        # Only ever append: the model's thinking is tied to the history before it.
        messages += [
            {"role": "assistant", "content": response.content},
            {"role": "user", "content": [{
                "type": "tool_result",
                "tool_use_id": call.id,
                "content": content,
                "is_error": sql is None,
            }]},
        ]

    if declined is not None:
        answer = declined.reason
    else:
        answer = "".join(block.text for block in response.content if block.type == "text").strip()
    if not answer:
        raise AgentError("The model gave no answer text")

    numbers = check_numbers(answer, question, rows, sql)
    return AgentResult(
        question=question,
        model=model,
        attempts=tuple(attempts),
        sql=sql,
        rows=rows,
        bytes_processed=bytes_processed,
        declined=declined,
        answer=answer,
        numbers=numbers,
        untraceable_numbers=tuple(n.text for n in numbers if not n.sources),
        description_only_numbers=tuple(
            n.text for n in numbers if sql is not None and n.sources == (DESCRIPTIONS,)
        ),
        hedges=find_hedges(answer),
        calls=tuple(calls),
        latency_seconds=time.perf_counter() - start,
        cost_usd=total_cost(calls),
    )


# ------------------------------------------------------------------- main

def render_warnings(result: AgentResult) -> list[str]:
    """What the reader should know about the answer. Split by ";", as numbers may hold commas."""
    lines = []
    if result.untraceable_numbers:
        lines.append(
            f"WARNING: Numbers without a known source: {'; '.join(result.untraceable_numbers)}"
        )
    if result.hedges:
        lines.append(f"WARNING: Vague words, so numbers may be inexact: {'; '.join(result.hedges)}")
    if result.description_only_numbers:
        lines.append(
            "Only found in the table description, not in the result: "
            f"{'; '.join(result.description_only_numbers)}"
        )
    return lines


def render_usage(result: AgentResult) -> str:
    """Tokens, time and cost in one line. Input includes cached tokens."""
    tokens_in = sum(
        c.input_tokens + c.cache_write_tokens + c.cache_read_tokens for c in result.calls
    )
    tokens_out = sum(c.output_tokens for c in result.calls)
    cost = "unknown" if result.cost_usd is None else f"${result.cost_usd:.4f}"
    return (
        f"Model calls: {len(result.calls)}, tokens: {tokens_in:,} in and {tokens_out:,} out, "
        f"time: {result.latency_seconds:.1f} s, estimated cost: {cost}"
    )


def render_result(result: AgentResult) -> str:
    """The answer with the SQL and rows behind it, taken from the run and not from the model."""
    lines = [result.answer, *render_warnings(result), ""]
    if result.declined is not None:
        lines.append(f"Declined: {result.declined.category}")
    if result.sql is None:
        lines.append("SQL: no query was run successfully.")
    else:
        lines += ["SQL:", result.sql.strip(), "", f"Rows ({len(result.rows)}):"]
        lines += [rows_as_json([row])[1:-1] for row in result.rows]
        lines += ["", f"Bytes processed: {result.bytes_processed:,}"]
    for number, attempt in enumerate(result.attempts, start=1):
        if reasons := [*attempt.problems, *([attempt.error] if attempt.error else [])]:
            lines += ["", f"Attempt {number} failed: {' '.join(reasons)}", attempt.sql.strip()]
    lines += ["", render_usage(result)]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Answer a question about the listings.")
    parser.add_argument("question", help="The question, in Swedish")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="default: %(default)s")
    args = parser.parse_args(argv)

    # Checked here because the SDK would otherwise look for other credentials.
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise SystemExit("ANTHROPIC_API_KEY is not set. Put it in .env and use --env-file .env.")

    try:
        result = answer_question(args.question, anthropic.Anthropic(), make_client(), args.model)
    except anthropic.AuthenticationError:
        raise SystemExit("Claude refused the API key. Check ANTHROPIC_API_KEY.") from None
    except (AgentError, *INFRASTRUCTURE_ERRORS) as error:
        raise SystemExit(f"No answer. {type(error).__name__}: {error}") from error
    print(render_result(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
