# Inventory-managed monitoring

Ansible + Compose remain the deployment mechanism. Git owns Prometheus targets,
shared node/container and NVIDIA GPU dashboards, data sources, the node-availability
rule, and Telegram notification routing. Grafana's database still stores users and other runtime state.

## Inventory

Load the shared inventory with `-i ./hosts`. Monitoring groups and host variables
live in the same private Dropbox file as SSH connection settings, with **one
monitoring entry per machine**, not both local and remote aliases. Metrics reuse
`ansible_host` unless `monitoring_address` or an explicit target overrides it.
`hosts.example.yml` shows the monitoring sections; for a new setup, merge them
into your existing `hosts` and replace documentation-only scraper CIDRs with
your actual egress IP or VPN /32. Keep existing membership and source restrictions.

### Migrate an existing overlay once

On the working controller, before switching machines:

```sh
python3 playbooks/ws-logs/migrate-inventory.py
```

This local-only script uses Ansible's PyYAML dependency, appends the old overlay
without reserializing Vault ciphertext/comments, preserves the Dropbox symlink,
and saves a mode-0600 `hosts.monitoring-backup~` beside the shared source. It also
renames the legacy monitoring bootstrap markers, which previously matched SSH
markers in the other file. Reruns are safe; overlapping top-level groups are
refused and require a manual merge (never append duplicate YAML keys).
Optional `--hosts` and `--overlay` paths support non-default layouts. Verify the
combined inventory, then archive the old `monitoring.inventory.yml`. Do not load
that overlay again or keep editing it; `hosts` is now the single source of truth.
Wait for Dropbox sync before switching controllers. No servers are contacted.
Monitoring follows enabled `monitored_nodes` entries, including `workstation`, `pi`,
and `nk1`. `nt1` is completely retired; keep it only in `retired_nodes`, alongside
`kr1`, `sw1`, and `pl1`:
no targets and no exporter deployment, even if accidentally added to `monitored_nodes`.
Their private SSH records are not deleted.

`monitoring_address` overrides `ansible_host` when Prometheus needs a different
address (for example, a VPN address). `monitoring_node` is a stable human-readable
label. All monitored nodes use Telegraf. The workstation uses Compose DNS
(`telegraf:9273`); remote agents publish port 9273. `remote_pi` uses the public
hostname for SSH but `monitoring_address: 192.168.1.58` for LAN scrapes from the
workstation, and publishes metrics only on that LAN address.

Remote agents require `monitoring_telegraf_allowed_sources`. The Pi allows the
workstation's LAN address; remote VPS nodes share the privately configured workstation
source allowlist. Prefer a stable VPN /32: allowing a dynamic ISP pool also lets
other subscribers in that pool read metrics. Loopback and local Docker bridge
sources are also allowed. Requests from other public sources receive HTTP 403.
**Future ISP assignments outside the configured sources require updating
`monitoring_workstation_allowed_sources` in `hosts` and
redeploying those clients.** Remote VPS nodes share that list, and bootstrap uses it by
default for new nodes (saving a per-node copy). Update saved copies too when the
source changes. Prefer a stable VPN
source for host-only access. No firewall rules are modified. The workstation
agent has no published host port; its endpoint stays inside the Compose network.

## Workstation SSD health

The full monitoring deploy includes SMART. To add or update only SMART on an
existing stack, run `playbooks/ws-logs/deploy.yml --tags smart` with the usual
inventory and Vault arguments. It keeps the existing notification credentials
and restarts only Telegraf and Grafana if needed.

`workstation-smart.timer` reads both SSDs with the workstation's existing
`smartctl` every five minutes. Telegraf reads the atomically replaced host file
through its existing read-only bind mount. No new exporter, container device
access, or published port is needed. Grafana uses the existing Telegram route
for health/self-test failures, media errors, growing ATA/CRC errors, high
reported endurance use, or missing/stale samples. If the whole workstation
(or Docker) is down, this Grafana is down too; monitor that from another host.

Troubleshoot with `journalctl -u workstation-smart.service` and the Prometheus
metrics `workstation_smart` and `workstation_smart_collected_timestamp_seconds`.
This collector is scoped to the workstation's current SATA disk layout, not a
generic SMART plugin for other machines. It reads existing self-test results;
it does not schedule disk tests.

