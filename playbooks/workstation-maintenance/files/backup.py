#!/usr/bin/env python3
"""Collect the small, explicitly selected workstation recovery set."""

import os
import shutil
import sqlite3
import subprocess
import sys
import tarfile
from contextlib import closing
from pathlib import Path


def snapshot_database(source, destination):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=15)) as live,
        closing(sqlite3.connect(destination)) as snapshot,
    ):
        live.backup(snapshot)
        if snapshot.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise RuntimeError(f"SQLite snapshot failed integrity check: {source}")
    shutil.copystat(source, destination)
    stat = source.stat()
    os.chown(destination, stat.st_uid, stat.st_gid)


def main(workdir, home, owner):
    staging = workdir / "tree"
    staging.mkdir(mode=0o700)
    deploy = home / "deploy"
    monitoring = deploy / "ws-logs"
    kuma = deploy / "uptime-kuma"
    paths = [
        *map(Path, (
            "/etc/fstab", "/etc/ssh", "/etc/netplan", "/etc/systemd/system",
            "/etc/ufw", "/etc/docker", "/etc/default/grub",
            "/srv/deploy/caddy/Caddyfile", "/srv/deploy/caddy/compose.yaml",
            "/srv/deploy/caddy/caddy_data", "/srv/deploy/caddy/caddy_config",
            "/srv/deploy/sing-box", "/srv/deploy/sing-box-configs",
        )),
        home / ".ssh/authorized_keys",
        *(monitoring / file for file in (
            ".env", "compose.yml", "prometheus.yml", "telegraf.conf", "vector.yaml",
            "loki-config.yaml", "secrets", "grafana", "grafana_data/alerting",
        )),
        kuma / "data/db-config.json",
        deploy / "vpn-monitor/config.yaml",
        deploy / "vpn-monitor/data",
    ]
    # These host directories need not exist on a clean installation.
    optional = {Path("/etc/docker"), Path("/etc/ufw"), monitoring / "grafana_data/alerting"}
    subprocess.run(
        ["cp", "-a", "--parents", "--", *(path.relative_to("/") for path in paths
          if path not in optional or path.exists()), staging],
        cwd="/", check=True,
    )
    for source in (monitoring / "grafana_data/grafana.db", kuma / "data/kuma.db"):
        snapshot_database(source, staging / source.relative_to("/"))

    archive = workdir / "infra.tar.gz"
    subprocess.run([
        "tar", "--acls", "--xattrs", "-czf", archive, "-C", staging, "etc", "home", "srv",
    ], check=True)
    subprocess.run(["gzip", "-t", archive], check=True)
    with tarfile.open(archive, "r:gz") as tar:
        if not tar.getmember("srv/deploy/caddy/Caddyfile").isfile():
            raise RuntimeError("Archive has no regular Caddyfile")
    os.chmod(archive, 0o600)
    os.chown(archive, owner, -1)


if __name__ == "__main__":
    os.umask(0o077)
    main(Path(sys.argv[1]), Path(sys.argv[2]), int(sys.argv[3]))
