variable "region" {
  description = "AWS region. Paris by default."
  type        = string
  default     = "eu-west-3"
}

variable "max_scanned_gib" {
  description = "Athena refuses a query that would read more than this."
  type        = number
  default     = 20
}

variable "monthly_budget_usd" {
  description = "Budget that triggers the alert at 80 %."
  type        = number
  default     = 50
}

variable "alert_email" {
  description = "Address that receives the budget alert. No alert when null."
  type        = string
  default     = null
}
