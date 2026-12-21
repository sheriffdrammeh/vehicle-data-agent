"""BigQuery access as the agent's read-only service account.

Shared by reference (expected results) and the agent, so both run queries with
the same identity, cost cap and cache setting. Knows nothing about eval/.
"""

from __future__ import annotations

import google.auth
from google.auth import impersonated_credentials
from google.cloud import bigquery

from vehicle_data_agent.load import LOCATION, PROJECT_ID, SCOPES, check_user_credentials

AGENT_SERVICE_ACCOUNT = f"data-agent-reader@{PROJECT_ID}.iam.gserviceaccount.com"
MAX_BYTES_BILLED = 100_000_000  # per query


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
