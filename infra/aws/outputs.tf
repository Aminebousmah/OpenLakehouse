output "buckets" {
  description = "Bronze, warehouse and Athena results."
  value       = local.buckets
}

output "spark_conf" {
  description = "Spark settings that point the jobs of spark_jobs/ to the Glue catalogue."
  value = {
    "spark.sql.extensions"             = "org.apache.iceberg.spark.extensions.IcebergSparkSessionExtensions"
    "spark.sql.catalog.lake"           = "org.apache.iceberg.spark.SparkCatalog"
    "spark.sql.catalog.lake.type"      = "glue"
    "spark.sql.catalog.lake.warehouse" = "s3://${local.buckets.warehouse}"
    "spark.sql.catalog.lake.io-impl"   = "org.apache.iceberg.aws.s3.S3FileIO"
    "spark.jars"                       = "/usr/share/aws/iceberg/lib/iceberg-spark3-runtime.jar"
  }
}

output "emr_application_id" {
  description = "EMR Serverless application that runs the jobs."
  value       = aws_emrserverless_application.spark.id
}
