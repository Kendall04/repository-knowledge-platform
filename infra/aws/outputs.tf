output "function_name" {
  value = aws_lambda_function.api.function_name
}

output "function_url_domain" {
  description = "Host name to add to the distribution as an origin."
  value       = replace(replace(aws_lambda_function_url.api.function_url, "https://", ""), "/", "")
}

output "origin_access_control_id" {
  value = aws_cloudfront_origin_access_control.api.id
}

output "viewer_address_function_arn" {
  description = "Viewer-request function to associate with the assistant's path."
  value       = aws_cloudfront_function.viewer_address.arn
}

output "state_table" {
  value = aws_dynamodb_table.state.name
}

output "api_key_parameter" {
  description = "Set the real key here by hand."
  value       = aws_ssm_parameter.api_key.name
}
