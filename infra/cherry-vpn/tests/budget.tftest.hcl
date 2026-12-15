mock_provider "cherryservers" {
  mock_data "cherryservers_plan" {
    defaults = {
      pricing = [{ currency = "EUR", price = 0.015, unit = "Hourly" }]
      available_regions = [{
        slug = "LT-Siauliai", stock_qty = 1, spot_qty = 0, id = 1,
        name = "Lithuania", location = "Lithuania", region_iso_2 = "LT",
        bgp  = { asn = 16125, hosts = [] }
      }]
    }
  }
}

variables {
  state_encryption_passphrase = "mock-only-passphrase-never-for-live-state"
  ssh_host_key = {
    private = "-----BEGIN OPENSSH PRIVATE KEY-----\nmock-provider-only-not-a-real-key\n-----END OPENSSH PRIVATE KEY-----\n"
    public  = "ssh-ed25519 AAAATEST mock-host"
  }
  project_id          = 123456
  region              = "LT-Siauliai"
  ssh_public_key_path = "tests/admin.pub"
}

run "small_hourly_node" {
  command = plan

  assert {
    condition = (
      cherryservers_server.vpn.image == "debian_13_64bit" &&
      cherryservers_server.vpn.cycle == "hourly" &&
      cherryservers_server.vpn.spot_instance == false &&
      cherryservers_server.vpn.allow_reinstall == false &&
      cherryservers_server.vpn.plan == "B1-1-1gb-20s-shared"
    )
    error_message = "The test must remain a smallest Debian 13, non-spot hourly VM without implicit reinstalls."
  }

  assert {
    condition     = length(cherryservers_ip.ingress) == 0
    error_message = "Existing nodes must not order an IP by default."
  }
}

run "floating_ingress" {
  command = plan
  variables {
    floating_ingress = true
  }
  assert {
    condition = (
      length(cherryservers_ip.ingress) == 1 &&
      cherryservers_ip.ingress[0].region == var.region &&
      cherryservers_ip.ingress[0].project_id == var.project_id
    )
    error_message = "Allow only one ingress in the node's region and project."
  }
}

run "pre_pinned_cloud_init" {
  command = plan

  assert {
    condition = (
      jsondecode(trimprefix(base64decode(cherryservers_server.vpn.user_data), "#cloud-config\n")).ssh_keys.ed25519_private == var.ssh_host_key.private &&
      jsondecode(trimprefix(base64decode(cherryservers_server.vpn.user_data), "#cloud-config\n")).ssh_keys.ed25519_public == var.ssh_host_key.public &&
      jsondecode(trimprefix(base64decode(cherryservers_server.vpn.user_data), "#cloud-config\n")).ssh_pwauth == false
    )
    error_message = "Cloud-init must install the pre-pinned host identity without enabling password SSH."
  }
}

run "refuse_price_increase" {
  command = plan

  override_data {
    target = data.cherryservers_plan.vpn
    values = {
      pricing = [{ currency = "EUR", price = 0.016, unit = "Hourly" }]
      available_regions = [{
        slug = "LT-Siauliai", stock_qty = 1, spot_qty = 0, id = 1,
        name = "Lithuania", location = "Lithuania", region_iso_2 = "LT",
        bgp  = { asn = 16125, hosts = [] }
      }]
    }
  }

  expect_failures = [cherryservers_server.vpn]
}

run "refuse_unknown_currency" {
  command = plan

  override_data {
    target = data.cherryservers_plan.vpn
    values = {
      pricing = [{ currency = "USD", price = 0.015, unit = "Hourly" }]
      available_regions = [{
        slug = "LT-Siauliai", stock_qty = 1, spot_qty = 0, id = 1,
        name = "Lithuania", location = "Lithuania", region_iso_2 = "LT",
        bgp  = { asn = 16125, hosts = [] }
      }]
    }
  }

  expect_failures = [cherryservers_server.vpn]
}

run "refuse_missing_hourly_price" {
  command = plan

  override_data {
    target = data.cherryservers_plan.vpn
    values = {
      pricing = [{ currency = "EUR", price = 3.5, unit = "Monthly" }]
      available_regions = [{
        slug = "LT-Siauliai", stock_qty = 1, spot_qty = 0, id = 1,
        name = "Lithuania", location = "Lithuania", region_iso_2 = "LT",
        bgp  = { asn = 16125, hosts = [] }
      }]
    }
  }

  expect_failures = [cherryservers_server.vpn]
}

run "refuse_no_stock" {
  command = plan

  variables {
    region = "NL-Amsterdam"
  }

  expect_failures = [cherryservers_server.vpn]
}

run "refuse_larger_vm" {
  command = plan

  variables {
    plan = "B1-2-2gb-40s-shared"
  }

  expect_failures = [var.plan]
}

run "existing_node_fixture" {
  command = apply
}

run "existing_node_without_available_stock" {
  command = plan

  variables {
    allocation_checks = false
  }

  override_data {
    target = data.cherryservers_plan.vpn
    values = {
      pricing           = [{ currency = "EUR", price = 0.016, unit = "Hourly" }]
      available_regions = []
    }
  }

  assert {
    condition     = cherryservers_server.vpn.id != null && cherryservers_server.vpn.id != ""
    error_message = "An existing VM must remain manageable when new allocations are unavailable."
  }
}
