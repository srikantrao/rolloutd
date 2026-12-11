variable "project_id" {
  description = "GCP project ID for rolloutd benchmark infrastructure"
  type        = string
}

variable "region" {
  description = "GCP region"
  type        = string
  default     = "us-central1"
}

variable "zone" {
  description = "GCP zone with A100 80GB capacity"
  type        = string
  default     = "us-central1-a"
}

variable "machine_type" {
  description = "Primary 2x A100 80GB machine type"
  type        = string
  default     = "a2-ultragpu-2g"
}

variable "use_spot" {
  description = "Provision VM as Spot to cut benchmark spend by ~65%"
  type        = bool
  default     = true
}
