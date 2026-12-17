from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

HOOK = Path(__file__).resolve().parents[1] / ".github/scripts/check_public_ips.py"
# Build public test literals at runtime so this file passes the hook itself.
PUBLIC_V4 = ".".join(("9", "9", "9", "9"))
PUBLIC_V6 = ":".join(("2001", "4860", "4860", "", "8844"))
RESOLVER = "1.1.1.1"


class CheckPublicIPsTest(unittest.TestCase):
    def scan(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "fixture.yaml"
            path.write_text(text, encoding="utf-8")
            return subprocess.run([sys.executable, str(HOOK), str(path)], capture_output=True, text=True)

    def test_reports_public_literals_without_printing_them(self):
        result = self.scan("\n".join((
            "allowed: 192.168.0.1",
            f"server: {PUBLIC_V4}.",
            f"url: https://[{PUBLIC_V6}]:443/health",
            f"network: {PUBLIC_V4}/24",
            f"mapped: ::ffff:{PUBLIC_V4}",
            "mapped_hex: " + "::ffff:" + ":".join(("909", "909")),
            f"network_v6: {PUBLIC_V6}/64",
            f"resolver_network: {RESOLVER}/24",
        )))
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(
            [line.split(": public IP")[0].rsplit(":", 1)[-1] for line in result.stdout.splitlines()],
            ["2", "3", "4", "5", "6", "7", "8"],
        )
        self.assertNotIn(PUBLIC_V4, result.stdout)
        self.assertNotIn(PUBLIC_V6, result.stdout)

    def test_allows_nonpublic_ips_approved_resolvers_and_versions(self):
        result = self.scan("""
            10.0.0.1 172.16.0.0/12 192.168.0.1 100.64.0.1 127.0.0.1 0.0.0.0
            192.0.2.1 198.51.100.5 203.0.113.1 224.0.0.1
            ::1 fd00::1 fe80::1%eth0 fec0::1 2001:db8::1 ff02::1 ::ffff:192.168.0.1
            1.1.1.1 8.8.8.8:53 8.8.4.4. v2.2.7.5
        """)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
