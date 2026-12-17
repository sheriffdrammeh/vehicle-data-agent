output "service_account_email" {
  description = "Email of the data agent's service account; pass it to --impersonate-service-account."
  value       = google_service_account.data_agent_reader.email
}

output "dataset_id" {
  description = "BigQuery dataset id (without the project prefix)."
  value       = google_bigquery_dataset.vehicles.dataset_id
}
