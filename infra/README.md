# infra

Terraform for the BigQuery setup of the vehicle data agent, built for least privilege.
The agent gets read access to one dataset and the right to run queries. Nothing more.
It never uses a service account key: access is by impersonation only.

## What it creates

| Resource | Why |
|---|---|
| `iam.googleapis.com` (API) | Needed to create the service account. It was off in this project, so the service account depends on it. |
| `iamcredentials.googleapis.com` (API) | Needed to mint the short-lived tokens that impersonation uses. |
| Dataset `vehicles` in `EU` | Holds the cleaned listings. The `EU` location keeps the data in the EU. |
| Service account `data-agent-reader` | The identity the agent runs as. It has no keys. |

Both APIs have `disable_on_destroy = false`, so `terraform destroy` never turns them off for the rest of the project.
They also set `deletion_policy = "ABANDON"`, so both settings say the same thing whichever takes precedence; the dataset and service account keep the default `DELETE` so the setup can be torn down.

## Permissions

All grants use `*_iam_member`, which is additive. No `*_iam_binding` or `*_iam_policy` is used, so no existing bindings are overwritten.

| Role | Granted to | On | Why |
|---|---|---|---|
| `roles/bigquery.dataViewer` | data-agent-reader | the `vehicles` dataset only | Read table data and metadata in this dataset, and nowhere else in the project. |
| `roles/bigquery.jobUser` | data-agent-reader | the project | A query runs as a job, and jobs are created at project level. This is the narrowest scope the role supports. On its own it reads no data. |
| `roles/iam.serviceAccountTokenCreator` | your user (`user_email`) | data-agent-reader only | Lets you impersonate this one service account locally without a key. It gives you nothing on other service accounts. |

The tests that check these grants by running as the agent are in [docs/agent-permissions.md](../docs/agent-permissions.md). They include each command and its result.

## Usage

Prerequisites: Terraform 1.9 or later, and Application Default Credentials for your own user:

```sh
gcloud auth application-default login
```

Plan:

```sh
cd infra
cp terraform.tfvars.example terraform.tfvars   # set user_email; the file is gitignored
terraform init
terraform plan
```

Review the plan and run `terraform apply` yourself. State (`terraform.tfstate`), saved plans (`*.tfplan`) and `terraform.tfvars` are gitignored. Commit `.terraform.lock.hcl`.

## Impersonating the agent locally

```sh
SA=$(terraform output -raw service_account_email)

# One command (bq has no impersonation flag, so set it in the environment):
CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT="$SA" bq query --use_legacy_sql=false --maximum_bytes_billed=100000000 '...'

# Python client libraries (ADC):
gcloud auth application-default login --impersonate-service-account="$SA"
```

Notes:
- The bq command prints the warning "This command is using service account impersonation". That warning confirms it ran as the agent. If you don't see it, the command ran as your own user.
- New IAM grants can take a few minutes to take effect.
- With impersonated ADC, Terraform also runs as the service account, which lacks the rights to manage this setup. Run `gcloud auth application-default login` again without the flag before the next `terraform plan`.
