"""Offline dynamic-profile naming, retirement and legacy migration contracts."""
import copy
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import generate

PROJECT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('dynamic_registration', PROJECT / 'register-node.py')
registration = importlib.util.module_from_spec(spec)
spec.loader.exec_module(registration)
spec = importlib.util.spec_from_file_location('dynamic_checks', PROJECT.parents[1] / 'roles/vpn_node/files/check.py')
checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(checks)


def outbounds(node):
    return [{'type': kind, 'tag': node + '-' + kind} for kind in ('ssh', 'naive', 'vless')]


class DynamicProfilesTests(unittest.TestCase):
    def setUp(self):
        self.tokens = {platform: 'a' * 64 for platform in generate.ORDERS}
        self.data = {'sing_box_secrets': {
            'connections': {}, 'tokens': self.tokens,
            'extra_outbounds': outbounds('cherry') + outbounds('dyn2'),
            'default_outbound': 'cherry-vless',
        }}

    def test_atomic_dyn1_migration_preserves_other_nodes_tokens_and_defaults(self):
        original = copy.deepcopy(self.data)
        for suffix, expected in [('vless', 'vless'), ('naive', 'naive'), ('ssh', 'ssh'),
                                 ('hysteria2', 'vless'), ('vless-via-naive', 'vless')]:
            data = copy.deepcopy(original)
            data['sing_box_secrets']['default_outbound'] = 'cherry-' + suffix
            merged = registration.merge(registration.migrate_cherry(data, 'dyn1'), 'dyn1', outbounds('dyn1'))
            secrets = merged['sing_box_secrets']
            self.assertEqual(secrets['default_outbound'], 'dyn1-' + expected)
            self.assertEqual(secrets['tokens'], self.tokens)
            self.assertEqual(secrets['extra_outbounds'], outbounds('dyn2') + outbounds('dyn1'))
            self.assertEqual(registration.merge(registration.migrate_cherry(merged, 'dyn1'), 'dyn1', outbounds('dyn1')), merged)
        self.assertEqual(self.data, original)
        self.assertEqual(registration.migrate_cherry(self.data, 'dyn2'), self.data)
        data = copy.deepcopy(original)
        data['sing_box_secrets']['default_outbound'] = 'dyn2-vless'
        merged = registration.merge(registration.migrate_cherry(data, 'dyn1'), 'dyn1', outbounds('dyn1'))
        self.assertEqual(merged['sing_box_secrets']['default_outbound'], 'dyn2-vless')

    def test_dynamic_retired_choices_are_rejected_and_old_default_is_repaired(self):
        for suffix in ('hysteria2', 'vless-via-naive'):
            data = copy.deepcopy(self.data)
            data['sing_box_secrets']['default_outbound'] = 'dyn2-' + suffix
            merged = registration.merge(data, 'dyn2', outbounds('dyn2'))
            self.assertEqual(merged['sing_box_secrets']['default_outbound'], 'dyn2-vless')
            with self.assertRaises(ValueError):
                registration.merge(data, 'dyn2', outbounds('dyn2'), 'dyn2-' + suffix)
        with self.assertRaises(ValueError):
            registration.merge(self.data, 'dyn2', outbounds('dyn2') + [{'type': 'hysteria2', 'tag': 'dyn2-hysteria2'}])

    def test_generator_and_checker_do_not_recreate_dynamic_naive_chain(self):
        dynamic = outbounds('dyn2')
        self.assertEqual(checks.connections(dynamic, 'dyn2'), dynamic)
        self.assertIn('ge2-vless-via-naive', [o['tag'] for o in checks.connections(outbounds('ge2'), 'ge2')])
        with tempfile.TemporaryDirectory() as directory, patch.object(generate.subprocess, 'run'):
            target = Path(directory)
            generate.generate(target, {}, self.tokens, dynamic, 'dyn2-vless')
            for platform in generate.ORDERS:
                profile = json.loads((target / (platform + '.json')).read_text())
                self.assertEqual(profile['outbounds'][0]['outbounds'], [o['tag'] for o in dynamic])
                self.assertNotIn('via-naive', json.dumps(profile))
            for suffix in ('hysteria2', 'vless-via-naive'):
                with self.assertRaises(ValueError):
                    generate.generate(target, {}, self.tokens, dynamic + [{'type': 'vless', 'tag': 'dyn2-' + suffix}])

    def test_dynamic_vless_uses_only_the_private_reality_carrier(self):
        hop = {'type': 'vless', 'tag': 'workstation-vless-hop'}
        direct = [{'type': 'vless', 'tag': f'dyn{i}-vless', 'server': f'1.1.1.{i}',
                   'server_port': 8443, 'flow': 'xtls-rprx-vision', 'packet_encoding': 'xudp',
                   'tls': {'reality': {'enabled': True}}} for i in (1, 2)]
        extra = [hop, *direct, {'type': 'vless', 'tag': 'ge2-vless'},
                 {'type': 'vless', 'tag': 'dyn3-vless', 'detour': 'ge2-vless'}]
        with tempfile.TemporaryDirectory() as directory, patch.object(generate.subprocess, 'run'):
            target = Path(directory)
            generate.generate(target, {}, self.tokens, extra, 'dyn1-vless')
            for platform in generate.ORDERS:
                profile = json.loads((target / (platform + '.json')).read_text())
                by_tag = {o['tag']: o for o in profile['outbounds']}
                self.assertEqual(by_tag['proxy']['default'], 'dyn1-vless')
                self.assertNotIn(hop['tag'], by_tag['proxy']['outbounds'])
                self.assertEqual([tag for tag in by_tag if tag.endswith('-via-workstation')],
                                 ['dyn1-vless-via-workstation', 'dyn2-vless-via-workstation'])
                for source in direct:
                    tag = source['tag'] + '-via-workstation'
                    self.assertIn(tag, by_tag['proxy']['outbounds'])
                    self.assertEqual(by_tag[tag], {**source, 'tag': tag, 'detour': hop['tag']})
            for change in [{'server': '127.0.0.1'}, {'server': '192.168.1.1'}, {'server_port': 22}]:
                with self.assertRaises(ValueError):
                    generate.generate(target, {}, self.tokens, [hop, {**direct[0], **change}])
            with self.assertRaises(ValueError):
                generate.generate(target, {}, self.tokens, extra, hop['tag'])

    def test_relay_default_requires_fallback_on_node_removal(self):
        data = registration.merge(self.data, 'dyn2', outbounds('dyn2'), 'dyn2-vless-via-workstation')
        with self.assertRaises(ValueError):
            registration.remove(data, 'dyn2')
        retired = registration.remove(data, 'dyn2', 'cherry-vless')
        self.assertEqual(retired['sing_box_secrets']['default_outbound'], 'cherry-vless')

    def test_removing_one_node_preserves_surviving_node_and_requires_fallback(self):
        data = registration.merge(registration.migrate_cherry(self.data, 'dyn1'), 'dyn1', outbounds('dyn1'))
        with self.assertRaises(ValueError):
            registration.remove(data, 'dyn1')
        retired = registration.remove(data, 'dyn1', 'dyn2-vless')
        self.assertEqual(retired['sing_box_secrets']['extra_outbounds'], outbounds('dyn2'))
        self.assertEqual(retired['sing_box_secrets']['default_outbound'], 'dyn2-vless')
        self.assertEqual(retired['sing_box_secrets']['tokens'], self.tokens)


if __name__ == '__main__':
    unittest.main()
