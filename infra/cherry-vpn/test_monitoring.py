"""Offline contracts for Cherry host monitoring (no cloud operations)."""
import json
from pathlib import Path
import shlex
import unittest

import jinja2
import yaml

ROOT = Path(__file__).resolve().parents[2]
PROJECT = Path(__file__).resolve().parent


class CherryMonitoringTests(unittest.TestCase):
    def test_monitoring_membership_is_persisted_in_shared_hosts(self):
        plays = yaml.safe_load((PROJECT / "monitoring.yaml").read_text())
        task = next(task for task in plays[1]["post_tasks"] if "ansible.builtin.blockinfile" in task)
        self.assertTrue(task["ansible.builtin.blockinfile"]["path"].endswith("/hosts"))
        block = task["ansible.builtin.blockinfile"]["block"]
        env = jinja2.Environment(undefined=jinja2.StrictUndefined)
        env.filters["to_json"] = json.dumps
        env.filters['quote'] = shlex.quote
        env.globals['lookup'] = lambda plugin, path: '192.0.2.10,akorz-dyn2.duckdns.org ssh-ed25519 fixture-key comment'
        defaults = yaml.safe_load((PROJECT / 'vars.yaml').read_text())
        context = dict(
            dyn_name="dyn2", inventory_hostname="dyn2", ansible_host="192.0.2.10",
            dyn_private="/checkout/infra/cherry-vpn/nodes/dyn2/private",
            ansible_ssh_common_args="-o StrictHostKeyChecking=yes -o UserKnownHostsFile=/checkout/infra/cherry-vpn/nodes/dyn2/private/known_hosts",
            monitoring_workstation_allowed_sources=["198.51.100.5/32"],
        )
        for name in ('dyn_shared_private', 'dyn_shared_host_pin', 'dyn_shared_ssh_args'):
            context[name] = env.from_string(defaults[name]).render(context)
        rendered = env.from_string(block).render(context)
        overlay = yaml.safe_load((ROOT / "hosts.example.yml").read_text() + "\n" + rendered)
        cherry = overlay["dyn2_monitoring"]["children"]["monitored_nodes"]["hosts"]["dyn2"]
        self.assertEqual(cherry["monitoring_node"], "dyn2")
        self.assertTrue(cherry["monitoring_availability_alert"])
        self.assertEqual(cherry["ansible_user"], "vpnadmin")
        self.assertEqual(cherry['ansible_ssh_private_key_file'], '~/.ssh/ansible-dyn/dyn2/private/ssh/admin')
        self.assertEqual(shlex.split(cherry['ansible_ssh_common_args']), [
            '-o', 'StrictHostKeyChecking=yes', '-o', 'UserKnownHostsFile=none', '-o', 'GlobalKnownHostsFile=none',
            '-o', 'KnownHostsCommand=/bin/echo 192.0.2.10,akorz-dyn2.duckdns.org ssh-ed25519 fixture-key',
        ])
        self.assertNotIn("cherry_probe", overlay)

    def test_verification_requires_host_and_container_metrics(self):
        plays = yaml.safe_load((PROJECT / "monitoring.yaml").read_text())
        query = plays[-1]["tasks"][0]["vars"]["dyn_monitor_query"]
        self.assertIn('up{job="telegraf",node="{{ dyn_name }}"}', query)
        self.assertIn('mem_total{job="telegraf"}', query)
        self.assertIn('docker_container_mem_usage{job="telegraf"}', query)
        self.assertNotIn("vpn_probe", query)

    def test_full_deployment_includes_monitoring(self):
        plays = yaml.safe_load((PROJECT / "deploy.yaml").read_text())
        self.assertEqual(plays[-1]["ansible.builtin.import_playbook"], "monitoring.yaml")


if __name__ == "__main__":
    unittest.main()
