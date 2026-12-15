# dyn1: VPN and stopped DWMan test fallback

On 2026-12-15, `dwman-test` moved to [dyn2](../dyn2/README.md) with its URL
unchanged. The dyn1 container is stopped. Do not start it or restore its stale
snapshot over dyn2. Keep the shared router configuration for rollback until
this node is retired. The workstation proxy now uses `dyn2-vless`; use the
[dynamic lifecycle](../../infra/cherry-vpn/LIFECYCLE.md) to retire dyn1 from
shared profiles and monitoring separately.

## Historical ge2 → dyn1 migration

On 2026-11-23, `dwman-test` moved from ge2 to dyn1:
**https://test-dwman.duckdns.org** → `88.216.92.104`, backend loopback port 8088.
Application Compose, migration and GitHub environment handoff belong to the
sibling DWMan repository (`deploy/README.md` and `deploy/migration-2026-11-23.md`).
Only the test instance moved. Ge2's old test container is stopped and its data
retained. Never start both: they share Telegram credentials and may diverge.

## Persistent shared HTTPS

- `vpn.yaml` is loaded automatically by `infra/cherry-vpn/deploy.yaml` after
  administrator bootstrap. Keep it when redeploying/rebuilding this node.
- `caddy/Caddyfile` is the site-only input to the existing combined Caddy/layer4
  router. It imports `/etc/caddy/sites/*.caddy` on the node.
- DWMan stages `/srv/deploy/caddy/config/sites/dwman-test.caddy`.
- Shared Caddy owns TCP 80/443; the Naïve hostname passes through to loopback
  8444 (HTTP/ACME backend 8089). VLESS stays on public TCP 8443.
- Existing certificates, SSH, VLESS and VPN credentials/profile URLs were retained.
  No cloud provisioning or VPN profile publication was needed for the migration.
- The original dedicated VPN Compose is retained on the node at
  `/srv/deploy/vpn-node/compose.pre-dwman.yaml`. Do not restore it while shared
  Caddy is listening on 80/443; stop the router first and plan application downtime.

Naïve/VLESS HTTPS and expected-egress checks, plus VLESS UDP/STUN against
Cloudflare and Google, passed after activation. These are functional smoke tests.

Normal dynamic-node lifecycle procedures still apply; app migration does not
replace encrypted-state recovery, verified administrator pins or lifecycle review.
Before deleting dyn1, verify the active instance, backup and GitHub deployment
target on dyn2. Do not delete the only current DB copy.
