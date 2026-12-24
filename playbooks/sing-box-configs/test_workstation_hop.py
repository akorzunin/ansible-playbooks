"""Keep workstation forwarding policies aligned with generated profiles."""
import json
import re
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from jinja2 import Environment, StrictUndefined, UndefinedError
from jinja2.nativetypes import NativeEnvironment
import yaml

import generate


class WorkstationHopTests(unittest.TestCase):
    def test_reality_relay_allows_only_direct_dynamic_endpoints_and_denies_by_default(self):
        play = yaml.safe_load((generate.ROOT / 'workstation-vless.yaml').read_text())[0]
        env = NativeEnvironment()
        env.tests['match'] = lambda value, pattern: re.match(pattern, value)
        env.filters['combine'] = lambda defaults, overrides: defaults | overrides
        effective = env.from_string(play['vars']['relay_effective_carriers'])
        select = env.from_string(play['vars']['relay_destinations'])
        renderer = Environment(undefined=StrictUndefined)
        renderer.filters.update(to_nice_json=json.dumps)
        template = renderer.from_string((generate.ROOT / 'templates/workstation-vless.json.j2').read_text())
        relay = {'uuid': 'fixture', 'flow': 'xtls-rprx-vision',
                 'tls': {'server_name': 'relay.akorz.duckdns.org', 'reality': {'short_id': 'abcd'}}}
        ignored = [{'tag': 'dyn3-ssh', 'type': 'ssh'}, {'tag': 'ge2-vless', 'type': 'vless'},
                   {'tag': 'workstation-vless-hop', 'type': 'vless'},
                   {'tag': 'dyn2-vless', 'type': 'vless', 'detour': 'other'}]

        def render(exits, carriers=None, pin='192.0.2.10 ssh-ed25519 host-pin comment'):
            outbounds = ignored + exits
            return json.loads(template.render(relay=relay, workstation_reality_private_key='fixture',
                              relay_outbounds=outbounds, playbook_dir='/playbooks/sing-box-configs',
                              lookup=lambda plugin, path: pin, hostvars={'dyn1': {'ansible_host': '192.0.2.10'}},
                              relay_effective_carriers=effective.render(relay_carriers=carriers or {}),
                              relay_destinations=select.render(relay_outbounds=outbounds)))

        for address in ('192.0.2.1', '192.0.2.2', None):
            exits = [{'tag': 'dyn1-vless', 'type': 'vless', 'server': address}] if address else []
            config = render(exits, {'dyn1': 'direct'})
            inbound, = config['inbounds']
            self.assertEqual((inbound['listen'], inbound['listen_port']), ('127.0.0.1', 8443))
            self.assertEqual(inbound['tls']['reality']['handshake'], {'server': '127.0.0.1', 'server_port': 9443})
            allow = [{'network': 'tcp', 'port': 8443, 'ip_cidr': [address + '/32'],
                      'action': 'route', 'outbound': 'exit'}] if address else []
            self.assertEqual(config['route']['rules'], allow + [{'action': 'reject'}])

        carrier = {'tag': 'dyn1-naive', 'type': 'naive', 'server': 'vpn.example.org', 'server_port': 443,
                   'tls': {'enabled': True, 'server_name': 'vpn.example.org'}, 'username': 'test', 'password': 'fixture'}
        exits = [{'tag': f'dyn{i}-vless', 'type': 'vless', 'server': f'192.0.2.{i}'} for i in (1, 2)]
        direct = {'type': 'direct', 'tag': 'exit'}
        with self.assertRaises(UndefinedError):
            render(exits + [carrier])
        config = render(exits + [carrier], {'dyn1': 'naive', 'dyn2': 'direct'})
        self.assertEqual(config['outbounds'], [direct, {**carrier, 'server': '192.0.2.1'}])
        self.assertEqual(config['route']['rules'], [
            {'network': 'tcp', 'port': 8443, 'ip_cidr': ['192.0.2.1/32'], 'action': 'route', 'outbound': 'dyn1-naive'},
            {'network': 'tcp', 'port': 8443, 'ip_cidr': ['192.0.2.2/32'], 'action': 'route', 'outbound': 'exit'},
            {'action': 'reject'},
        ])
        ssh = {'tag': 'dyn2-ssh', 'type': 'ssh', 'server': '192.0.2.2', 'server_port': 2222,
               'host_key': ['pin'], 'private_key': 'fixture', 'user': 'vpnprobe'}
        first = {**ssh, 'tag': 'dyn1-ssh', 'server': '192.0.2.1'}
        default = render(exits + [first, ssh])
        primary = dict(first, server='192.0.2.10', server_port=22, host_key=['ssh-ed25519 host-pin'])
        self.assertEqual(default['outbounds'], [direct, primary, ssh])
        self.assertEqual(default['route']['rules'][0]['ip_cidr'], ['192.0.2.1/32'])
        self.assertEqual([rule['outbound'] for rule in default['route']['rules'][:-1]], ['dyn1-ssh', 'dyn2-ssh'])
        self.assertEqual(render(exits + [first], {'dyn2': 'direct'})['outbounds'], [direct, primary])
        self.assertEqual(render(exits + [first, ssh], {'dyn1': 'ssh'})['outbounds'], [direct, first, ssh])
        for pin in ('', '192.0.2.11 ssh-ed25519 stale', '192.0.2.10 ssh-rsa wrong', '192.0.2.10 ssh-ed25519'):
            with self.subTest(pin=pin), self.assertRaises(UndefinedError):
                render(exits + [first, ssh], pin=pin)
        with self.assertRaises(UndefinedError):
            render(exits + [dict(first, user='vpnadmin'), ssh])
        both = render(exits + [carrier, ssh], {'dyn1': 'naive'})
        self.assertEqual(both['outbounds'], [*config['outbounds'], ssh])
        self.assertEqual(both['route']['rules'][1]['outbound'], 'dyn2-ssh')
        self.assertEqual(render([], {'dyn1': 'ssh'})['route']['rules'], [{'action': 'reject'}])
        for extra in ([], [{**carrier, 'detour': 'other'}], [{**carrier, 'server_port': 80}],
                      [{**carrier, 'tls': {**carrier['tls'], 'insecure': True}}]):
            with self.assertRaises(UndefinedError):
                render(exits + extra, {'dyn1': 'naive', 'dyn2': 'direct'})
        with self.assertRaises(UndefinedError):
            render(exits + [first, {**ssh, 'host_key': []}])

    def test_no_ssh_exits_denies_forwarding_and_removes_key(self):
        play = yaml.safe_load((Path(__file__).with_name("workstation-hop.yaml")).read_text())[0]
        environment = NativeEnvironment()
        environment.filters.update(zip=zip)
        permit_open = environment.from_string(play["vars"]["hop_permit_open"]).render(hop_destinations=[])
        self.assertEqual(permit_open, "none")
        policy_task = next(t for t in play["tasks"] if "ansible.builtin.blockinfile" in t)
        policy = environment.from_string(policy_task["ansible.builtin.blockinfile"]["block"]).render(
            hop_user="sing-box-hop", hop_permit_open=permit_open)
        self.assertIn("PermitOpen none\n", policy)
        removal = next(t for t in play["tasks"] if t.get("ansible.builtin.file", {}).get("state") == "absent")
        self.assertEqual(removal["ansible.builtin.file"]["path"], "/home/{{ hop_user }}/.ssh/authorized_keys")
        self.assertEqual(removal["when"], "hop_destinations | length == 0")
        install = next(t for t in play["tasks"] if "ansible.builtin.copy" in t)
        self.assertEqual(install["when"], "hop_destinations | length > 0")
        validation = next(t for t in play["tasks"] if t["name"] == "Validate hop identity and forwarding destination")
        self.assertNotIn("hop_destinations | length > 0", validation["ansible.builtin.assert"]["that"])

    def test_both_allowlists_follow_published_direct_ssh_exits(self):
        play = yaml.safe_load((Path(__file__).with_name("workstation-hop.yaml")).read_text())[0]
        environment = NativeEnvironment()
        environment.filters.update(from_json=json.loads, zip=zip)
        connections = {kind: {"type": kind, "tag": kind} for kind in ("ssh", "naive", "vless")}
        connections["ssh"].update(server="192.0.2.1", server_port=22, host_key=["nt1-pin"])
        hop = {"type": "ssh", "tag": "workstation-hop", "server": "192.0.2.3", "server_port": 22123}
        cherry = {"type": "ssh", "tag": "cherry-ssh", "server": "192.0.2.2",
                  "server_port": 22, "host_key": ["cherry-pin"]}
        tokens = {platform: str(i) * 64 for i, platform in enumerate(generate.ORDERS)}
        with tempfile.TemporaryDirectory() as work, patch.object(generate.subprocess, "run"):
            for exits in ([cherry], []):
                with self.subTest(cherry_published=bool(exits)):
                    generate.generate(Path(work), connections, tokens, [hop, *exits])
                    profile = (Path(work) / "linux.json").read_text()
                    variables = {"playbook_dir": str(generate.ROOT),
                                 "sing_box_secrets": {"workstation_ssh_public_key": "ssh-ed25519 test"},
                                 "lookup": lambda *_args: profile}
                    for name in ("hop_destinations", "hop_permit_open"):
                        variables[name] = environment.from_string(play["vars"][name]).render(**variables)
                    expected = [connections["ssh"], *exits]
                    self.assertEqual(variables["hop_destinations"], expected)
                    key_task = next(t for t in play["tasks"] if "ansible.builtin.copy" in t)
                    key = environment.from_string(key_task["ansible.builtin.copy"]["content"]).render(**variables)
                    policy_task = next(t for t in play["tasks"] if "ansible.builtin.blockinfile" in t)
                    policy = environment.from_string(policy_task["ansible.builtin.blockinfile"]["block"]).render(
                        **variables, hop_user="sing-box-hop")
                    destinations = [f"{exit['server']}:{exit['server_port']}" for exit in expected]
                    self.assertIn("PermitOpen " + " ".join(destinations) + "\n", policy)
                    for destination in destinations:
                        self.assertIn(f',permitopen="{destination}"', key)
                    self.assertNotIn("192.0.2.3", key + policy)
                    self.assertNotIn("permitopen=\"*", key)
                    self.assertIn("MaxSessions 0", policy)