## Secrets and environment

Keep real credentials in the existing `external_vars.yml`, preferably as `!vault`
strings. The tracked `external_vars.yml.example` lists the required names:

- `MONITORING_TELEGRAM_BOT_TOKEN`
- `MONITORING_TELEGRAM_CHAT_ID` (numeric string; group IDs are usually negative)
- `MONITORING_GRAFANA_ADMIN_USER` / `MONITORING_GRAFANA_ADMIN_PASSWORD`
  (**current** org-1 administrator credentials, also used to initialize new databases)
- `GF_SMTP_USER`: full Gmail address, also the sender and fallback recipient
- `GF_SMTP_PASSWORD`: Google app password (not your normal account password)

Reuse your existing Telegram bot/chat. If the token is lost, obtain/reissue it with
BotFather. Start the bot or add it to the target group before testing notifications.
Grafana's database backup preserves the old contact point, but a redacted contact
point export alone cannot recover its bot token.

`grafana.env.j2` tracks the public Grafana paths, timezone, URL, proxy settings and
signup/SMTP defaults. Deployment renders it directly to the remote mode-0600
`.env`, reusing `MONITORING_GRAFANA_ADMIN_USER` / `MONITORING_GRAFANA_ADMIN_PASSWORD`.
No local `.env`, `monitoring_env_file` override, or duplicated password is needed.
If an old local `.env` has custom non-secret settings, move those settings into
the tracked template; never commit its plaintext credentials. `GF_SECURITY_ADMIN_*`
initializes a new database; it does not reset an existing administrator password.
Changing a live password still requires Grafana's password-change workflow and
updating `external_vars.yml` to match.

