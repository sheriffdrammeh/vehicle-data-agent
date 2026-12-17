terraform {
  # Any Terraform 1.x from 1.9 on; no 2.x without a deliberate upgrade.
  required_version = "~> 1.9"

  required_providers {
    google = {
      source = "hashicorp/google"
      # Pinned to major version 8; the exact version is fixed in .terraform.lock.hcl.
      version = "~> 8.0"
    }
  }
}

# Credentials come from Application Default Credentials
# (gcloud auth application-default login). No key files.
provider "google" {
  project = var.project_id
}
