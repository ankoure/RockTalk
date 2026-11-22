# The default VPC's public subnet, like the rail-archiver boxes. Inbound is
# only Caddy's ports; shell access is through SSM sessions, so no SSH. They
# stay open to the internet, not just CloudFront: Let's Encrypt's HTTP-01
# check comes from anywhere, so Caddy's X-Origin-Verify check (cdn.tf) is what
# keeps others out.

data "aws_vpc" "default" {
  default = true
}

data "aws_subnet" "api" {
  vpc_id            = data.aws_vpc.default.id
  availability_zone = var.availability_zone
  default_for_az    = true
}

resource "aws_security_group" "api" {
  name        = var.name
  description = "Caddy: HTTP (ACME challenge, redirect) and HTTPS. No SSH; use SSM sessions."
  vpc_id      = data.aws_vpc.default.id
  tags        = { Name = var.name }
}

resource "aws_vpc_security_group_ingress_rule" "http" {
  security_group_id = aws_security_group.api.id
  description       = "HTTP: ACME HTTP-01 challenge and redirect to HTTPS"
  ip_protocol       = "tcp"
  from_port         = 80
  to_port           = 80
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "https" {
  security_group_id = aws_security_group.api.id
  description       = "HTTPS"
  ip_protocol       = "tcp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_ingress_rule" "http3" {
  security_group_id = aws_security_group.api.id
  description       = "HTTP/3 (QUIC)"
  ip_protocol       = "udp"
  from_port         = 443
  to_port           = 443
  cidr_ipv4         = "0.0.0.0/0"
}

resource "aws_vpc_security_group_egress_rule" "all" {
  security_group_id = aws_security_group.api.id
  description       = "Postgres, S3, ECR, SSM, ACME, package mirrors"
  ip_protocol       = "-1"
  cidr_ipv4         = "0.0.0.0/0"
}

# Separate from the instance, so replacing the box keeps the address: the
# origin's DNS record and the Crunchy Bridge firewall rule both point at it.
resource "aws_eip" "api" {
  domain = "vpc"
  tags   = { Name = var.name }
}

resource "aws_eip_association" "api" {
  instance_id   = aws_instance.api.id
  allocation_id = aws_eip.api.id
}

data "aws_route53_zone" "api" {
  name         = var.route53_zone
  private_zone = false
}

# The nameservers public DNS has for the zone, to check that Route 53 is the
# one answering: a hosted zone can exist while the domain is served elsewhere.
data "dns_ns_record_set" "api_zone" {
  host = var.route53_zone
}

locals {
  public_nameservers     = toset([for n in data.dns_ns_record_set.api_zone.nameservers : lower(trimsuffix(n, "."))])
  route53_nameservers    = toset([for n in data.aws_route53_zone.api.name_servers : lower(trimsuffix(n, "."))])
  zone_served_by_route53 = length(setintersection(local.public_nameservers, local.route53_nameservers)) > 0
  zone_not_served_message = join("", [
    "${var.route53_zone} is delegated to ${join(", ", sort(local.public_nameservers))}, not this Route 53 zone, ",
    "so a record here would be ignored. Pick a route53_zone that Route 53 serves, or create the records where the domain's DNS lives.",
  ])

  # The box's own name. CloudFront forwards everything but /tiles/* to it
  # (cdn.tf), and it is SITE_ADDRESS, the name Caddy gets its certificate for
  # over HTTP-01. Visitors use var.domain_name, which points at CloudFront.
  origin_domain = "origin.${var.domain_name}"
}

resource "aws_route53_record" "origin" {
  zone_id = data.aws_route53_zone.api.zone_id
  name    = local.origin_domain
  type    = "A"
  ttl     = 300
  records = [aws_eip.api.public_ip]

  lifecycle {
    precondition {
      condition     = local.zone_served_by_route53
      error_message = local.zone_not_served_message
    }
  }
}

# The site's domain: alias records to the CloudFront distribution, for IPv4
# and IPv6. Until #183 the A record pointed at the Elastic IP.
moved {
  from = aws_route53_record.api
  to   = aws_route53_record.site["A"]
}

resource "aws_route53_record" "site" {
  for_each = toset(["A", "AAAA"])
  zone_id  = data.aws_route53_zone.api.zone_id
  name     = var.domain_name
  type     = each.key

  alias {
    name                   = aws_cloudfront_distribution.site.domain_name
    zone_id                = aws_cloudfront_distribution.site.hosted_zone_id
    evaluate_target_health = false
  }

  lifecycle {
    precondition {
      condition     = local.zone_served_by_route53
      error_message = local.zone_not_served_message
    }
  }
}
