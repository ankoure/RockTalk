# --- Postgres over the Crunchy Bridge VPC peering (#196) ------------------ #
#
# Crunchy Bridge's network for the cluster (172.18.0.0/20, in Crunchy's AWS
# account) is peered with the default VPC, where the API box and the batch
# runner run. Clients in the VPC connect by the cluster's internal host,
# i.<cluster>.db.postgresbridge.com (the public p.<cluster> host with i. in
# its place). It resolves to a private 172.18.0.x address, and Postgres sees
# the client's own 172.31.x address. The Crunchy Bridge firewall applies to
# peered traffic too; it allows 172.31.0.0/16. docs/deploy.md, "Database
# network", has the whole picture.
#
# The peering and its routes were made by hand, before this config, in a VPC
# and route tables that other projects share. So this config reads them and
# doesn't own them: a `terraform destroy` here mustn't remove them. These checks
# warn on every plan and apply if the peering is no longer active, or if the
# subnet the box and runner use stops routing Crunchy's network through it.
#
# On the API box, Docker networks must also stay clear of 172.18.0.0/20, or
# the host routes the database's address into a bridge: compose.yaml pins its
# network to 10.89.0.0/24.

locals {
  db_peering_id = "pcx-098af527123f52318" # Name tag CrunchyBridge
  db_peer_cidr  = "172.18.0.0/20"
}

check "db_peering" {
  data "aws_vpc_peering_connection" "db" {
    id = local.db_peering_id
  }

  assert {
    condition = (
      data.aws_vpc_peering_connection.db.status == "active"
      && data.aws_vpc_peering_connection.db.peer_vpc_id == data.aws_vpc.default.id
      && data.aws_vpc_peering_connection.db.cidr_block == local.db_peer_cidr
    )
    error_message = "The Crunchy Bridge peering ${local.db_peering_id} isn't an active peering of ${local.db_peer_cidr} with the default VPC (status ${data.aws_vpc_peering_connection.db.status}). Clients that connect by the internal i.<cluster> host (db_host) fail without it. Restore the peering, or set db_host back to the public p.<cluster> host and allow the clients' public addresses in the Crunchy Bridge firewall (docs/deploy.md, \"Database network\")."
  }
}

# The route table the box's subnet uses: its own, if one is associated with
# it, or else the VPC's main table. The default subnets have none of their
# own, and a lookup by subnet_id doesn't fall back to the main table.
data "aws_route_tables" "api_subnet" {
  vpc_id = data.aws_vpc.default.id
  filter {
    name   = "association.subnet-id"
    values = [data.aws_subnet.api.id]
  }
}

locals {
  api_subnet_has_route_table = length(data.aws_route_tables.api_subnet.ids) > 0
}

# A check block holds one data source, so the route gets its own.
check "db_peering_route" {
  data "aws_route_table" "api" {
    vpc_id = data.aws_vpc.default.id
    filter {
      name   = local.api_subnet_has_route_table ? "association.subnet-id" : "association.main"
      values = local.api_subnet_has_route_table ? [data.aws_subnet.api.id] : ["true"]
    }
  }

  assert {
    condition = anytrue([
      for r in data.aws_route_table.api.routes :
      r.cidr_block == local.db_peer_cidr && r.vpc_peering_connection_id == local.db_peering_id
    ])
    error_message = "Route table ${data.aws_route_table.api.id}, used by the box's subnet, has no route for ${local.db_peer_cidr} through ${local.db_peering_id}, so Postgres traffic can't reach the peering (docs/deploy.md, \"Database network\")."
  }
}
