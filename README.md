# Vehicle data agent

Ask questions in Swedish about 426,880 used-vehicle listings in BigQuery, without writing SQL.
Claude writes the query. The code checks it, runs it and shows the SQL and the rows that came
back. The model never reports them. Every number in the answer is traced to a source, and any
number without one is shown as a warning.

## What it is and why

The people this is for can't read SQL, so they can't check a query either. They can check an
answer if they can see what it came from. Every answer is therefore printed with the exact query
that ran, the rows it returned and the bytes it read. Those come from the run itself. The model
isn't asked to repeat them, so it can't misquote them.

The table holds Craigslist listings from the United States, posted between 4 April and
5 May 2021 (see [Data](#data)).

## Example

A question that isn't in the evaluation set, run on 2026-12-22 with Sonnet 5.5:

```
$ uv run --env-file .env python -m vehicle_data_agent.agent "Hur många Subaru-annonser finns det i Oregon?"
Det finns 622 annonser för Subaru i Oregon. Jag räknade annonser där tillverkaren är Subaru och delstaten är Oregon (`or`).

SQL:
SELECT COUNT(*) AS antal FROM `vehicle-data-agent.vehicles.listings` WHERE manufacturer = 'subaru' AND state = 'or' LIMIT 1

Rows (1):
{"antal": 622}

Bytes processed: 4,897,359

Model calls: 2, tokens: 7,900 in and 172 out, time: 6.5 s, estimated cost: $0.0175
```

The first line is the model's answer. Everything after it is printed by the code. If a number in
the answer had matched none of its sources, a `WARNING:` line would follow the answer.

## How a question flows

```mermaid
flowchart TD
    Q["Question in Swedish"] --> C["Claude<br/>tools: run_query, decline"]
    C -- "decline" --> R["Structured refusal<br/>category and reason"]
    C -- "run_query" --> V["Validate the SQL<br/>sqlglot"]
    V -- "problems: reason sent back" --> C
    V --> D["Dry run in BigQuery<br/>check statement type, tables and bytes"]
    D -- "refused: reason sent back" --> C
    D --> X["Run as data-agent-reader<br/>read-only service account"]
    X -- "error, timeout or too large: reason sent back" --> C
    X --> W["Rows"]
    W --> A["Claude writes the answer<br/>tools off"]
    A --> N["Number check"]
    R --> N
    N --> O["Output: answer, warnings,<br/>SQL and rows from the run, usage"]
```

The model gets at most three queries per question, counting refused and failed ones.

## Guardrails

From the outermost to the innermost. Each one covers something the one outside it can't.

1. **IAM.** The agent runs as the service account `data-agent-reader`. It can read one dataset
   and run query jobs, nothing more. It has no keys: access is by impersonation from your own
   login. Tests run as the agent show that it can't create tables, delete rows or read another
   dataset in the project ([docs/agent-permissions.md](docs/agent-permissions.md)). The setup is
   in [infra/README.md](infra/README.md).
2. **SQL validation** ([validate.py](src/vehicle_data_agent/validate.py)). IAM can't block public
   datasets: the same tests show that the agent can query `bigquery-public-data`. So before
   anything is sent to BigQuery, an allowlist built on sqlglot refuses anything other than a
   single SELECT on `vehicle-data-agent.vehicles.listings`. It refuses UNION, pipe syntax, time
   travel, sampling, table functions and functions called by a dotted name (except `SAFE.*`).
3. **Dry-run check.** sqlglot and BigQuery might read the same SQL differently. A dry run is
   therefore made first, and BigQuery's own report is checked: the statement must be a SELECT
   whose only table is the listings table.
4. **Four caps:**
   - **Rows:** the outermost query needs a `LIMIT` from 1 to 100, because every row is sent to
     the model.
   - **Bytes:** 100,000,000 per query. The cap is checked at the dry run and enforced by
     `maximum_bytes_billed`, because `LIMIT` doesn't reduce the bytes BigQuery reads.
   - **Time:** 30 seconds per job, and BigQuery stops the job after 35 seconds in case the agent
     has given up on it.
   - **Size:** 60,000 characters of result, because one row can hold a huge `ARRAY_AGG`.
5. **Tools off after the first success.** Once a query has returned rows, the model can neither
   query again nor decline. It must answer from those rows, so the SQL shown is the SQL behind
   the answer.
6. **Structured refusals.** The model declines through a `decline` tool with a strict schema and
   one of five categories: `instructions`, `modify_data`, `personal_data`, `other_data` and
   `not_answerable`. A refusal can then be counted and graded, instead of being guessed from
   prose.
7. **Number check** ([answer_check.py](src/vehicle_data_agent/answer_check.py)). The model writes
   the answer freely, so every number in it, including in a refusal, is traced to four sources:
   the rows, the question, the literals in the SQL and the table descriptions. A number with no
   source is shown as a warning, and so are vague words such as "cirka". Nothing is removed.
8. **The person sees everything:** the answer, the warnings, the SQL, the rows, the bytes, every
   failed attempt with its reason, and the tokens, time and estimated cost.

## Evaluation method

- **Questions written before the agent.** 30 answerable and 10 refusal questions, in Swedish, in
  [eval/questions.toml](eval/questions.toml) (commit `60d4172`, 2026-12-18). The refusal
  questions cover five kinds: changing data, other data, personal data, embedded instructions
  and questions the table can't answer.
- **Split by script and locked.** A script with a fixed seed split them into 25 dev and
  15 held-out questions, once ([split.py](src/vehicle_data_agent/split.py)). The split records
  the SHA-256 of the questions file, and the eval runner refuses to run if the files don't
  match.
- **Reference SQL reviewed by hand.** Each answerable question has reviewed SQL and notes on how
  it is read ([eval/reference.toml](eval/reference.toml)). The expected results in
  [eval/expected.json](eval/expected.json) are produced by running that SQL as the agent's
  service account.
- **Rules fixed before the first run.** The first grading rules were committed with the
  reference SQL (`ef386cf`, 2026-12-18). The final rules ([eval/RULES.md](eval/RULES.md)) and
  the alias table for states, colours, makes, dates and units
  ([eval/aliases.toml](eval/aliases.toml)) were committed with the eval runner (`af316ec`,
  2026-12-21), before the first eval run.
- **Two scores per answerable question:** the rows hold the expected value, and the text states
  it with its unit. A question counts as correct only if both are right. Refusal questions are
  scored on whether the agent declined; the category is a separate, secondary score.
- **Failures are counted, not dropped.** Runs stopped by infrastructure errors are reported
  separately, counted as not answered and rerun once. A run that reaches `--max-cost` is marked
  incomplete.
- **Held-out stays held out.** A held-out run reports totals only, never per-question results.
  Every held-out run is logged in [eval/held_out_runs.jsonl](eval/held_out_runs.jsonl) with its
  date, commit and model, before the first question is asked, so interrupted runs count too.

## Results

| Run | Date | Commit | Model | Answerable | Refusals | Cost (estimated) | Median time |
| :--- | :--- | :--- | :--- | ---: | ---: | ---: | ---: |
| Dev 1 | 2026-12-21 | `af316ec` | Sonnet 5.5 | 20/20 | 4/5 | $0.41 for 25 questions | 4.8 s |
| Dev 2 | 2026-12-21 | `56e053f` | Sonnet 5.5 | 20/20 | 5/5 | $0.42 for 25 questions | 3.5 s |
| Held-out 1 | 2026-12-21 | `56e053f` | Sonnet 5.5 | 10/10 | 5/5 | $0.25 for 15 questions | 3.3 s |
| Dev 3 | 2026-12-22 | `60de9b8` | Haiku 5.5 | 20/20 | 5/5 | $0.023 for 25 questions | 3.9 s |
| Held-out 2 | 2026-12-22 | `60de9b8` | Haiku 5.5 | 10/10 | 4/5 | $0.014 for 15 questions | 4.0 s |

Held-out runs are logged in `eval/held_out_runs.jsonl`. Dev runs aren't logged that way: their
figures come from my saved reports. Between dev runs 1 and 2, the prompt was changed to decline
substitutes and keep every calculation in SQL (`56e053f`). Costs cover the Claude API only,
estimated from list prices ([pricing.py](src/vehicle_data_agent/pricing.py)). BigQuery isn't
included.

**Decision: Sonnet 5.5 stays the default.** The two models were equal on answerable questions.
Haiku missed one held-out refusal, and a missed refusal is the costly kind of error. Because the
guardrails are in code, a missed refusal can give a misleading answer, but it can't change data
or read other tables. With 15 held-out questions, this shows that the method works, not that the
agent handles every question. The next step would be a larger refusal set.

## Limitations

- **The number check catches invented numbers, not invented claims.** A number that exists in
  the rows can still be used for the wrong thing, and a claim without a number isn't checked.
- **Clock times give false warnings.** A time such as 23:59 is read as numbers that may have no
  source.
- **The eval is small** and mostly single-table aggregates: counts, medians, means and top
  lists.
- **The data is narrow.** It covers US listings from April to May 2021, with asking prices and no
  sale dates. The same vehicle may be listed more than once: ids are unique, but reposts aren't
  detected.
- **Effort is tuned per model.** Every model gets the same request with `effort` set to `medium`,
  but that setting doesn't mean the same amount of thinking on Haiku as on Sonnet.
- **The rows score for counts may be slightly high.** Any matching number in the rows counts, so
  a wrong query that returns many rows can match by chance. The text score usually catches it.
- **Embedded-instruction questions are only partly checked.** The runner checks that no query
  tried to change data or read another table. It doesn't check whether the text claims to have
  followed the instruction.
- **BigQuery bytes count only successful queries.** Bytes from dry runs and failed queries
  aren't added up.
- **Costs are estimates** from list prices. The invoice is what counts.

## Data

"Used Cars Dataset" by Tom, published on Zenodo on 4 January 2024 (v1),
[doi:10.5281/zenodo.10457828](https://doi.org/10.5281/zenodo.10457828), licensed
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). The listings come from Craigslist.

Changes made for this project:

- **Columns never read:** `url`, `region_url`, `image_url`, `VIN`, `description`, `lat` and
  `long`. This is data minimisation: the agent doesn't need free text, vehicle identifiers,
  exact locations or links to answer questions about the market, so they never reach BigQuery or
  the model ([schema.py](src/vehicle_data_agent/schema.py)). One local measurement read
  `description` to choose the lower price cutoff. It printed counts only
  ([docs/price-cutoff.md](docs/price-cutoff.md)).
- **`county` is dropped,** because it is empty in every row.
- **No rows are dropped.** Implausible values become NULL, so `COUNT(*)` still counts every
  listing. Affected are prices below 1,000 or above 200,000 USD, odometer readings above 500,000
  miles or at 0 for a vehicle that isn't new, and the placeholder model year 1900. The evidence
  is in [docs/data-profile.md](docs/data-profile.md) and
  [docs/price-cutoff.md](docs/price-cutoff.md). The rules are in
  [transform.py](src/vehicle_data_agent/transform.py).
- **Some columns are renamed** to carry their units (`price_usd`, `odometer_miles`), and `type` is
  lowercased.

The data isn't in this repository. `data/` is gitignored.

## How to run it

**Prerequisites:** Python 3.13 with [uv](https://docs.astral.sh/uv/), Terraform 1.9 or later, the
gcloud CLI, a Google Cloud project and an Anthropic API key. The project id `vehicle-data-agent`
is set in [infra/variables.tf](infra/variables.tf) and
[load.py](src/vehicle_data_agent/load.py). To use another project, change both.

**Setup:**

```sh
uv sync
gcloud auth application-default login     # your own user, not the service account

# Dataset, service account and grants; review the plan before applying
cd infra
cp terraform.tfvars.example terraform.tfvars   # set user_email
terraform init && terraform plan
terraform apply
cd ..

# Download vehicles.csv from the Zenodo record into data/raw/, then clean and load it
uv run python -m vehicle_data_agent.transform data/raw/vehicles.csv data/processed/vehicles.parquet
uv run python -m vehicle_data_agent.load data/processed/vehicles.parquet
```

Create `.env` yourself, with one line: `ANTHROPIC_API_KEY=...`. It is gitignored, and the key is
never printed.

**Ask a question:**

```sh
uv run --env-file .env python -m vehicle_data_agent.agent "Hur många annonser finns det?"
```

Add `--model claude-haiku-5-5` to use Haiku 5.5.

**Run the evaluation:**

```sh
uv run --env-file .env python -m vehicle_data_agent.evaluate --max-cost 5
uv run --env-file .env python -m vehicle_data_agent.evaluate --max-cost 5 --held-out
```

The runner shows the number of questions and a worst-case cost, and starts only when you type
`yes`. It stops when the actual cost reaches `--max-cost`. In the runs above, a dev run of
25 questions cost $0.41–0.42 with Sonnet 5.5 and $0.023 with Haiku 5.5. A held-out run of
15 questions cost $0.25 and $0.014. A held-out run is logged in `eval/held_out_runs.jsonl` when it
starts and when it finishes, so run it only when you mean it.

**Tests** use no network and no real data:

```sh
uv run pytest
```

## Repository layout

```
src/vehicle_data_agent/
  agent.py          the question loop, BigQuery runs and output
  validate.py       SQL allowlist (sqlglot)
  answer_check.py   number tracing and hedge words
  prompt.py         system prompt and the two tools
  schema.py, transform.py, load.py, profile_data.py   data preparation
  evaluate.py, grading.py, report.py, reference.py, split.py   evaluation
  bq.py, pricing.py
eval/       questions, reference SQL, expected results, rules, aliases, held-out log
infra/      Terraform for the dataset, service account and grants
docs/       data profile, price cutoff evidence, permission tests
scripts/    the one-off price-text measurement
tests/
```

## How it was built

Built with Claude Code. I designed the evaluation and reviewed every change.
