variable "region" {
  type    = string
  default = "us-east-1"
}

variable "name" {
  type    = string
  default = "orders"
}

variable "vpc_id" {
  description = "VPC for the load balancer and tasks."
  type        = string
  default     = "vpc-0123456789abcdef0"
}

variable "public_subnet_ids" {
  description = "Subnets for the load balancer."
  type        = list(string)
  default     = ["subnet-0aaaaaaaaaaaaaaa1", "subnet-0aaaaaaaaaaaaaaa2"]
}

variable "private_subnet_ids" {
  description = "Subnets for the tasks."
  type        = list(string)
  default     = ["subnet-0bbbbbbbbbbbbbbb1", "subnet-0bbbbbbbbbbbbbbb2"]
}

variable "image" {
  description = "Container image of the service."
  type        = string
  default     = "public.ecr.aws/nginx/nginx:stable"
}

variable "certificate_arn" {
  description = "ACM certificate for the HTTPS listeners."
  type        = string
  default     = "arn:aws:acm:us-east-1:111122223333:certificate/00000000-0000-0000-0000-000000000000"
}

variable "desired_count" {
  type    = number
  default = 4
}
