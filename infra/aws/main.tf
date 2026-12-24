# The same lakehouse on AWS: S3 for MinIO, Glue for the REST catalogue, EMR Serverless for Spark,
# Athena for Trino. Tables stay Iceberg, so the jobs and the dbt models keep their logic.

terraform {
  required_version = ">= 1.6"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 5.80"
    }
  }
}

provider "aws" {
  region = var.region
  default_tags {
    tags = { project = "openlakehouse" }
  }
}

data "aws_caller_identity" "current" {}
data "aws_partition" "current" {}

locals {
  account = data.aws_caller_identity.current.account_id
  buckets = {
    bronze    = "openlakehouse-${local.account}-bronze"
    warehouse = "openlakehouse-${local.account}-warehouse"
    athena    = "openlakehouse-${local.account}-athena"
  }
  databases = ["silver", "staging", "gold", "ml"]
  glue_arn  = "arn:${data.aws_partition.current.partition}:glue:${var.region}:${local.account}"
}

# --- Storage ----------------------------------------------------------------

resource "aws_s3_bucket" "lake" {
  for_each = local.buckets
  bucket   = each.value
}

resource "aws_s3_bucket_public_access_block" "lake" {
  for_each                = aws_s3_bucket.lake
  bucket                  = each.value.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}

resource "aws_s3_bucket_server_side_encryption_configuration" "lake" {
  for_each = aws_s3_bucket.lake
  bucket   = each.value.id
  rule {
    apply_server_side_encryption_by_default {
      sse_algorithm = "AES256"
    }
  }
}

# Bronze is only read when a month is reloaded: cheaper storage after three months
resource "aws_s3_bucket_lifecycle_configuration" "bronze" {
  bucket = aws_s3_bucket.lake["bronze"].id
  rule {
    id     = "cold-bronze"
    status = "Enabled"
    filter {}
    transition {
      days          = 90
      storage_class = "STANDARD_IA"
    }
  }
}

resource "aws_s3_bucket_lifecycle_configuration" "athena" {
  bucket = aws_s3_bucket.lake["athena"].id
  rule {
    id     = "forget-query-results"
    status = "Enabled"
    filter {}
    expiration {
      days = 7
    }
  }
}

# --- Catalogue --------------------------------------------------------------

resource "aws_glue_catalog_database" "lake" {
  for_each     = toset(local.databases)
  name         = each.value
  location_uri = "s3://${aws_s3_bucket.lake["warehouse"].bucket}/${each.value}"
}

# --- Spark ------------------------------------------------------------------

resource "aws_emrserverless_application" "spark" {
  name          = "openlakehouse"
  release_label = "emr-7.5.0"
  type          = "spark"

  # Hard ceiling on what a runaway job can cost
  maximum_capacity {
    cpu    = "32 vCPU"
    memory = "128 GB"
  }

  auto_stop_configuration {
    enabled              = true
    idle_timeout_minutes = 5
  }
}

data "aws_iam_policy_document" "emr_trust" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["emr-serverless.amazonaws.com"]
    }
    condition {
      test     = "StringEquals"
      variable = "aws:SourceAccount"
      values   = [local.account]
    }
  }
}

resource "aws_iam_role" "spark" {
  name               = "openlakehouse-spark"
  assume_role_policy = data.aws_iam_policy_document.emr_trust.json
}

data "aws_iam_policy_document" "spark" {
  statement {
    sid       = "ReadBronze"
    actions   = ["s3:GetObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.lake["bronze"].arn, "${aws_s3_bucket.lake["bronze"].arn}/*"]
  }
  statement {
    sid       = "WriteWarehouse"
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject", "s3:ListBucket"]
    resources = [aws_s3_bucket.lake["warehouse"].arn, "${aws_s3_bucket.lake["warehouse"].arn}/*"]
  }
  statement {
    sid = "IcebergCatalogue"
    actions = [
      "glue:GetDatabase", "glue:GetDatabases", "glue:GetTable", "glue:GetTables",
      "glue:CreateTable", "glue:UpdateTable",
    ]
    resources = concat(
      ["${local.glue_arn}:catalog"],
      [for d in local.databases : "${local.glue_arn}:database/${d}"],
      [for d in local.databases : "${local.glue_arn}:table/${d}/*"],
    )
  }
}

resource "aws_iam_role_policy" "spark" {
  name   = "lake-access"
  role   = aws_iam_role.spark.id
  policy = data.aws_iam_policy_document.spark.json
}

# --- SQL --------------------------------------------------------------------

resource "aws_athena_workgroup" "analysts" {
  name = "openlakehouse"

  configuration {
    enforce_workgroup_configuration = true
    bytes_scanned_cutoff_per_query  = var.max_scanned_gib * 1024 * 1024 * 1024
    result_configuration {
      output_location = "s3://${aws_s3_bucket.lake["athena"].bucket}/results/"
      encryption_configuration {
        encryption_option = "SSE_S3"
      }
    }
  }
}

# The analyst rule of governance/roles/trino_rules.json: gold and ml in read only, nothing else
data "aws_iam_policy_document" "analyst" {
  statement {
    sid = "Query"
    actions = [
      "athena:StartQueryExecution", "athena:GetQueryExecution", "athena:GetQueryResults",
      "athena:StopQueryExecution", "athena:GetWorkGroup",
    ]
    resources = [aws_athena_workgroup.analysts.arn]
  }
  statement {
    sid     = "ReadGoldCatalogue"
    actions = ["glue:GetDatabase", "glue:GetTable", "glue:GetTables"]
    resources = concat(
      ["${local.glue_arn}:catalog"],
      [for d in ["gold", "ml"] : "${local.glue_arn}:database/${d}"],
      [for d in ["gold", "ml"] : "${local.glue_arn}:table/${d}/*"],
    )
  }
  statement {
    sid       = "ReadGoldFiles"
    actions   = ["s3:GetObject"]
    resources = [for d in ["gold", "ml"] : "${aws_s3_bucket.lake["warehouse"].arn}/${d}/*"]
  }
  statement {
    sid       = "ListWarehouse"
    actions   = ["s3:ListBucket", "s3:GetBucketLocation"]
    resources = [aws_s3_bucket.lake["warehouse"].arn, aws_s3_bucket.lake["athena"].arn]
  }
  statement {
    sid       = "QueryResults"
    actions   = ["s3:GetObject", "s3:PutObject"]
    resources = ["${aws_s3_bucket.lake["athena"].arn}/results/*"]
  }
}

resource "aws_iam_policy" "analyst" {
  name   = "openlakehouse-analyst"
  policy = data.aws_iam_policy_document.analyst.json
}

# --- Cost guard -------------------------------------------------------------

resource "aws_budgets_budget" "monthly" {
  count        = var.alert_email == null ? 0 : 1
  name         = "openlakehouse"
  budget_type  = "COST"
  limit_amount = tostring(var.monthly_budget_usd)
  limit_unit   = "USD"
  time_unit    = "MONTHLY"

  notification {
    comparison_operator        = "GREATER_THAN"
    threshold                  = 80
    threshold_type             = "PERCENTAGE"
    notification_type          = "FORECASTED"
    subscriber_email_addresses = [var.alert_email]
  }
}
