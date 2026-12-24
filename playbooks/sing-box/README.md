# Reusable sing-box proxy

Replaces V2RayA and its obsolete NT1 SSH tunnel with the pinned sing-box 1.14.4
container, following the migration in `../aurora-devops/playbooks/sing-box/`.
The default **`dyn1-vless`** exit on `remote_workstation` goes through the
[workstation relay](../sing-box-configs/README.md#workstation-hops)
via `host.docker.internal:443`. The relay currently carries dyn1 over SSH. This
reuses its existing session when direct TCP/8443 and new SSH sessions stall.
There is no direct fallback. A relay restart can lose the working SSH session;
verify fresh connectivity before restarting or republishing it. Redeploy this
proxy after ingress rotation: it uses a snapshot of the exit address.
No TUN, host routing changes, panel, host networking or NET_ADMIN are needed.

## Credentials

The playbook selects exactly one unchained VLESS exit tagged `dyn1-vless` from
`sing_box_secrets.extra_outbounds` in
`playbooks/sing-box-configs/secrets.vault.yaml`. UUID, server, TLS/Reality and flow
settings are reused unchanged. No credentials need copying into `external_vars.yml`.
The workstation also needs `workstation-vless-hop` in the same Vault and a
running relay permitting the selected exit on port 8443. Only the relay's dial
address changes; its SNI and REALITY settings are preserved. Other hosts and
other exit tags use direct VLESS by default. Set `-e sing_box_use_relay=false`
to use direct dyn1 again. Missing, duplicate, non-VLESS or already chained
(`detour`) outbounds are rejected before cutover. To rotate credentials, edit
that Vault and redeploy; republish the remote profiles separately if those
clients should receive the new credentials too.

## Deploy

From the repository root:

```sh
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  playbooks/sing-box/deploy.yaml
```

By default only `remote_workstation` is targeted. To deploy to another inventory
host (or group), explicitly override `sing_box_hosts`:

```sh
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  playbooks/sing-box/deploy.yaml -e sing_box_hosts=other_host \
  -e sing_box_outbound_tag=dyn2-vless
```

Other hosts need Docker with Compose, Docker access for `ansible_user`, sudo to
create the deployment directory, and ports 20170/20171 available (or held by the
legacy containers this playbook migrates). They receive the same listeners,
network and container names; use only one deployment per host. `--limit` can
narrow the selected hosts but cannot expand the default workstation target.

`--check` is deliberately refused because cutover requires live verification.
The playbook:

1. Pulls the pinned image, stages a private config, runs `sing-box check` with
   that image and validates Compose **before** stopping anything.
2. Records the states of `v2raya`, `v2raya-ssh-socks` and `sing-box`, backs up
   changed active files, then stops any running legacy proxy/tunnel containers.
3. Starts sing-box, force-recreating it when configuration changes to remount
   atomically replaced bind-mounted files.
4. Requires a certificate-validated HTTPS request through `127.0.0.1:20171`
   to succeed. Override `sing_box_health_url` with a trusted 200/204 endpoint if
   necessary. On activation failure, removes the replacement, restores backed-up
   files and restarts only previously running containers (legacy tunnel first).

Deployment files and secret-bearing rollback copies live in the owner-only
`/srv/deploy/sing-box/` directory. The container runs without capabilities as
the deploying user's numeric UID/GID with a read-only filesystem.

## Existing clients

- HTTP/SOCKS mixed proxy: `127.0.0.1:20171` from the workstation.
- Existing app containers: **`http://host.docker.internal:20171`**, unchanged.
- Containers on the external `outbound-proxy` network: `http://proxy:20171`.
  Move any clients using the old `v2raya-proxy` network and `v2raya` alias before
  cutover. Retain that network until the new proxy passes verification.
- Dedicated SOCKS listener: port `20170`, preserving the live workstation listener.

Unlike Aurora's loopback-only publish, both ports remain published on host
interfaces for existing Docker host-gateway, VM and LAN clients. These are
**unauthenticated proxies**: keep them restricted to trusted clients by the
host/router firewall; do not forward them from the Internet. Docker-published
ports may bypass ordinary host firewall rules. The old management port `2017`
is not exposed.

This deployment does not modify the controller's native sing-box service, TUN,
remote-profile subscription or the profile publisher. Published platform defaults
remain independent of this deployment's selected outbound.

## dyn2 cutover (2026-12-15)

The workstation switched from `cherry-vless` (dyn1) to `dyn2-vless`. HTTPS
through both host listeners and an HTTP request via `proxy:20171` from another
container returned dyn2's primary egress IP. The old network had no other
members and was removed after verification. Recreate it with `docker network
create v2raya-proxy` before restoring a Compose backup that references it.

## Historical Cherry cutover (2026-11-16)

Deployed `cherry-vless` to `remote_workstation`, replacing its live `ge2-vless`
configuration. The deployment HTTPS gate passed; subsequent certificate-validated
HTTPS requests passed through both HTTP port 20171 (Cloudflare 200) and SOCKS
port 20170 (Google 204). Existing app endpoints are unchanged. These checks do
not establish long-term stability or application/UDP behavior.

## Historical GE2 cutover (2026-11-11)

Aurora VLESS was reported blocked and GE1 down. Isolated containers using the
pinned image on the workstation verified both `ge2-vless` and
`ge2-vless-via-naive` against Google HTTPS (204) and Cloudflare HTTPS (200), with
the expected GE2 egress IP. Direct VLESS was selected by preference and deployed;
both existing HTTP and SOCKS listeners then passed HTTPS with the same GE2 egress.
The Naïve chain remains a tested alternative, not an automatic fallback. These
checks do not establish long-term stability or application/UDP behavior.

## Verify / rollback

On the workstation:

```sh
cd /srv/deploy/sing-box
docker compose -p workstation-sing-box ps
curl --noproxy '' -x http://127.0.0.1:20171 -I https://www.gstatic.com/generate_204
curl --noproxy '' --socks5-hostname 127.0.0.1:20170 -I https://www.gstatic.com/generate_204
```

The stopped legacy containers, `/srv/deploy/v2raya/` files and `/etc/v2raya/` data
are retained for rollback; the legacy NT1 route is still blocked. To restore the
old deployment, stop sing-box **first**, then start only the legacy containers
that were previously running:

```sh
cd /srv/deploy/sing-box
docker compose -p workstation-sing-box down
docker start v2raya-ssh-socks v2raya  # omit the tunnel if it was not present
```

Do not rerun the legacy playbook or start V2RayA alongside sing-box: their ports
conflict. For a later sing-box config rollback, restore the desired private
`config.json` backup and run `docker compose -p workstation-sing-box up -d --force-recreate`.

## Checks

```sh
python -m unittest discover -s playbooks/sing-box -p 'test_*.py' -v
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  playbooks/sing-box/deploy.yaml --syntax-check
SING_BOX_UID=$(id -u) SING_BOX_GID=$(id -g) \
  docker compose -f playbooks/sing-box/compose.yaml config -q
uvx prek run --all-files
```

Pinned-image config tests run when that image is cached locally, otherwise skip.
