# Dynamic nodes: supervised creation and deletion

A node's role identity is `dyn1`, `dyn2`, etc. Provider-specific names belong only
to the provisioning adapter. Use `-e dyn_node=dynN` on every Ansible entry point;
the default is `dyn1` for compatibility. DNS is `akorz-dynN.duckdns.org` and
published choices are `dynN-ssh`, `dynN-naive`, `dynN-vless`, plus chained SSH
and VLESS when the corresponding workstation hops exist. Neither Hysteria nor VLESS-over-Naïve is part of
the dynamic setup.

[dyn1](../../node/dyn1/README.md) is an Amsterdam VPN exit and now hosts DWMan test.
Application migrations and their verification are separate from VPN retirement.
Do not restart an agent's transport while that agent is using it.

## Prerequisites

- Existing shared `hosts`, monitoring groups, DuckDNS credentials, project ID,
  administrator/probe keys, Vault password, shared VPN/profile Vaults.
- OpenTofu >=1.9,<2, pinned provider, Ansible/Docker collections, Python, curl,
  ssh-keygen and the matching sing-box core for local checks.
- Restore the **latest encrypted state and bootstrap Vault** for existing nodes.
  Never initialize a replacement backend to recover lost state.
- One active controller. Wait for Dropbox sync before switching machines;
  [backup/restore details](README.md#encrypted-state-and-controller-handoff).
- Review regional availability and account pricing. Each VM is billable until
  deleted, even if configuration/tests fail. Multiple nodes multiply spend.

## Initialize an additional node (no cloud allocation)

The legacy dyn1 backend stays at `infra/cherry-vpn/`; it must not be initialized
again. For a genuinely new name:

```sh
# Region is optional; omitted means inherit the shared terraform.tfvars region.
bash infra/cherry-vpn/tofu.sh --node dyn3 initialize-node --region NL-Amsterdam
```

This explicitly creates a new encrypted empty state with an independent
bootstrap Vault, copies approved tfvars, and backs up recovery inputs to Dropbox.
It refuses an existing local node or shared node directory. No server is
allocated. After interrupted initialization, inspect/recover the partial local
and shared files; do not blindly delete state and retry. The region is saved per
node. To choose another region for an **existing** node, destroy it first, then
provision with `-e dyn_region=SG-Singapore` (example below). The region is
persisted only for an empty additional node; lifecycle refuses replacements.

For dyn1, use the private `node.auto.tfvars.json` in the adapter root, not
`terraform.tfvars` (copied to new nodes). Only change region or plan after destruction.
Existing dyn1 provider hostname/key registration names are deliberately retained
to avoid an in-place infrastructure update; new nodes use `dynN` provider names.

## Move an additional node to another region

Check `python3 infra/cherry-vpn/catalogue.py` first. The destination must have
stock for the node's current plan. This releases **both IPs and the VM** before
recreation; capacity is not reserved. The example keeps dyn3's plan and floating
IP option. Run the second command only after successful retirement.

```sh
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  infra/cherry-vpn/destroy.yaml -e dyn_node=dyn3 \
  -e dyn_fallback=dyn2-vless -e dyn_fallback_node=dyn2 \
  -e '{"dyn_confirm":"destroy dyn3"}' &&
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  infra/cherry-vpn/provision.yaml -e dyn_node=dyn3 -e dyn_region=SG-Singapore \
  -e '{"dyn_confirm":"deploy dyn3"}' \
  -e '{"dyn_ssh_proxy_command":"nc -X connect -x 127.0.0.1:12334 %h %p"}'
```

For provisioning and destruction, `dyn_confirm` replaces the prompt only for the exact operation and node. It
does not skip plan review, budget, stock or VPN checks. Omit it for interactive
review. Do not store it in inventory. The optional SSH proxy is for this
controller's management path; omit it for direct SSH.

VPN checks run on `remote_workstation` by default, using the `vpn-monitor`
container's sing-box binary, Python and curl. Temporary probe inputs and core
are removed after the checks. Use `-e dyn_check_from_workstation=false` to test
from the controller instead. Budgeted ingress rotation requires workstation checks.

Dynamic nodes send DuckDNS API requests, including the token, through the
trusted `remote_workstation` over SSH by default. Use
`-e vpn_node_duckdns_from_workstation=false` to update from the controller.

If only the final DNS cleanup failed after deletion, verify the encrypted state
is empty and the provider resources are gone. Repeat the destroy command with
`--start-at-task 'Verify that no managed resources remain in this node state'`
to retry just the state check, DNS cleanup and stale pin removal.

On partial failure, inspect state and the portal. **Do not rerun destroy** to
resume a deployment. Once resources exist, rerun only `provision.yaml` without
`dyn_region`; it uses the saved inputs and existing pins. Refresh clients after
publication. The default stays on the surviving exit.

When a node is recreated through `provision.yaml`, the shared `hosts` records
are refreshed with the new management IP and public host key from applied state
as part of deployment. Other controllers pick up both on the next Dropbox sync;
there is no local `known_hosts` entry to replace. Floating-ingress rotation does
not change the management address or host key.

## Optional floating VPN ingress

For a new dedicated VPN node, add `"floating_ingress": true` to its ignored
`nodes/dynN/node.auto.tfvars.json` after initialization and before provisioning.
Leave the shared `terraform.tfvars` unchanged. The per-node input is backed up
with the encrypted state. Register `akorz-dynN` in DuckDNS first.

Review `cherryservers_ip.ingress[0]` in the plan: **one additional billable IPv4**
in the VM's project and region, not included in the compute quote. Check its
price in the portal. A drop-in on the primary interface's active systemd-networkd
`.network` file preserves the routed `/32` across networkd restarts, while
`vpn-ingress.service` ensures it exists before Docker starts. Only the floating
IP publishes VPN ports 80, 443, 8443
and 2222. DNS and client exports use this ingress; SSH administration, host
monitoring and expected HTTPS/STUN egress still use the primary IP. Shared
application HTTPS mode is not supported on a floating-ingress node.

This does not hide the ingress from the client's ISP. Normal node destruction
includes the managed IP. Never retry a failed allocation before checking Cherry
for billable addresses that did not make it into state.

### Verify and refresh an existing route without rotation

Check `ip -br -4 addr` and `networkctl status` on the node first. If the
address is missing, rerun `deploy.yaml` with both inventories to persist it.
If the guest has both addresses but traffic to the new IP never arrives,
check the Cherry assignment and allow for propagation. To resubmit only the
existing route (no release, purchase, or change of target):

```sh
ansible-playbook -i hosts -i infra/cherry-vpn/nodes/dyn2/private/inventory.yaml \
  --vault-password-file .ansible_pass infra/cherry-vpn/refresh-ingress-route.yaml -e dyn_node=dyn2
```

`--check` verifies the assignment without the PUT. A successful response proves
only that the provider accepted the route. Verify external reachability and
run the authenticated VPN tests before publishing.

### Ingress rotation

For an already bootstrapped, dedicated node, load both inventories. All nodes
use `nodes/dynN/private/inventory.yaml`. For `dyn1`, `nodes/dyn1/private` is a
relative symlink to the original `private/` directory.

**This command requests one billable replacement without prompting.** Check
project orders and the selected inventory before running it. To verify only,
add `-e dyn_rotation_attempts=0`.

```sh
ansible-playbook -i hosts -i infra/cherry-vpn/nodes/dyn1/private/inventory.yaml \
  --vault-password-file .ansible_pass infra/cherry-vpn/rotate-ingress.yaml -e dyn_node=dyn1
```

Before each replacement, Ansible checks HTTPS access to DuckDNS from the
trusted workstation (or the controller with `-e vpn_node_duckdns_from_workstation=false`)
without sending the token. This does not verify the token or hostname registration.
Ansible checks the planned previous address and server ID against the inventory.
Only the ingress can be replaced; the VM and key must be no-ops. Cherry briefly
bills two addresses while the new allocation is created before releasing the
old one. This is **not** a zero-downtime cutover: old clients may dial a released
address. Ansible regenerates the inventory, rebinds the services, updates DNS
and exports the private routes. It does not publish or change the default.

After each applied replacement and inventory refresh, the controller appends the
released IPv4 to `nodes/dynN/private/previous-floating-ips.txt` (one per line,
oldest first, including repeats). This local history survives failed guest or
workstation checks. Verification-only runs do not add entries.

With `dyn_rotation_attempts` omitted, the playbook prints the old and new floating
IPs, waits for workstation DNS and reports SSH, Naïve and VLESS results from the
workstation (including UDP/STUN for VLESS). **Even three failed routes leave the
rotation successful.** Decide whether to retest, publish or rotate again yourself.
Explicit `dyn_rotation_attempts` values, including zero, retain strict checks.

If DNS or guest configuration fails after apply, **do not rotate again**.
Use the regenerated inventory to finish DNS, service rebinding and client
exports without ordering another IP:

```sh
ansible-playbook -i hosts -i infra/cherry-vpn/nodes/dyn1/private/inventory.yaml \
  --vault-password-file .ansible_pass infra/cherry-vpn/deploy.yaml -e dyn_node=dyn1
```

Then verify with `dyn_rotation_attempts=0` as shown below.

### Test one protocol without publishing

```sh
ansible-playbook -i hosts -i infra/cherry-vpn/nodes/dyn1/private/inventory.yaml \
  --vault-password-file .ansible_pass infra/cherry-vpn/check.yaml -e dyn_node=dyn1 -e dyn_protocol=ssh
```

Use `ssh`, `naive` or `vless`, or omit `dyn_protocol` to check all three.
The workstation tests HTTPS and the expected exit IP through the selected
private routes. VLESS also checks UDP/STUN. All selected checks must pass.
This does not change the active client, register profiles or order an IP.

### Find an ingress reachable directly from the workstation

Use `dyn_rotation_attempts=0` to test without ordering. A positive budget tests
the existing address first, then stops at the first successful direct SSH,
Naïve, VLESS and UDP check with the expected exit. Only three failed HTTPS
connections (status 000), with working guest HTTPS, DNS and workstation ping,
permit another order. By default the workstation must ping the floating IP.
If the floating IP is unreachable but the VM is healthy, `-e dyn_ping_primary=true`
requires a ping to that VM's primary IP instead. Partial success, wrong exit,
UDP failure, API errors, probe errors and stale inventory stop the run.
The controller path is not a gate.

[Cherry limits floating IP orders](https://www.cherryservers.com/knowledge/docs/networking/ip-addressing/floating-ip)
to 24 per project per rolling 24 hours. Count **all** recent orders, including
released IPs, other nodes and portal orders. The API does not expose a remaining
count. Supply a conservative `dyn_orders_24h` before **each** run, without
concurrent orders. The playbook reserves four slots; do not reuse an old count.

```sh
node=dyn1
run_node() {
  ansible-playbook -i hosts -i "infra/cherry-vpn/nodes/$node/private/inventory.yaml" \
    --vault-password-file .ansible_pass "infra/cherry-vpn/$1.yaml" -e dyn_node="$node" "${@:2}"
}
# Bash. Verify only; never orders an address.
run_node rotate-ingress -e dyn_rotation_attempts=0

# Retest private routes from the workstation and publish if at least one works. No orders.
run_node publish -e dyn_publish_any=true

# Example only: four recent orders and up to three new orders. Publish only on success.
run_node rotate-ingress -e dyn_rotation_attempts=3 -e dyn_orders_24h=4 && run_node publish
```

`publish.yaml` can also be run alone to retest and publish a verified export
without changing infrastructure or the default. It checks the generated choices,
including the workstation SSH and VLESS hops. Refresh remote profiles on devices.

By default every route must pass. With `-e dyn_publish_any=true`, the workstation
checks the private export before registration and the generated profile after
publication. At least one **direct** SSH, Naïve or VLESS route must pass HTTPS
and expected egress checks; VLESS also requires both UDP/STUN checks. A hop alone
never counts. With no successes, registration and publication are skipped. With
partial success, the full set of choices is published, including failed routes;
review the per-route results. Rotation and retirement checks stay strict.

If the budget is exhausted the last IP remains attached, **not** published;
old profiles may point to a released address. Do not retry an uncertain apply.

**Partial allocation recovery:** Cherry may report an API error even when it
attached a second address. Stop and compare the project, region, VM ID and both
IP IDs against the encrypted state and original inventory. If `[0]` still tracks
the original, there is exactly one confirmed new allocation on the same VM and
no deposed resources, preserve the encrypted snapshot and original inventory.
Use `tofu.sh --node dyn2 state mv 'cherryservers_ip.ingress[0]' 'cherryservers_ip.ingress[1]'`
then `tofu.sh --node dyn2 import 'cherryservers_ip.ingress[0]' <new-IP-UUID>`
and `backup-state`. Only in this reconciled state, `rotate-ingress.yaml` will
plan **deletion of the original `[1]` only**. Never approve a new order during
recovery. Verify the final allocation in the portal and a no-op plan.

## Provision and publish

```sh
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  infra/cherry-vpn/provision.yaml -e dyn_node=dyn2
```

The playbook:

1. Requires recovery files, decrypts inputs, rejects unrelated tracked resources
   and verifies writable encrypted backup storage. No Hysteria Vault is needed.
2. Restores separate administrator/probe keys. Prepares a host identity only if
   no server is tracked; retains the state-encryption passphrase.
3. Saves and reviews a plan that permits only create/no-op for this node's VM,
   optional ingress IP and provider SSH-key registration. Shows region/plan/price. Live price/stock
   allocation checks run only for a new VM, not an existing node or deletion.
   If a tracked VM disappeared outside this workflow, unexpected recreation is
   refused; reconcile its state explicitly before requesting another allocation.
4. Requires **`deploy dyn2`** at the prompt or as the exact `dyn_confirm` value.
5. Applies and backs up state even on apply failure. Pins the applied host key,
   bootstraps non-root administration, deploys SSH/Naïve/VLESS, updates only this
   node's DNS and registers `dyn2` host/container monitoring.
6. Tests authenticated HTTPS/exit IPv4 and direct VLESS UDP/STUN. Registers only
   this node, publishes using existing tokens, then retests published choices.

Other nodes and active clients are not reconfigured. Refresh an enrolled client
and explicitly select a new choice. Failed UDP tests stop publication; STUN
success does not establish Discord voice or long-term path quality.

## Historical migration of legacy dyn1 naming (retired)

Run the provision entry point with `-e dyn_node=dyn1` **only in a supervised
maintenance window**, with an independent management path available. Its plan
must be no-op for the existing VM; do not approve a surprise creation.

Registration atomically removes managed `cherry-*` entries and adds `dyn1-*`.
Legacy direct/SSH defaults map to their dyn1 equivalents; retired Hysteria or
VLESS-over-Naïve defaults map to `dyn1-vless`. Other defaults, unrelated exits and
enrollment tokens are preserved. The old managed Cherry monitoring block is
removed in favor of the per-node block. Existing Hysteria is stopped and its
server configuration removed; Caddy certificates and other services stay intact.

Static workstation/Discord configs are **not** updated by profile publication.
After confirming the new profiles, deploy them separately using their new
`dyn1-vless` default. Do not switch the running agent's connection mid-session.
Old client configs, ignored exports and offline clients may retain legacy names.

## Move DWMan test and retire dyn2

Run from the infrastructure repo root with a single controller. Only the DWMan
migration needs authenticated `gh` access to `akorzunin/dwman`. If **this controller lacks
dyn2 state**, wait for the latest Dropbox sync, then restore it and the SSH key:

```sh
mkdir -p -m 700 infra/cherry-vpn/nodes/dyn2 &&
bash infra/cherry-vpn/tofu.sh --node dyn2 restore-state &&
ansible-playbook --vault-password-file .ansible_pass \
  infra/cherry-vpn/restore-keys.yaml -e dyn_node=dyn2
```

The [DWMan move](../../../dwman/deploy/README.md) was completed separately on its
`test` branch. For reference only, **do not repeat a completed migration**:

```sh
(cd ../dwman/deploy && ansible-playbook -i ../../ansible-playbooks/hosts \
  --vault-password-file ../../ansible-playbooks/.ansible_pass move-test.yml \
  -e migration_source=dyn2 -e migration_destination=dyn1 -e migration_confirm=dyn2:dyn1:test)
```

Verify the migrated app before typing `verified dyn1`. If interrupted, follow
DWMan's recovery steps; **do not restart the old writer or rerun staging**.
Keep the verified snapshot off the source VM and check the new GitHub test
handoff before destroying dyn2. Switch the workstation's shared proxy to dyn1
and verify Telegram through it before starting retirement. The controller's
direct `dyn1-vless` check is separate; the workstation uses a relay that
defaults to SSH for every exit:

```sh
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  infra/cherry-vpn/destroy.yaml -e dyn_node=dyn2 \
  -e dyn_fallback_node=dyn1 -e dyn_fallback=dyn1-vless \
  -e dyn_check_from_workstation=false
```

Check the saved OpenTofu plan and type `destroy dyn2` only if it lists the
expected resources. `destroy.yaml` does not check GitHub, application DNS or
application health; those checks belong to the separate migration playbook.
Refresh subscribed clients; review and commit the updated encrypted profile
Vault so later deployments do not republish the retired routes.

## Retire one node

Specify a known surviving profile tag and its inventory hostname; there is no
hard-coded GE2 fallback (GE2 may already be retired):

```sh
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  infra/cherry-vpn/destroy.yaml -e dyn_node=dyn3 \
  -e dyn_fallback=dyn2-vless -e dyn_fallback_node=dyn2
```

After plan review, type **`destroy dyn3`**. The playbook removes only dyn3 profile
entries, uses the fallback only if dyn3 was the default, publishes/tests surviving
exits, removes dyn3's managed inventory blocks and refreshes monitoring, then
applies the saved deletion plan. Finally it backs up state, confirms no managed
resources remain in that backend, clears only `akorz-dyn3` DNS, and deletes stale
inventory/SSH pins. Keys, Vaults, encrypted plans and state backups are retained.
It refuses to publish an empty/broken selector or proceed without a surviving
exit. Deleting the final exit requires a separately designed client shutdown.
When enabled, the [VPN monitor](../../playbooks/vpn-monitor/README.md) is rebuilt
from the surviving Vault routes (requires its sibling checkout and build tools).
Before deletion, the play checks the live workstation proxy on port `20171`:
Cloudflare must report the selected fallback node's egress IP and Telegram must
return HTTP 302 without following the redirect. Profile publication does not
switch this proxy. If the check fails, repair or redeploy the proxy and verify
it before retrying; a green controller probe is not a substitute. The play also
waits for both `node` host series and `server` VPN series to disappear from
instant Prometheus queries. Shared Grafana rules stay in place for other hosts.
Historical samples age out under the 10-day retention.

## Failure recovery

Administrator verification uses a fresh, isolated multiplexed SSH connection with
bounded connection retries. Explicit controller-side completion checks stop VPN,
monitoring and publication if bootstrap or VPN deployment is skipped after an
unreachable-host error. A missing client export is a deployment error, not a UDP
failure. Old monitoring labels may linger in historical data or dashboard caches;
check active Prometheus targets before assuming a duplicate scrape.

Any phase failure aborts later phases. Read the actual state and provider portal
before retrying after API timeouts: orphan resources may still be billable.
Configuration/publication failures do not roll back billing. Keep encrypted
backups; never bypass the plan guard with raw apply or discard state to retry.
DNS currently moves before certificate/service readiness: this is a supervised,
downtime-tolerant workflow, not health-gated zero-downtime rotation.
