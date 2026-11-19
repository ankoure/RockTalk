# The default VPC's public subnet, like the rail-archiver boxes. Inbound is
# only Caddy's ports; shell access is through SSM sessions, so no SSH.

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

# Separate from the instance, so replacing the box keeps the address: the DNS
# record and the Crunchy Bridge firewall rule both point at it.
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

resource "aws_route53_record" "api" {
  zone_id = data.aws_route53_zone.api.zone_id
  name    = var.domain_name
  type    = "A"
  ttl     = 300
  records = [aws_eip.api.public_ip]
}
