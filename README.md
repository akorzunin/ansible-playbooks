# My collection of ansible playbooks

## Add a server

See [the automated node bootstrap](node/init.md). Run once, enter the node name,
address and root password; it sets up key-only sudo access, Docker, SSHGuard,
security updates and the existing monitoring stack. Each node gets a dedicated
Vault-encrypted SSH key in private `hosts`, usable from another trusted controller
with the inventory and Vault password (Ansible Core 2.19+ and OpenSSH required).
The updated dotfiles `ssh-sel.nu` also supports these portable identities.

```sh
ansible-playbook --vault-password-file=.ansible_pass \
  -i ./hosts node/init_node.playbook.yaml
```

## Monitoring as code

See [the monitoring migration and deployment guide](playbooks/ws-logs/README.md).
Monitoring membership and scraper allowlists live alongside SSH settings in the
private `hosts` inventory; `hosts.example.yml` shows the monitoring sections.
Grafana's public environment defaults are tracked in `playbooks/ws-logs/grafana.env.j2`;
credentials come from the existing `external_vars.yml`. No separate monitoring
inventory or controller-local `.env` is required.

## Workstation GPU reliability

See the [NVIDIA cgroup permission fix](playbooks/nvidia-runtime/README.md) for
persistent device links and explicit Jellyfin/ARR GPU mappings. This prevents
systemd reloads from revoking access without restarting the Docker daemon.

## Workstation proxy

[sing-box with relayed `dyn1-vless`](playbooks/sing-box/README.md) serves existing clients
on port `20171` and provides `http://proxy:20171` on the `outbound-proxy` network.

## Budget VPN experiment

