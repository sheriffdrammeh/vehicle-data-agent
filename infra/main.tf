# --- APIs -------------------------------------------------------------------
# Kept enabled on destroy: other tools in the project may rely on them.
# disable_on_destroy = false and deletion_policy = "ABANDON" both say so,
# whichever of the two the provider gives precedence.

# Needed to create and manage service accounts.
resource "google_project_service" "iam" {
  project            = var.project_id
  service            = "iam.googleapis.com"
  disable_on_destroy = false
  deletion_policy    = "ABANDON"
}

# Needed to mint short-lived tokens when impersonating the service account.
resource "google_project_service" "iamcredentials" {
  project            = var.project_id
  service            = "iamcredentials.googleapis.com"
  disable_on_destroy = false
  deletion_policy    = "ABANDON"
}

# --- BigQuery dataset ------------------------------------------------------
# No access blocks here: dataset access is granted only through
# google_bigquery_dataset_iam_member below, and the two would conflict.

resource "google_bigquery_dataset" "vehicles" {
  project     = var.project_id
  dataset_id  = "vehicles"
  location    = var.location
  description = "Cleaned Craigslist used-vehicle listings, loaded from Parquet for the data agent. EU data residency."

  # Never drop tables with the dataset; destroy fails if tables still exist.
  delete_contents_on_destroy = false
}

# --- Service account for the data agent -----------------------------------
# No google_service_account_key anywhere: access is by impersonation only.

resource "google_service_account" "data_agent_reader" {
  project      = var.project_id
  account_id   = "data-agent-reader"
  display_name = "Data agent (read-only)"
  description  = "Read-only BigQuery access for the vehicle data agent. Used by impersonation; no keys."

  depends_on = [
    google_project_service.iam,
    google_project_service.iamcredentials,
  ]
}

# --- IAM (additive members only, never bindings or policies) ---------------

# Read tables in the vehicles dataset only, not in the rest of the project.
resource "google_bigquery_dataset_iam_member" "agent_data_viewer" {
  project    = var.project_id
  dataset_id = google_bigquery_dataset.vehicles.dataset_id
  role       = "roles/bigquery.dataViewer"
  member     = google_service_account.data_agent_reader.member
}

# Run query jobs. jobUser cannot be granted below project level.
resource "google_project_iam_member" "agent_job_user" {
  project = var.project_id
  role    = "roles/bigquery.jobUser"
  member  = google_service_account.data_agent_reader.member
}

# Let my user impersonate this one service account, and no other.
resource "google_service_account_iam_member" "user_token_creator" {
  service_account_id = google_service_account.data_agent_reader.name
  role               = "roles/iam.serviceAccountTokenCreator"
  member             = "user:${var.user_email}"
}
