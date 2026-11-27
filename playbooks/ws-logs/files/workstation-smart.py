#!/usr/bin/env python3
"""Read the workstation's boot and data disks into Telegraf's textfile input."""

import json
import subprocess
import sys
import time
from pathlib import Path


OUTPUT = Path("/var/lib/workstation-smart/metrics.line")
MOUNTS = {"root": "/", "storage": "/mnt/storage"}


def device_for(mount):
    source = subprocess.check_output(
        ["findmnt", "--fstab", "--evaluate", "--mountpoint", mount, "-n", "-o", "SOURCE"],
        text=True, timeout=10,
    ).strip()
    device = Path(source).resolve(strict=True)
    kind, *parent = subprocess.check_output(
        ["lsblk", "-ndo", "TYPE,PKNAME", str(device)], text=True, timeout=10,
    ).split()
    if kind == "part" and parent:
        return f"/dev/{parent[0]}"
    if kind == "disk":
        return str(device)
    raise ValueError(f"Unsupported block device type: {kind}")


def measurements(data, status):
    # Bits 0–2 mean invocation, device-open or command/checksum failure.
    if status < 0 or status & 0b111:
        raise ValueError(f"smartctl could not complete the read (exit {status})")
    yield "health_failed", int(not data["smart_status"]["passed"] or bool(status & 0x18))
    yield "self_test_failed", int(bool(status & 0x80))
    yield "ata_error_count", data["ata_smart_error_log"]["summary"]["count"]
    for attribute in data["ata_smart_attributes"]["table"]:
        name = {5: "reallocated", 187: "uncorrectable", 197: "pending", 198: "offline_uncorrectable",
                199: "crc_error_count"}.get(attribute["id"])
        if name:
            yield name, attribute["raw"]["value"]
    for page in data.get("ata_device_statistics", {}).get("pages", []):
        for entry in page["table"]:
            if page["number"] == 7 and entry["offset"] == 8 and entry["flags"]["valid"]:
                yield "endurance_used_percent", entry["value"]
    if "current" in data.get("temperature", {}):
        yield "temperature_celsius", data["temperature"]["current"]


def main():
    lines = []
    success = True
    for disk, mount in MOUNTS.items():
        try:
            result = subprocess.run(
                ["smartctl", "-j", "-H", "-A", "-l", "devstat", "-l", "error", "-l", "selftest", device_for(mount)],
                capture_output=True, text=True, timeout=30, check=False,
            )
            sample = list(measurements(json.loads(result.stdout), result.returncode))
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            print(f"{disk} SMART collection failed: {error}", file=sys.stderr)
            success = False
            continue
        lines.extend(f"workstation_smart,disk={disk},check={key} value={value}i" for key, value in sample)
        lines.append(f"workstation_smart,disk={disk} collected_timestamp_seconds={int(time.time())}i")
    staging = OUTPUT.with_suffix(".tmp")
    staging.write_text("\n".join(lines) + "\n", encoding="utf-8")
    staging.chmod(0o644)
    staging.replace(OUTPUT)
    return 0 if success else 1


if __name__ == "__main__":
    sys.exit(main())
