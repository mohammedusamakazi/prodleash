# The demo shop's cloud: a database and its logs.
terraform {
  required_version = ">= 1.9"
  required_providers {
    aws = {
      source  = "hashicorp/aws"
      version = "~> 6.0"
    }
  }
  backend "s3" {} # where the state is kept comes from the ProdLeash target
}

provider "aws" {
  region = "us-east-1"
}

resource "aws_db_instance" "orders" {
  identifier                  = "orders"
  engine                      = "postgres"
  engine_version              = "17.2"
  instance_class              = "db.t3.medium"
  allocated_storage           = 100
  username                    = "orders"
  manage_master_user_password = true
  backup_retention_period     = 14
  skip_final_snapshot         = true
  apply_immediately           = true
}

resource "aws_cloudwatch_log_group" "orders" {
  name              = "orders"
  retention_in_days = 90
}
