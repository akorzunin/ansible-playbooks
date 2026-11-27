# Workstation maintenance

Run from the repository root with the private inventory and Vault password:

```sh
ansible-playbook -i hosts --vault-password-file=.ansible_pass playbooks/workstation-maintenance/backup.yml
ansible-playbook -i hosts --vault-password-file=.ansible_pass playbooks/workstation-maintenance/boot.yml
```

The backup playbook does not stop services. It saves live Caddy configuration
and TLS state, proxy settings/profiles, selected host/access configuration,
monitoring configuration, VPN Monitor state, and online SQLite snapshots of
Grafana and Uptime Kuma. It does **not** save metrics/log history, images,
reinstallable plugins, Portainer state, other application data, or private
Ansible inputs already managed separately. Keep the inventory, Vault password
and IaC independently recoverable. Source paths are intentionally specific to
`local_workstation`; a missing required path fails the backup.

It uses private `/dev/shm` staging on both systems and verified SSH, checks the
SQLite snapshots and archive, and verifies an encryption/decryption round trip.
Only the encrypted archive is retained, on the controller in
`~/backups/local_workstation/` by default. Use a controller other than the machine
being backed up. No automatic deletion, cloud upload, or schedule is configured.

To inspect a backup in a private recovery directory:

```sh
umask 077
ansible-vault decrypt --vault-password-file=.ansible_pass --output /private/recovery/infra.tar.gz "$ARCHIVE"
tar -tzf /private/recovery/infra.tar.gz
```

Extract into a separate recovery tree first, not over `/`. Review configurations
and symlinks for the replacement host. Stop each affected service before
replacing its state; remove or move aside the old SQLite WAL/SHM files along with
the old database. Preserve ownership, permissions and private keys.

`boot.yml` stops and disables ZeroTier, leaving its package and identity intact
for rollback. It makes `/mnt/storage` optional to boot Ubuntu but mandatory to
start Docker. A missing data disk should leave SSH available and Docker offline,
including any monitoring running in Docker. After recovering the disk, mount it
and start Docker explicitly. The playbook validates the fstab/systemd changes
without unmounting the disk or rebooting. Reboot separately after verifying a
non-ZeroTier SSH path and making a backup.

Deploy only the workstation SMART changes to a running monitoring stack with:

```sh
ansible-playbook -i hosts --vault-password-file=.ansible_pass playbooks/ws-logs/deploy.yml --tags smart
```
