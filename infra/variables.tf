variable "project_id" {
  description = "GCP project that holds the dataset and the service account."
  type        = string
  default     = "vehicle-data-agent"
}

variable "location" {
  description = "BigQuery dataset location. EU keeps the data in the EU. Changing it replaces the dataset."
  type        = string
  default     = "EU"
}

variable "user_email" {
  description = "Google account that may impersonate the data agent's service account. Set it in terraform.tfvars (gitignored)."
  type        = string

  validation {
    condition     = can(regex("^[^@\\s]+@[^@\\s]+\\.[^@\\s]+$", var.user_email))
    error_message = "user_email must be an email address, such as you@example.com."
  }
}
