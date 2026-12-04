variable "name" {
  description = "Prefix for every resource created here."
  type        = string
  default     = "repository-knowledge-platform"
}

variable "region" {
  type    = string
  default = "us-east-1"
}

variable "profile" {
  description = "AWS CLI profile to deploy with."
  type        = string
}

variable "cloudfront_distribution_ids" {
  description = "The existing distributions of the sites that embed the widget. Only they may invoke the function."
  type        = list(string)

  validation {
    condition     = length(var.cloudfront_distribution_ids) > 0
    error_message = "List at least one distribution."
  }
}

variable "base_path" {
  description = "Path prefix the distribution routes to the function."
  type        = string
  default     = "/assistant"
}

variable "provider_name" {
  description = "Model provider: \"anthropic\" for real answers, \"mock\" to test the plumbing without a key."
  type        = string
  default     = "anthropic"

  validation {
    condition     = contains(["anthropic", "mock"], var.provider_name)
    error_message = "provider_name must be anthropic or mock."
  }
}

variable "model" {
  type    = string
  default = "haiku"
}

variable "max_concurrency" {
  description = "Reserved concurrency of the function: at most this many questions are answered at once."
  type        = number
  default     = 5
}
