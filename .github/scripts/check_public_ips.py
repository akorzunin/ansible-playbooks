"""Flag public IP literals in repository text files without printing them."""

import ipaddress
from pathlib import Path
import re
import sys

IPV4 = r"(?:[0-9]{1,3}\.){3}[0-9]{1,3}"
# Match candidate tokens (IPv6 first for dotted tails); ipaddress validates them.
ADDRESS = re.compile(
    rf"(?<![\w.])(?P<ip>(?:[0-9a-f]{{0,4}}:){{2,7}}(?:{IPV4}|[0-9a-f]{{0,4}})(?!:)"
    rf"|{IPV4})(?!\w|\.\w)(?P<prefix>/[0-9]+)?",
    re.IGNORECASE | re.ASCII,
)
# Cloudflare and Google DNS used by the tracked proxy and client configs.
PUBLIC_DNS = {"1.1.1.1", "8.8.8.8", "8.8.4.4"}


def contains_public_ip(line):
    for match in ADDRESS.finditer(line):
        try:
            address = ipaddress.ip_address(match["ip"])
        except ValueError:
            continue
        if isinstance(address, ipaddress.IPv6Address):
            if address.is_site_local:
                continue
            address = address.ipv4_mapped or address
        if not address.is_global or address.is_multicast or address.is_reserved:
            continue
        if str(address) not in PUBLIC_DNS or match["prefix"]:
            return True
    return False


def main(paths):
    failed = False
    for path in map(Path, paths):
        try:
            with path.open(encoding="utf-8", errors="replace") as source:
                for number, line in enumerate(source, 1):
                    if contains_public_ip(line):
                        print(f"{path}:{number}: public IP address; use private inventory or a documentation address.")
                        failed = True
        except OSError as error:
            print(f"{path}: could not scan file: {error.strerror}", file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