After the one-time inventory merge above, switching controllers needs only
`./install.sh`, synced `hosts` / `external_vars.yml`, and the Vault password supplied
separately. See the [repository setup](../../README.md#setup).

Secret files on the server are mode `0600`; secret tasks suppress Ansible output.
The rendered contact point still contains the bot token, so treat server files and
backups as sensitive. Nothing modifies the private inventory or secrets automatically.

## First migration: back up, replace, provision

Run from the repository root. The server defaults to `remote_workstation`, not every
host in the private inventory. No infrastructure is changed until you run these commands.

```sh
ansible-galaxy collection install -r requirements.yml

ansible-playbook -i ./hosts \
  playbooks/ws-logs/deploy.yml --syntax-check

ansible-playbook -i ./hosts \
  --vault-password-file=.ansible_pass \
  playbooks/ws-logs/deploy.yml -e monitoring_replace_ui=true
```

The migration:

1. Validates inventory and shared Telegram/Grafana/Gmail credentials before changing services.
2. Stops Grafana briefly and takes a consistent, root-readable archive of
   `grafana_data`, `.env`, and the old stack configuration under
   `~/deploy/ws-logs/backups/grafana-<timestamp>.tar.gz`. Grafana is restarted even
   if the archive fails. Requires sudo for root-owned data.
3. Verifies org 1, then deletes **all old dashboards and Grafana-managed alert
   rules** except the new managed UIDs. Refuses deletion if a legacy dashboard is
   owned by another provisioning source. It does not delete users, folders, old
   data sources, old contact points, or Prometheus/Loki-managed rules.
4. Installs the shared **Monitoring / Nodes & Containers** and **Monitoring /
   NVIDIA GPUs** dashboards, data sources, availability rule, and Telegram contact point.
5. Validates Prometheus configuration with `promtool`, reconciles Compose changes,
   restarts services to reload changed configuration, and waits for Grafana readiness.
   Unchanged containers are not force-recreated.

The provisioning file owns the **entire org-1 notification-policy tree** and
replaces the old policy with Telegram routing, including NoData/Error alerts.
Old contact points may remain unused. This policy change also happens on an
ordinary deployment; the first managed deployment backs up an existing Grafana
installation even without UI cleanup.

Copy the archive off the workstation. If cleanup/deployment fails midway, the
archive is the recovery point; there is no automatic rollback. The archive covers
Grafana and configuration, **not Prometheus history or Loki log data**.

Only use `monitoring_replace_ui=true` for the intentional migration. Ordinary
runs preserve other UI-created dashboards/alerts:

```sh
ansible-playbook -i ./hosts \
  --vault-password-file=.ansible_pass playbooks/ws-logs/deploy.yml
```

Override `remote_install_path` if the existing stack lives elsewhere. Don't run a
second Grafana against an empty directory and mistake it for a migration.

## Internal Loki logging

Vector and Grafana use `http://loki:3100` over the monitoring Compose network.
Loki is not published on the host, and its named `loki_data` volume survives
container recreation. When upgrading an older stack with no mount at `/loki`,
stop Loki and archive its `/loki` directory before applying the new Compose file.
Restore the archive into the new volume before starting the replacement container,
preserving file ownership. The Grafana/configuration backup does not include these logs.

## VPN monitor

[Deploy the workstation VPN monitor](../vpn-monitor/README.md) using this repo's
tracked probe settings and shared encrypted sing-box outbounds/monitor tokens.
The sibling Go project supplies application source only. Its playbook provisions the loopback-only
web UI on 8081, a bearer-authenticated `vpn-monitor:8081` scrape on the monitoring
bridge, and **Monitoring / VPN monitor** (`/d/vpn-monitor`). Enable
`monitoring_vpn_monitor_enabled: true` on `remote_workstation` in private inventory
so ordinary monitoring deployments retain the scrape job. The app playbook installs
`secrets/vpn-monitor-token` before this monitoring playbook validates the opt-in.
The token directory is mounted read-only into Prometheus; secrets are not in YAML
or dashboard JSON. Existing dashboards, active VPN clients and metric history remain.

## Telegraf collectors

All monitored nodes use Telegraf 1.40.2. Workstation and amd64 VPS nodes use the Alpine
image; the 32-bit ARMv7 Pi uses `telegraf:1.40.2` (Debian), because the Alpine tag
does not publish ARMv7 images. One template,
`roles/monitoring_client/templates/telegraf.conf.j2`, supplies every agent's
configuration with its stable node hostname and optional endpoint source allowlist.
The workstation agent lives in the existing stack; remote agents live in the
separate `/srv/monitoring/telegraf` Compose project.

It collects host CPU, available memory, load/uptime, filesystem capacity, disk I/O,
and network counters, plus running Docker containers' CPU, memory, network, and
block-I/O metrics. Read-only host mounts supply real host data. `/proc/1/net` is
mounted over `/hostproc/net` so network counters come from the host's namespace,
not the agent's bridge interface. No host networking or privileged mode is needed.

**Security:** Telegraf runs as root and can read the host filesystem and access
the Docker socket. A `:ro` socket bind does **not** make the Docker API read-only;
that API is root-equivalent access. The image's privilege-dropping entrypoint is
bypassed intentionally. Do not allow untrusted changes to its configuration.

Deploy remote agents first with `deploy-clients.yml` (serial, one host at a time).
It never removes legacy exporters or uses the generic role's force-recreate/orphan
cleanup. Deploy the server with `deploy.yml` to switch Prometheus to the inventory's
Telegraf endpoints. After checking every dashboard query, run `retire-exporters.yml`:
it checks a successful scrape and 13 required metric families **for each node from
the actual Prometheus server**, verifies the old exporter images/Compose labels,
and saves root-readable rollback metadata and Compose files under
`/srv/monitoring/telegraf/legacy-*` before removing only the two exporter containers.
Existing legacy project directories, networks, images, and volumes are retained.
The server's previous configuration is archived under `~/deploy/ws-logs/backups/`.
A failed verification stops retirement; no stack-wide `down` or global orphan
cleanup is used.

**Monitoring / Nodes & Containers** supports both collectors. Queries prefer
Telegraf per node/filesystem/container and fall back to exporter metrics, retaining
old history until Prometheus retention expires. Native metric names are not
rewritten into fake `node_*` or `container_*` metrics. The separate test Telegraf
dashboard has been removed; use **Nodes & Containers** and **NVIDIA GPUs**.
One **Collector availability** panel replaces the separate host/container availability
panels: both use the same Telegraf endpoint. It checks scrape reachability, not the
health of each Telegraf input.

Container CPU is still expressed in cores in the shared dashboard (Docker CPU
percentage divided by 100). Container memory uses `docker_container_mem_usage`
directly: Telegraf already applies Docker CLI-style cache adjustment. Do not subtract
inactive file cache again or clamp the result; that double subtraction can create
artificial zeroes and spikes. Historical cAdvisor data still uses working-set bytes.
This is dashboard/alert coverage, not full metric-for-metric parity: non-Docker
cgroups and unused exporter collectors are not reproduced. Host network sums can
still double-count VPN traffic.

Verify after deployment:

1. Check `docker compose logs --tail=50 telegraf` in `~/deploy/ws-logs`.
2. Check `up{job="telegraf"}` is `1` for every active node, with no node-exporter or
   cAdvisor scrape targets remaining.
3. Check every shared dashboard panel for each node, and check the disk alert
   query still returns every node's writable root filesystem.

To roll back, restore the saved server configuration and restart Prometheus/Grafana.
For a remote host, use its retained legacy project directories and saved metadata
to recover the old image versions/settings, then run `docker compose up -d` only
in those exporter projects. Restore the corresponding Git/inventory configuration
before the next managed deployment. Do not delete metric history.

## Alerts

The node availability rule checks:

```promql
up{job=~"nodeexporter|telegraf", availability_alert="true"}
```

Each series below 1 for two minutes creates an alert for its `node`. Opt-in is
controlled by `monitoring_availability_alert` in the overlay; retired nodes do not
participate. An unreachable collector/network also triggers it; this is a
reachability check, not proof the machine is powered off. cAdvisor failure alone
does not page you. Missing all query data and evaluation failures generate Grafana
NoData/Error alerts, routed to Telegram too.

The **Disk space below 20% free** rule checks all monitored nodes, independently
of availability-alert opt-in. Each writable, non-empty filesystem with less than
20% available space for five minutes generates an alert identifying its node,
mountpoint, and device. It uses Telegraf's `disk_free / disk_total` for writable
filesystems (`mode="rw"`), or `node_filesystem_avail_bytes / node_filesystem_size_bytes`
on exporter nodes. Both exclude reserved blocks, `tmpfs`, `overlay`, and `squashfs`.
Telegraf's `path` label is normalized to `mountpoint`; read-only and zero-sized
filesystems are excluded. Evaluation remains once per minute.

Both rules route through **Monitoring Telegram**, including NoData/Error alerts.
After deployment, test that contact point in Grafana and check the Prometheus
targets. No test notification is sent by Ansible. Alerts in
`grafana/provisioning/alerting/rules.yml` must preserve node labels and cannot use
dashboard variables.

### Email warning when Telegram delivery fails

Enable Google 2-Step Verification, then create a dedicated **Grafana monitoring**
password at <https://myaccount.google.com/apppasswords>. Store its 16 characters
without spaces as Vault-backed `GF_SMTP_PASSWORD` in `external_vars.yml`, alongside
`GF_SMTP_USER`. Deployment enables Gmail SMTP on `smtp.gmail.com:587` with mandatory
STARTTLS and certificate verification. SMTP connects directly rather than using
Grafana's HTTP proxy; host routing/firewall rules must also allow it without VPN.

Prometheus scrapes `grafana:3000/metrics`. The **Telegram alert delivery failed**
rule observes org-1 `grafana_alerting_notification_requests_failed_total` counters
for Telegram integrations. Any failed attempt in the last 15 minutes generates an
email-only warning through **Monitoring Email**, evaluated once per minute.
The query also handles Grafana omitting zero counters, so the first failed request
is not missed. Other alerts stay on Telegram; original alerts are not forwarded.
The warning's NoData/Error alerts also follow its email route.

Independently, workstation Telegraf checks `https://api.telegram.org/` via
`http://host.docker.internal:20171` at startup and once per hour. It verifies TLS
and the expected 302 without following the redirect, using a token or sending a
message. **Nodes & Containers → Workstation → Telegram** shows the last result
regardless of the node filter. **Workstation Telegram connectivity failed** emails
if DOWN or STALE (no result in 65 minutes) persists for two minutes. Grafana
reads Prometheus each minute; these evaluations do not contact Telegram. A green
probe does not verify the bot token, chat permissions or message delivery.

An expired delivery failure window is not proof of recovery, so resolved emails
are disabled. Missing Grafana scrapes can hide delivery failures; verify
`up{job="grafana"} == 1`. A failed
workstation, Prometheus, Grafana, internet connection, or SMTP service cannot be
reported reliably by this same stack; that needs independent external monitoring.

After deployment:

1. In **Alerting → Contact points**, test **Monitoring Email** and check your inbox.
2. Verify Prometheus's `grafana` target and the **Workstation → Telegram** panel are UP.
3. During a controlled Telegram proxy outage, trigger a real, temporary Grafana
   alert routed to Telegram. Contact-point UI tests may bypass pipeline counters,
   so they are not an end-to-end fallback test.
4. Confirm **Telegram alert delivery failed** fires and arrives by email, restore
   the proxy, and remove the temporary alert. The warning clears after the rolling
   failure window expires; this does not establish Telegram recovery.

No notification is sent automatically by deployment. Never expose `/metrics`
publicly without appropriate access controls.

### VPN reachability

VPN protocol monitoring and its diagnostics live in the separate Go project
`github.com/akorzunin/vpn-monitor`. This stack manages host/container metrics,
not protocol probes. The standalone service exposes Prometheus metrics for
explicit integration; no VPN checker is deployed by this repository.

## Adding, disabling, and retiring nodes

`nt1`, `GE1` and blocked `ge2` are retired. GE2's VPN monitor allowlist is also
empty; the monitor is stopped and its inventory scrape opt-in is disabled.
In private `hosts`, remove a retired node from
`monitored_nodes`, add it to `retired_nodes`, and run the ordinary server `deploy.yml`
command above. This removes its scrape target and availability/disk alerts without
deleting Prometheus history or contacting the retired host. Keep private SSH and
backup records only for historical reference; do not redeploy its services.

`dyn1` was destroyed on 2026-11-01. Its shared SSH record and monitoring membership
were removed, workstation VPN probes were disabled in inventory, and this stack
was redeployed. OpenTofu does not reconcile monitoring membership automatically.
On future VM replacement, update the private connection and verified host pin,
then redeploy the collector and server. On deletion, remove the node from the
shared `hosts` inventory and redeploy the server.

For a fresh Debian/Ubuntu server, use the [automated node bootstrap](../../node/init.md):
it installs Docker/security updates/SSHGuard, saves SSH and monitoring inventory,
deploys Telegraf, updates this stack, and verifies the new scrape target.
The manual steps below remain useful for existing Docker hosts.

1. Add SSH details to the private `hosts` inventory.
2. Add the same host to `monitored_nodes` in that same `hosts` file.
3. Configure the metrics address, `monitoring_client_telegraf_port` if not 9273,
   and a non-empty `monitoring_telegraf_allowed_sources` list. Set
   `monitoring_availability_alert: true` if it should page you.
4. For a new Docker host, deploy Telegraf, then redeploy the monitoring server:

```sh
ansible-playbook -i ./hosts \
  --vault-password-file=.ansible_pass playbooks/ws-logs/deploy-clients.yml -l newnode

ansible-playbook -i ./hosts \
  --vault-password-file=.ansible_pass playbooks/ws-logs/deploy.yml
```

The client playbook requires sudo and, by default, Docker Compose. For an existing
Debian/Ubuntu amd64 host without Docker, set `monitoring_client_native: true` on
that inventory entry. The same client playbook installs checksum-pinned Telegraf
1.40.2 as a system service, with the same host metrics and source allowlist but
without Docker metrics. It does not install Docker or change VPN/firewall settings.
Availability and disk alerts apply normally. Do not run `retire-exporters.yml` on
native hosts: its verification requires Docker metric families.

The client role deploys Telegraf, not the old exporters; configure endpoint
restrictions in `hosts`. For an existing exporter
host, keep the old containers until server-side checks pass, then retire them:

```sh
ansible-playbook -i ./hosts \
  --vault-password-file=.ansible_pass playbooks/ws-logs/retire-exporters.yml -l newnode
```

The retirement playbook supports the existing single-file Compose projects;
back up multi-file legacy projects manually before attempting their migration.

Dashboards discover new nodes automatically. The Nodes & Containers selector uses
currently reported scrape targets rather than historical label values; **All** expands
to those discovered nodes, so retired nodes' retained metrics are not selected.
Reload the dashboard after deployment to refresh its node list.
Use `monitoring_enabled: false` to stop scraping a host, or move it to `retired_nodes`.
Redeploy the server afterward.
This intentionally stops availability alerts for the removed node; it does not
uninstall its exporters or other services.

Changing the old per-node jobs to shared jobs creates new label sets/time series.
Old metrics keep their old labels until retention expires; the new dashboards
won't show pre-migration history. Stable `node` labels survive later address changes.

## Editing and validating

Edit the combined dashboard in `grafana/dashboards/nodes.json`, not the old per-node
JSONC template. It keeps the `monitoring-nodes` UID so existing node dashboard links
continue to work. One node selector filters both exporter and container metrics.
The searchable **Container** dropdown lists containers on the selected nodes from
both Telegraf and cAdvisor. Open it, type a name, and select one or several containers
to filter all four container charts and their legends; **All** restores every container.
Host charts are unaffected. The list discovers currently reported containers, not
containers that only exist in historical data. Search lives in this dashboard filter,
not inside individual legends.
A shared crosshair marks the hovered timestamp across charts. Node panels include
filesystem utilization (%), available disk space (automatically scaled to GiB/TiB),
1/5/15-minute load averages, and logical CPU count. Available space excludes blocks
reserved for root. Container charts are full-width with right-side table legends
sorted by latest non-null value, highest first. Click the value-column header to
change sorting; legend values reflect the end of the selected time range, not the
hovered timestamp.

The **Monitoring / NVIDIA GPUs** dashboard lives in `grafana/dashboards/nvidia.json`
with UID `monitoring-nvidia`. Its node selector discovers only GPU exporter targets
(currently `workstation`). It shows exporter availability, GPU utilization, used/total
VRAM, temperature, power draw/limit, fan speed, and graphics/memory clocks. Legends
include node and GPU UUID so multiple GPUs stay distinct. Ratio metrics use 0–1
percentage units; memory and clocks are already exported in bytes and Hz. Unsupported
hardware metrics remain **No data**, not zero.

To restore the GPU dashboard after the IaC migration, run the ordinary server
`deploy.yml` command above, **without** `monitoring_replace_ui=true`. No exporter
or Compose changes are required. Then open **Monitoring / NVIDIA GPUs** and check
`up{job="nvidia-gpu-exporter", node="workstation"}` in Prometheus if panels are empty.

Provisioned dashboards are read-only; use a temporary UI copy for experiments and
export changes back to Git. Removed Git dashboard files are deleted from the managed
server directory on deployment. An ordinary deployment removes the old provisioned
Containers dashboard; no `monitoring_replace_ui=true` is needed for this merge.

Local checks (Python uses Ansible's existing Jinja2/PyYAML dependencies):

```sh
python3 -m unittest discover -s playbooks/ws-logs/tests -v
ansible-playbook -i ./hosts \
  playbooks/ws-logs/deploy-clients.yml --syntax-check
```

## Restoring the Grafana backup

On the workstation, in the existing stack directory, stop Grafana, move the failed
state aside, and restore the archive. Keep the backup directory itself untouched:

```sh
cd ~/deploy/ws-logs
backup="$PWD/backups/grafana-<timestamp>.tar.gz"
docker compose stop grafana
sudo mv grafana_data "grafana_data.failed-$(date +%s)"
# If present, move new provisioning aside so it cannot overwrite restored state.
if [ -d grafana ]; then mv grafana "grafana.failed-$(date +%s)"; fi
sudo tar -xzf "$backup" -C "$PWD"
docker compose up -d --force-recreate
```

An off-server `.tar.gz.vault` backup must first be decrypted on the controller
with the same Vault password file, then transferred securely to the workstation:

```sh
ansible-vault decrypt --vault-password-file=.ansible_pass \
  --output=/private/directory/grafana-backup.tar.gz /path/to/grafana-backup.tar.gz.vault
```

Treat the decrypted archive as sensitive and remove it after restoration.

The restored Compose/configuration comes from before migration. Keep the failed
state until you have verified the restored dashboards, alerts, and notification
routing. Restoring a later managed backup also restores its provisioning files.