See [the Cherry Servers/OpenTofu trial guide](infra/cherry-vpn/README.md) for
credential setup, price guardrails, a disposable SSH proxy and regional probes.
[dyn1](node/dyn1/README.md) is an Amsterdam VPN exit with floating IPv4 ingress.
Before deleting [dyn2](node/dyn2/README.md), follow the [DWMan migration and
retirement runbook](infra/cherry-vpn/LIFECYCLE.md#move-dwman-test-and-retire-dyn2).
Published client profiles and the workstation proxy are configured independently.
GE2 is blocked: its host monitoring and VPN probes are retired, and
all GE2 routes plus `aurora-vless` are removed from generated profiles.
Private URLs/tokens are unchanged; refresh enrolled clients. The reusable
[`vpn_node` role](roles/vpn_node/README.md) remains available for verified nodes.
See the [dynamic-node guide](infra/cherry-vpn/README.md) and
[controller handoff instructions](infra/cherry-vpn/README.md#encrypted-state-and-controller-handoff).
The updated **[Ansible lifecycle](infra/cherry-vpn/LIFECYCLE.md)** supports
`-e dyn_node=dyn1` / `dyn2` / etc., isolated state and optional region selection.
It publishes provider-independent `dynN-*` choices without Hysteria or
VLESS-over-Naïve, and checks direct VLESS UDP/STUN. Destruction requires an
explicit surviving exit, not GE2.

## Setup

**If upgrading an existing controller**, consolidate its old monitoring overlay
into shared `hosts` once (uses PyYAML from your Ansible installation):

    python3 playbooks/ws-logs/migrate-inventory.py

This preserves SSH records, Vault ciphertext and monitoring settings, keeps a
mode-0600 backup beside the shared inventory, and renames legacy monitoring block
markers so bootstrap cannot overwrite SSH identities. Overlapping top-level YAML
groups require a manual merge; the script refuses to drop settings. Verify the
result, archive the old `monitoring.inventory.yml`, and use only `-i ./hosts`.
The old `playbooks/ws-logs/.env` is no longer read: Grafana credentials are reused
from `MONITORING_GRAFANA_ADMIN_USER` / `MONITORING_GRAFANA_ADMIN_PASSWORD` in
`external_vars.yml`. Keep any customized non-secret defaults in the tracked
template instead.

**For existing local private service inputs**, migrate them into Dropbox once:

    ./install.sh --migrate

This moves local input files into Dropbox and replaces them with symlinks, so
subsequent changes are synced too. It checks all inputs first, refuses conflicting
shared copies, and only adopts an existing shared copy when byte-identical. It
never overwrites different files or replaces different/broken symlinks. Newly
migrated files are mode 0600 and new directories are mode 0700. Environment files
contain plaintext credentials: use only your trusted private Dropbox account.

**On another controller**, wait for Dropbox to finish syncing, then link the inputs:

    ./install.sh

The script checks `~/Dropbox/ssh` and the Termux path
`~/storage/shared/Dropbox/ssh`. Set `DROPBOX_SSH_DIR` to use another path (also
supported with `--migrate`). Default installation never moves existing local
files; it tells you to migrate or reconcile them instead.

| Repository input | Path relative to Dropbox `ssh/` |
| --- | --- |
| `hosts`, `external_vars.yml` | Same names (required) |
| `playbooks/3proxy/users.env` | `playbooks/3proxy/users.env` |
| `playbooks/duckdns-ui/.env` | `playbooks/duckdns-ui/.env` |
| `playbooks/wake-on-lan/computers.txt` | `playbooks/wake-on-lan/computers.txt` |
| `infra/cherry-vpn/cherry-token.vault`, `terraform.tfvars` | `cherry-vpn/cherry-token.vault`, `cherry-vpn/terraform.tfvars` |

Legacy service inputs are optional; missing ones are reported, not generated from
examples. Recover absent legacy inputs from your existing deployment/backups if
you use those services; the installer cannot reconstruct their credentials.
Node bootstrap and monitoring need only the shared `hosts`, `external_vars.yml`
and separately supplied Vault password.

When the Dropbox `cherry-vpn/` directory exists, both Cherry inputs must be present;
without that directory, Ansible-only setup still works. Migration can also create
it from existing local Cherry inputs. Tracked Vault ciphertext comes with the Git
checkout. Generated VPN profiles/keys, provider caches and plans remain local and
can be regenerated; none are copied by the installer. Use one active controller
at a time and wait for sync before switching.

For OpenTofu, also follow the [controller handoff checklist](infra/cherry-vpn/README.md#dropbox-inputs-and-switching-controllers):
install OpenTofu, regenerate local SSH keys/project inputs, then run
`bash infra/cherry-vpn/tofu.sh restore-state` to copy the synced encrypted Dropbox
snapshot locally. Run `bash infra/cherry-vpn/tofu.sh backup-state` after operations
on the old machine and wait for sync before switching. Use only one machine at a
time. The installer itself does not provision infrastructure or copy state.

Securely transfer the existing Vault password to `.ansible_pass` on each trusted
controller (plaintext password file, not a Vault-encrypted file). Keep it out of
Dropbox and Git, separate from the encrypted secrets:

    chmod 600 .ansible_pass

Check connection to all hosts

    ansible all -i ./hosts -m ping --vault-password-file=.ansible_pass

## Create new secret

    ./encrypt-var.py

Prompts for an Ansible variable key, then opens your editor via `ansible-vault
create`. Enter the value (multiline supported), save and close the editor; the
script encrypts it using `.ansible_pass` and inserts or replaces that scalar in
`external_vars.yml`. Set `EDITOR` to choose the editor, for example
`EDITOR=nvim ./encrypt-var.py`.

Requires `ansible-vault` and Python's PyYAML (provided with Ansible). Unrelated
entries/comments and the shared-file symlink are preserved. Vault manages its
temporary plaintext editor file; the script cleans up the temporary encrypted
file. Run on one controller at a time. Optional paths: `--vars-file PATH` and
`--vault-password-file PATH`.

    caddy hash-password --algo=argon2 --plaintext=amogus

## Run playbook

    ansible-playbook --vault-password-file=.ansible_pass ./playbooks/playbook_name.yaml -i ./hosts -l host_name

Run playbook locally

    ```sh
    ansible-playbook --vault-password-file=.ansible_pass ./playbooks/playbook_name.yaml -i localhost, -c local
    ```

Install the local hooks with `uvx prek install`. They lint staged YAML and
check staged text files for literal public IPv4 and IPv6 addresses. Keep server
IPs in private inventory and use documentation ranges in examples. The IP check
allows private and other non-public ranges, plus the approved public DNS resolver
addresses. CI runs the hooks against all tracked files. Changed-file linting can
miss issues caused by shared role or configuration changes; use the full-repo
check below when needed.

Ansible-lint runs offline, so install collections first:

```sh
python -m unittest discover -s tests -p 'test_*.py'
ansible-galaxy collection install -r requirements.yml
```

Run the ansible-lint hook against all tracked YAML files locally:

```sh
uvx prek run ansible-lint --all-files
```

Or run all hooks against the full repo, as CI does:

```sh
uvx prek run --all-files
```

The isolated hook uses collections in `~/.ansible/collections`, not the system
Python installation. If Galaxy skips a collection because it is installed only
system-wide, rerun the install command with `--force` to install a user-local copy.
