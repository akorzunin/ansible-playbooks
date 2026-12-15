# dyn2: DWMan test and VPN

`dwman-test` uses **https://test-dwman.duckdns.org** on dyn2's **primary**
IPv4. Caddy binds that address on 80/443 and proxies to `127.0.0.1:8088`.
Naïve owns 80/443 on the **floating** address. Keep floating ingress enabled;
do not enable `vpn_node_shared_https` or use wildcard Caddy listeners here.
Rotating VPN ingress must not change the service DNS record or CI address.

## Rebuild HTTPS

Use the `test` branch of `akorzunin/dwman` checked out alongside this repo.
Its `deploy/prepare-https.yml` stages Compose, certificate directories and
`config/sites/dwman-test.caddy`. Then deploy the primary-address listener here:

```sh
(cd ../dwman/deploy && ansible-playbook -i ../../ansible-playbooks/hosts \
  --vault-password-file ../../ansible-playbooks/.ansible_pass prepare-https.yml \
  -e migration_destination=dyn2 -e migration_prepare_https=true)
ansible-playbook -i hosts --vault-password-file .ansible_pass \
  node/dyn2/prepare-dwman-test.yaml
```

The DWMan repo owns app deployment, migration and GitHub Actions. Its `test`
environment needs `SERVER_GROUP=dyn2`, the stable URL, port 8088 and a scoped
inventory with dyn2's applied SSH pin (`infra/cherry-vpn/nodes/dyn2/private/known_hosts`).
Never upload the shared inventory or the controller's proxy settings.

## Migration from dyn1 (2026-12-15)

Moved only `dwman-test` to `88.216.208.210`. The stopped source and restored
DB hashes matched, and the destination retained the exact `sha-df6f590` image
by digest. The complete data archive was compared before startup. A verified
Vault snapshot is in `.ansible/dwman-dyn2/` and the local Dropbox folder
`~/Dropbox/ssh/dwman/migrations/` (remote sync not verified):

```text
test-09dff3aa46f338477000f5bec5898e3e43f799ba00956c6d9219f9b2b69a230a.tar.vault
```

GitHub's `test` environment now targets dyn2 and CI is enabled again. The dyn1
VM has been deleted. Verify the next Actions deployment against dyn2.
HTTPS health, the frontend, authenticated user list and
Spotify redirect to the unchanged `/get_token` callback passed. Browser login,
playlist saving and Telegram delivery still need an end-to-end check.

## Data safety

Before replacing or deleting dyn2, migrate the app and verify the new target.
The live data directory is `/srv/deploy/dwman-test/data/`. Never run two copies:
they share Telegram credentials and Spotify refresh tokens. For rollback, stop
the current writer and reconcile the latest data **before** starting another.
