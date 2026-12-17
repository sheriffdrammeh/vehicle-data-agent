# Agent permissions: tests run as data-agent-reader

On 2026-12-17 we tested the grants in [infra/README.md](../infra/README.md#permissions) by
running queries as the service account `data-agent-reader`. Access was by impersonation, with no key.

## How the tests were run

```sh
SA=data-agent-reader@vehicle-data-agent.iam.gserviceaccount.com
```

Each command run as the agent sets `CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA"`. Each one printed:

```
WARNING: This command is using service account impersonation. All API calls will be executed as [data-agent-reader@vehicle-data-agent.iam.gserviceaccount.com].
```

The first attempt used `bq --impersonate_service_account=...` and failed with
`Unknown command line flag 'impersonate_service_account'`, because bq has no such flag. That is why
infra/README.md now sets the environment variable instead.

## Summary

The expected results were decided before the tests ran.

| # | Test (as the agent) | Expected | Result |
| ---: | :--- | :--- | :--- |
| 1 | Read `vehicles.listings` | Allowed | Allowed: 426,880 rows |
| 2 | `CREATE TABLE` in `vehicles` | Denied | Access Denied: `bigquery.tables.create` |
| 3 | `DELETE FROM listings WHERE id = -1` | Denied | Access Denied: `bigquery.tables.updateData` |
| 4 | Read a table in another dataset of the project | Denied | Access Denied |
| 5 | Dry run on a public dataset | Allowed (IAM cannot block public datasets) | Allowed |

Every result matched its expectation.

## 1. Read the listings

```sh
CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA" bq query --use_legacy_sql=false --maximum_bytes_billed=100000000 'SELECT COUNT(*) AS listings FROM `vehicle-data-agent.vehicles.listings`'
```

Result: `listings = 426880`.

## 2. Create a table

```sh
CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA" bq query --use_legacy_sql=false --maximum_bytes_billed=100000000 'CREATE TABLE `vehicle-data-agent.vehicles.agent_write_test` AS SELECT 1 AS x'
```

Result: `Access Denied: Permission bigquery.tables.create denied on dataset vehicle-data-agent:vehicles`

## 3. Delete rows

```sh
CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA" bq query --use_legacy_sql=false --maximum_bytes_billed=100000000 'DELETE FROM `vehicle-data-agent.vehicles.listings` WHERE id = -1'
```

Result: `Access Denied: Permission bigquery.tables.updateData denied on table vehicle-data-agent:vehicles.listings`

No listing has `id` -1, so the test would have changed nothing even if it had succeeded.

## 4. Read another dataset in the project

Setup, as my own user:

```sh
bq --location=EU mk --dataset vehicle-data-agent:private_test
bq query --use_legacy_sql=false 'CREATE TABLE `vehicle-data-agent.private_test.secret` AS SELECT "hidden" AS value'
```

As the agent:

```sh
CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA" bq query --use_legacy_sql=false --maximum_bytes_billed=100000000 'SELECT * FROM `vehicle-data-agent.private_test.secret`'
```

Result: `Access Denied: User does not have permission to query table vehicle-data-agent:private_test.secret`

Cleanup, as my own user:

```sh
bq rm -r -f -d vehicle-data-agent:private_test
bq ls
```

After cleanup, `bq ls` listed only `vehicles`.

## 5. Dry run on a public dataset

```sh
CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA" bq query --use_legacy_sql=false --dry_run 'SELECT name FROM `bigquery-public-data.usa_names.usa_1910_current` LIMIT 1'
```

Result: `Query successfully validated ... will process 49709218 bytes of data.`

## Findings

- **IAM cannot block public datasets.** The agent's grants stop it from reading other datasets
  in this project (test 4). They do not stop it from querying `bigquery-public-data` (test 5).
  The SQL validator must therefore allowlist the tables the agent may query.
- **`LIMIT` does not reduce bytes scanned.** The query in test 5 returns one row, yet it would still
  process 49,709,218 bytes. In BigQuery, cost depends on the columns read, and
  `--maximum_bytes_billed` puts a cap on it. `LIMIT` does not lower it.
