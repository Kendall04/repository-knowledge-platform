# The assistant's backend: one Lambda function, one DynamoDB table and one
# Parameter Store entry. Nothing here runs when nobody asks a question.
#
# The function is reachable only through the CloudFront distributions that the
# sites already have (see attach_cloudfront.py): its URL requires IAM
# authentication and only those distributions are allowed to sign requests.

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
  region  = var.region
  profile = var.profile

  default_tags {
    tags = {
      Project   = var.name
      ManagedBy = "terraform"
    }
  }
}

data "aws_caller_identity" "current" {}

locals {
  package               = "${path.module}/build/lambda.zip"
  viewer_address_header = "x-rkp-viewer-address"
  distribution_arns = {
    for id in var.cloudfront_distribution_ids :
    id => "arn:aws:cloudfront::${data.aws_caller_identity.current.account_id}:distribution/${id}"
  }
}

# --- State: daily budget, per-address rate limit, answer cache ---------------

resource "aws_dynamodb_table" "state" {
  name         = "${var.name}-state"
  billing_mode = "PAY_PER_REQUEST"
  hash_key     = "pk"

  attribute {
    name = "pk"
    type = "S"
  }

  ttl {
    attribute_name = "expires"
    enabled        = true
  }
}

# --- Model credential ---------------------------------------------------------

# Created with a placeholder. The real key is set by hand, outside Terraform,
# and Terraform never reads it back or overwrites it. While the placeholder is
# in place the API reports itself unavailable and the widget stays hidden.
resource "aws_ssm_parameter" "api_key" {
  name        = "/${var.name}/anthropic-api-key"
  description = "Anthropic API key for the repository assistant. Replace the placeholder by hand."
  type        = "SecureString"
  value       = "REPLACE_WITH_ANTHROPIC_API_KEY"

  lifecycle {
    ignore_changes = [value]
  }
}

# --- Function -----------------------------------------------------------------

resource "aws_cloudwatch_log_group" "api" {
  name              = "/aws/lambda/${var.name}-api"
  retention_in_days = 14
}

data "aws_iam_policy_document" "assume" {
  statement {
    actions = ["sts:AssumeRole"]
    principals {
      type        = "Service"
      identifiers = ["lambda.amazonaws.com"]
    }
  }
}

data "aws_iam_policy_document" "api" {
  statement {
    sid       = "Logs"
    actions   = ["logs:CreateLogStream", "logs:PutLogEvents"]
    resources = ["${aws_cloudwatch_log_group.api.arn}:*"]
  }
  statement {
    sid       = "State"
    actions   = ["dynamodb:GetItem", "dynamodb:PutItem", "dynamodb:UpdateItem"]
    resources = [aws_dynamodb_table.state.arn]
  }
  statement {
    sid       = "ReadApiKey"
    actions   = ["ssm:GetParameter"]
    resources = [aws_ssm_parameter.api_key.arn]
  }
}

resource "aws_iam_role" "api" {
  name               = "${var.name}-api"
  assume_role_policy = data.aws_iam_policy_document.assume.json
}

resource "aws_iam_role_policy" "api" {
  name   = "api"
  role   = aws_iam_role.api.id
  policy = data.aws_iam_policy_document.api.json
}

resource "aws_lambda_function" "api" {
  function_name    = "${var.name}-api"
  role             = aws_iam_role.api.arn
  runtime          = "python3.13"
  architectures    = ["arm64"]
  handler          = "rkp.lambda_handler.handler"
  filename         = local.package
  source_code_hash = filebase64sha256(local.package)
  memory_size      = 512
  timeout          = 60

  # A hard ceiling on parallel work, and so on spend, that no request can argue with.
  reserved_concurrent_executions = var.max_concurrency

  environment {
    variables = {
      RKP_PROVIDER          = var.provider_name
      RKP_MODEL             = var.model
      RKP_RETRIEVAL         = "bm25"
      RKP_BASE_PATH         = var.base_path
      RKP_STATE_TABLE       = aws_dynamodb_table.state.name
      RKP_API_KEY_PARAMETER = aws_ssm_parameter.api_key.name
      # Written at the edge by the CloudFront function below.
      RKP_CLIENT_ADDRESS_HEADER = local.viewer_address_header
      RKP_PROJECTS_DIR          = "/var/task/projects"
      RKP_DATA_DIR              = "/var/task/data"
    }
  }

  depends_on = [aws_cloudwatch_log_group.api, aws_iam_role_policy.api]
}

resource "aws_lambda_function_url" "api" {
  function_name      = aws_lambda_function.api.function_name
  authorization_type = "AWS_IAM"
}

# CloudFront signs every origin request (SigV4). Both permissions are required
# for a function URL behind origin access control, once per distribution.
# Created before the ones they replace, so a site never loses access mid-apply.
resource "aws_lambda_permission" "cloudfront_url" {
  for_each = local.distribution_arns

  statement_id           = "AllowCloudFrontInvokeUrl-${each.key}"
  action                 = "lambda:InvokeFunctionUrl"
  function_name          = aws_lambda_function.api.function_name
  principal              = "cloudfront.amazonaws.com"
  source_arn             = each.value
  function_url_auth_type = "AWS_IAM"

  lifecycle {
    create_before_destroy = true
  }
}

resource "aws_lambda_permission" "cloudfront_invoke" {
  for_each = local.distribution_arns

  statement_id  = "AllowCloudFrontInvoke-${each.key}"
  action        = "lambda:InvokeFunction"
  function_name = aws_lambda_function.api.function_name
  principal     = "cloudfront.amazonaws.com"
  source_arn    = each.value

  lifecycle {
    create_before_destroy = true
  }
}

# The per-address rate limit needs the visitor's address, and on this path
# X-Forwarded-For cannot provide it: measured, it reaches the function with
# whatever the visitor sent, so anyone could claim a new address per request.
# CloudFront's own CloudFront-Viewer-Address header would do, but it can only
# be forwarded by a policy that also forwards Host (which a function URL
# rejects) or by a custom one (which may not carry x-amz-content-sha256, the
# body hash POST requests are signed with). So a function at the edge writes
# the address CloudFront saw into a header of its own, replacing any value the
# visitor supplied.
resource "aws_cloudfront_function" "viewer_address" {
  name    = "${var.name}-viewer-address"
  runtime = "cloudfront-js-2.0"
  comment = "Passes the viewer address to the repository assistant"
  publish = true
  # Joined rather than a heredoc so the code does not change with this file's
  # line endings.
  code = join("\n", [
    "function handler(event) {",
    "  var request = event.request;",
    "  request.headers['${local.viewer_address_header}'] = { value: event.viewer.ip };",
    "  return request;",
    "}",
    "",
  ])
}

resource "aws_cloudfront_origin_access_control" "api" {
  name                              = "${var.name}-api"
  description                       = "Signs requests to the repository assistant function URL"
  origin_access_control_origin_type = "lambda"
  signing_behavior                  = "always"
  signing_protocol                  = "sigv4"
}
