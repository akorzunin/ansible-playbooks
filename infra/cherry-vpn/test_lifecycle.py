"""Offline lifecycle safety tests. Never call Cherry or touch deployment state."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import yaml

PROJECT = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('lifecycle_wrapper', PROJECT / 'tofu.py')
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


class PlanReviewTests(unittest.TestCase):
    def plan(self, actions):
        return {'variables': {'allocation_checks': {'value': True}}, 'resource_changes': [{
            'address': 'cherryservers_server.vpn', 'mode': 'managed',
            'change': {'actions': actions, 'before': {'id': '123', 'hostname': 'vpn-test'}, 'after': {
                'hostname': 'vpn-test', 'project_id': 123, 'region': 'NL-Amsterdam', 'plan': 'smallest',
                'user_data': 'private-host-key-must-not-be-printed',
            }},
        }], 'output_changes': {'hourly_quote': {'after': {'price': 0.015, 'currency': 'EUR', 'unit': 'Hourly'}}}}

    def test_create_noop_and_destroy_summaries_never_disclose_cloud_init(self):
        for operation, actions in [('deploy', ['create']), ('deploy', ['no-op']), ('destroy', ['delete'])]:
            with self.subTest(operation=operation, actions=actions):
                summary = wrapper.review_plan(self.plan(actions), operation)
                self.assertEqual(summary['resources'][0]['actions'], actions)
                self.assertNotIn('private-host-key', json.dumps(summary))
                self.assertEqual(summary['catalogue_quote']['currency'], 'EUR')
        self.assertEqual(wrapper.review_plan({}, 'destroy')['resources'], [])

    def test_one_optional_floating_ip_requires_explicit_opt_in_and_matching_server(self):
        plan = self.plan(['no-op'])
        plan['resource_changes'][0]['change']['after']['id'] = '123'
        ip = {'project_id': 123, 'target_id': '123', 'region': 'NL-Amsterdam'}
        plan['resource_changes'].append({'address': 'cherryservers_ip.ingress[0]', 'mode': 'managed',
                                         'change': {'actions': ['create'], 'after': ip}})
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'deploy')
        plan['variables']['floating_ingress'] = {'value': True}
        self.assertEqual(len(wrapper.review_plan(plan, 'deploy')['resources']), 2)
        for key in ('target_id', 'project_id', 'region'):
            bad = copy.deepcopy(plan)
            bad['resource_changes'][1]['change']['after'][key] = 'other'
            with self.subTest(key=key), self.assertRaises(ValueError):
                wrapper.review_plan(bad, 'deploy')
        plan['resource_changes'][1]['address'] = 'cherryservers_ip.ingress[1]'
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'deploy')

    def test_rotation_only_replaces_the_attached_ip_create_first(self):
        plan = self.plan(['no-op'])
        plan['variables']['floating_ingress'] = {'value': True}
        plan['resource_changes'][0]['change']['after']['id'] = '123'
        target = {'project_id': 123, 'target_id': '123', 'region': 'NL-Amsterdam'}
        plan['resource_changes'].extend([
            {'address': 'cherryservers_ssh_key.admin', 'change': {'actions': ['no-op']}},
            {'address': wrapper.INGRESS, 'change': {'actions': ['create', 'delete'], 'after': target,
             'before': {**target, 'type': 'floating-ip', 'address': '1.1.1.1'}}},
        ])
        self.assertEqual(wrapper.review_plan(plan, 'rotate')['resources'][-1]['previous_ipv4'], '1.1.1.1')
        for operation in ('deploy', 'destroy'):
            with self.assertRaises(ValueError):
                wrapper.review_plan(plan, operation)
        for idx, actions in [(0, ['create', 'delete']), (1, ['delete']), (2, ['delete', 'create']), (2, ['no-op'])]:
            bad = copy.deepcopy(plan)
            bad['resource_changes'][idx]['change']['actions'] = actions
            with self.assertRaises(ValueError):
                wrapper.review_plan(bad, 'rotate')
        plan['resource_changes'][-1]['change']['before']['target_id'] = '456'
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'rotate')
        plan['resource_changes'].pop()
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'rotate')

    def test_reconciled_rotation_can_only_release_the_old_allocation(self):
        plan = self.plan(['no-op'])
        plan['variables']['floating_ingress'] = {'value': True}
        plan['resource_changes'][0]['change']['after']['id'] = '123'
        target = {'project_id': 123, 'target_id': '123', 'region': 'NL-Amsterdam', 'type': 'floating-ip'}
        new = {**target, 'address': '8.8.8.8', 'id': 'new'}
        old = {**target, 'address': '1.1.1.1', 'id': 'old'}
        plan['resource_changes'].extend([
            {'address': 'cherryservers_ssh_key.admin', 'change': {'actions': ['no-op']}},
            {'address': wrapper.INGRESS, 'change': {'actions': ['no-op'], 'after': new}},
            {'address': wrapper.PREVIOUS_INGRESS, 'change': {'actions': ['delete'], 'before': old}},
        ])
        self.assertEqual(wrapper.review_plan(plan, 'rotate')['resources'][-1]['previous_ipv4'], '1.1.1.1')
        for field in ('target_id', 'project_id', 'region', 'address', 'id'):
            bad = copy.deepcopy(plan)
            bad['resource_changes'][-1]['change']['before'][field] = new[field] if field in ('address', 'id') else 'other'
            with self.assertRaises(ValueError):
                wrapper.review_plan(bad, 'rotate')
        plan['resource_changes'][-2]['change']['actions'] = ['create', 'delete']
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'rotate')

    def test_creation_requires_allocation_checks_but_noop_and_destroy_do_not(self):
        for value in (False, None, 'true'):
            plan = self.plan(['create'])
            plan['variables']['allocation_checks']['value'] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                wrapper.review_plan(plan, 'deploy')
        plan = self.plan(['create'])
        del plan['variables']
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'deploy')
        for operation, actions in [('deploy', ['no-op']), ('destroy', ['delete'])]:
            plan = self.plan(actions)
            plan['variables']['allocation_checks']['value'] = False
            self.assertEqual(wrapper.review_plan(plan, operation)['resources'][0]['actions'], actions)

    def test_refuses_wrong_direction_updates_replacements_and_unrelated_resources(self):
        for operation, actions in [('deploy', ['delete']), ('destroy', ['create']),
                                   ('deploy', ['update']), ('destroy', ['update']),
                                   ('deploy', ['delete', 'create']), ('deploy', ['create', 'delete'])]:
            with self.subTest(operation=operation, actions=actions), self.assertRaises(ValueError):
                wrapper.review_plan(self.plan(actions), operation)
        plan = self.plan(['create'])
        plan['resource_changes'][0]['address'] = 'cherryservers_server.ge2'
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'deploy')
        for field, value in [('errored', True), ('complete', False), ('deferred_changes', [{}])]:
            plan = self.plan(['create'])
            plan[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                wrapper.review_plan(plan, 'deploy')
        plan = self.plan(['create'])
        plan['resource_changes'][0]['change']['importing'] = {'id': '123'}
        with self.assertRaises(ValueError):
            wrapper.review_plan(plan, 'deploy')
        with self.assertRaises(ValueError):
            wrapper.review_plan({}, 'deploy')


class LifecycleOrderingTests(unittest.TestCase):
    def assert_fatal_phases(self, path):
        for play in yaml.safe_load(path.read_text()):
            imported = play.get('ansible.builtin.import_playbook')
            if imported:
                self.assert_fatal_phases(path.parent / imported)
            else:
                self.assertTrue(play.get('any_errors_fatal'), f'{path}: {play["name"]}')

    def test_deploy_checks_before_registration_and_publication_and_aborts_all_plays_on_error(self):
        plays = yaml.safe_load((PROJECT / 'provision.yaml').read_text())
        self.assert_fatal_phases(PROJECT / 'provision.yaml')
        provision = plays[2]['tasks']
        self.assertIn('not in dyn_tracked_resources.stdout_lines', provision[0]['when'])
        self.assertEqual(provision[1]['ansible.builtin.import_tasks'], 'tasks/lifecycle-plan.yaml')
        self.assertEqual(provision[2]['ansible.builtin.import_tasks'], 'tasks/lifecycle-apply.yaml')
        self.assertEqual(plays[4]['ansible.builtin.import_playbook'], 'publish.yaml')
        publish = yaml.safe_load((PROJECT / 'publish.yaml').read_text())
        checks = publish[0]['tasks']
        self.assertEqual(checks[0]['ansible.builtin.import_tasks'], 'tasks/validate-export.yaml')
        self.assertEqual(checks[1]['ansible.builtin.import_tasks'], 'tasks/check-exit.yaml')
        self.assertEqual(publish[2]['tasks'][0]['ansible.builtin.import_tasks'], 'tasks/check-exit.yaml')
        self.assertNotIn('--default', checks[2]['ansible.builtin.command']['argv'])
        self.assertTrue(publish[1]['ansible.builtin.import_playbook'].endswith('/sing-box-configs/deploy.yaml'))

    def test_destroy_retires_profiles_and_monitoring_before_apply(self):
        plays = yaml.safe_load((PROJECT / 'destroy.yaml').read_text())
        self.assert_fatal_phases(PROJECT / 'destroy.yaml')
        self.assertIn('--remove', plays[2]['tasks'][1]['ansible.builtin.command']['argv'])
        self.assertTrue(plays[3]['ansible.builtin.import_playbook'].endswith('/sing-box-configs/deploy.yaml'))
        self.assertEqual(plays[4]['tasks'][0]['ansible.builtin.import_tasks'], 'tasks/check-exit.yaml')
        self.assertEqual(plays[4]['tasks'][0]['vars']['dyn_check_tag'], '{{ dyn_fallback }}')
        self.assertTrue(plays[5]['ansible.builtin.import_playbook'].endswith('/vpn-monitor/deploy.yml'))
        self.assertTrue(plays[6]['ansible.builtin.import_playbook'].endswith('/ws-logs/deploy.yml'))
        self.assertEqual(plays[6]['when'], 'not ' + plays[5]['when'])
        proxy, metrics, verified = plays[7]['tasks']
        self.assertEqual(plays[7]['hosts'], 'monitoring_servers')
        self.assertEqual(proxy['environment']['https_proxy'], 'http://127.0.0.1:20171')
        self.assertEqual(proxy['environment']['no_proxy'], '')
        self.assertTrue(proxy['ansible.builtin.uri']['validate_certs'])
        self.assertEqual(proxy['ansible.builtin.uri']['follow_redirects'], 'none')
        self.assertIn({'url': 'https://api.telegram.org/', 'status': 302, 'check_egress': False}, proxy['loop'])
        self.assertIn({'url': 'https://www.cloudflare.com/cdn-cgi/trace', 'status': 200, 'check_egress': True}, proxy['loop'])
        self.assertIn("('ip=' ~ hostvars[dyn_fallback_node].ansible_host) in ", proxy['until'])
        query = metrics['vars']['dyn_retired_query']
        self.assertIn('node="{{ dyn_name }}"', query)
        self.assertIn('job="vpn-monitor",server="{{ dyn_name }}"', query)
        self.assertEqual(verified['ansible.builtin.set_fact']['dyn_workstation_verified'], '{{ dyn_name }}')
        self.assertIn('hostvars.remote_workstation.dyn_workstation_verified',
                      plays[8]['tasks'][0]['ansible.builtin.assert']['that'])
        self.assertEqual(plays[8]['tasks'][1]['ansible.builtin.import_tasks'], 'tasks/lifecycle-apply.yaml')
        apply = yaml.safe_load((PROJECT / 'tasks/lifecycle-apply.yaml').read_text())[0]
        self.assertIn('backup-state', apply['always'][0]['ansible.builtin.command']['argv'])

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_rotation_budget_and_early_stop_without_provider_access(self):
        # Exercise Ansible's actual include loop: all iterations can be queued before the first succeeds.
        guard, rotate = yaml.safe_load((PROJECT / 'rotate-ingress.yaml').read_text())
        once = yaml.safe_load((PROJECT / 'tasks/rotate-once.yaml').read_text())
        report, _, probe = yaml.safe_load((PROJECT / 'tasks/probe-ingress.yaml').read_text())[-3:]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ansible.cfg').write_text('[defaults]\n')
            (root / 'tasks').mkdir()
            (root / 'test.sh').write_text('''#!/bin/sh
if [ "$1" -ge "$2" ]; then exit 0; fi
for tag in ssh naive vless; do
    echo "dyn2-$tag: HTTPS 000, expected egress FAIL"
done
if [ "$2" = 9 ]; then echo 'unexpected error'; fi
exit 1
''')
            probe['block'][0] = {'ansible.builtin.script': 'test.sh {{ orders | default(0) }} {{ works_at }}'}
            # Evaluate the real ping target without sending packets or contacting the workstation.
            (root / 'hosts').write_text('localhost\ndyn2 ansible_host=192.0.2.2\n')
            probe['rescue'][1] = {
                'vars': {'target': probe['rescue'][1]['ansible.builtin.command']['argv'][-1]},
                'ansible.builtin.assert': {'that': 'target == expected_ping'},
            }
            (root / 'tasks/probe-ingress.yaml').write_text(yaml.safe_dump([report, probe]))
            (root / 'tasks/check-exit.yaml').write_text(yaml.safe_dump([
                {'ansible.builtin.assert': {'that': 'dyn_check_report_only | bool',
                                            'success_msg': 'Informational workstation check'}},
            ]))
            # Stub only the HTTP response and provider actions, keeping the pre-order DNS guard.
            self.assertEqual(once[0]['block'][0]['ansible.builtin.uri']['url'], 'https://www.duckdns.org/')
            steps = once[0]['block']
            log_ip = next(t for t in steps if 'ansible.builtin.debug' in t)
            history = root / 'nodes/dyn2/private/previous-floating-ips.txt'
            history.parent.mkdir(parents=True)
            append_ip = next(t for t in steps[2]['block'] if 'ansible.builtin.shell' in t)
            once[0]['block'] = [steps[1],
                                {'name': 'Order an IP', 'ansible.builtin.set_fact': {
                                    'orders': '{{ dyn_attempt }}', 'dyn_previous_ip': '192.0.2.{{ dyn_attempt + 2 }}'}},
                                append_ip, log_ip, steps[-1]]
            (root / 'tasks/rotate-once.yaml').write_text(yaml.safe_dump(once))
            play = {'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                    'vars_files': [str(PROJECT / 'vars.yaml')],
                    'vars': {'dyn_node': 'dyn2', 'vpn_node_bind_address': '192.0.2.1',
                             'dyn_tracked_resources': {'stdout_lines': []}, 'dyn_rotation_attempts': 3},
                    'tasks': [guard['tasks'][2], *rotate['tasks'][1:-1],
                              {'ansible.builtin.debug': {'msg': 'orders={{ orders | default(0) }}'}},
                              rotate['tasks'][-1]]}
            path = root / 'search.yaml'
            path.write_text(yaml.safe_dump([play]))
            released = []
            for recent, works_at, dns_status, expected in (
                (17, 0, -1, 0), (17, 1, 200, 1), (17, 4, 200, 3), (18, 1, 200, None),
                (17, 9, 200, None), (17, 1, -1, None),
            ):
                with self.subTest(recent=recent, works_at=works_at, dns_status=dns_status):
                    inputs = {'dyn_orders_24h': recent, 'works_at': works_at, 'expected_ping': '192.0.2.1',
                              'dyn_duckdns_probe': {'status': dns_status}}
                    if works_at == 1:
                        inputs.update(dyn_ping_primary=True, expected_ping='192.0.2.2')
                    result = subprocess.run(
                        ['ansible-playbook', '-i', str(root / 'hosts'), str(path), '-e', json.dumps(inputs)],
                        env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                        capture_output=True, text=True, timeout=30)
                    self.assertEqual(result.returncode == 0, expected in (0, 1), result.stdout + result.stderr)
                    self.assertNotIn('Informational workstation check', result.stdout)
                    if expected is not None:
                        self.assertIn(f'orders={expected}', result.stdout)
                        released.extend(f'192.0.2.{i + 3}' for i in range(expected))
                    else:
                        self.assertNotIn('orders=', result.stdout)
                        if dns_status == -1:
                            self.assertIn('DuckDNS HTTPS failed from remote_workstation', result.stdout)
                            self.assertNotIn('TASK [Order an IP]', result.stdout)
                    self.assertEqual(history.read_text().splitlines() if history.exists() else [], released)

            del play['vars']['dyn_rotation_attempts']
            play['vars']['dyn_duckdns_probe'] = {'status': 200}
            path.write_text(yaml.safe_dump([play]))
            result = subprocess.run(['ansible-playbook', '-i', str(root / 'hosts'), str(path)],
                                    env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                                    capture_output=True, text=True, timeout=30)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn('dyn2 floating IPv4: 192.0.2.3 -> 192.0.2.1', result.stdout)
            self.assertIn('Informational workstation check', result.stdout)
            self.assertIn('orders=1', result.stdout)
            self.assertEqual(history.read_text().splitlines(), [*released, '192.0.2.3'])
            self.assertEqual(history.stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_region_move_preserves_inputs_and_requires_empty_state(self):
        task = yaml.safe_load((PROJECT / 'provision.yaml').read_text())[0]['tasks'][1]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ansible.cfg').write_text('[defaults]\n')
            inputs = root / 'node.auto.tfvars.json'
            original = {'node_name': 'dyn2', 'region': 'LT-Siauliai', 'floating_ingress': True}
            inputs.write_text(json.dumps(original))
            for tracked in (['cherryservers_server.vpn'], ['cherryservers_ip.ingress[0]'], []):
                play = [{'hosts': 'localhost', 'connection': 'local', 'gather_facts': False,
                         'vars': {'dyn_name': 'dyn2', 'dyn_root': directory, 'dyn_region': 'SG-Singapore',
                                  'dyn_tracked_resources': {'stdout_lines': tracked}}, 'tasks': [task]}]
                path = root / 'move.yaml'
                path.write_text(yaml.safe_dump(play))
                result = subprocess.run(['ansible-playbook', '-i', 'localhost,', str(path)],
                                        env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                                        capture_output=True, text=True, timeout=30)
                self.assertEqual(result.returncode == 0, not tracked, result.stdout + result.stderr)
                self.assertEqual(json.loads(inputs.read_text()), original if tracked else {**original, 'region': 'SG-Singapore'})

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_plan_checks_allocation_only_when_creating_a_new_vm(self):
        task = yaml.safe_load((PROJECT / 'tasks/lifecycle-plan.yaml').read_text())[0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ansible.cfg').write_text('[defaults]\n')
            (root / 'tofu.sh').write_text('#!/bin/sh\nprintf "%s\\n" "$@" > "$(dirname "$0")/args"\n')
            for operation, tracked, expected in [('deploy', [], 'true'),
                                                  ('deploy', ['cherryservers_server.vpn'], 'false'),
                                                  ('destroy', [], 'false')]:
                play = [{'name': 'Offline plan arguments', 'hosts': 'localhost', 'connection': 'local',
                         'gather_facts': False, 'vars': {'dyn_operation': operation, 'dyn_name': 'dyn1',
                                                       'dyn_tracked_resources': {'stdout_lines': tracked}},
                         'tasks': [task]}]
                path = root / 'plan.yaml'
                path.write_text(yaml.safe_dump(play))
                result = subprocess.run(
                    ['ansible-playbook', '-i', 'localhost,', str(path)], stdin=subprocess.DEVNULL,
                    env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                flags = [arg for arg in (root / 'args').read_text().splitlines() if arg.startswith('-var=allocation_checks=')]
                self.assertEqual(flags, [] if expected == 'true' else ['-var=allocation_checks=false'])

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_only_rotation_can_run_without_approval(self):
        # Exercise the real approval tasks against a harmless fake wrapper.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ansible.cfg').write_text('[defaults]\n')
            script = root / 'tofu.sh'
            script.write_text('#!/bin/sh\nprintf \'{}\\n\'\n')
            tasks = yaml.safe_load((PROJECT / 'tasks/lifecycle-plan.yaml').read_text())
            play = [{'name': 'Offline approval gate', 'hosts': 'localhost', 'connection': 'local',
                     'gather_facts': False, 'vars': {'dyn_operation': 'deploy', 'dyn_name': 'dyn2',
                                                     'dyn_tracked_resources': {'stdout_lines': []}}, 'tasks': tasks}]
            path = root / 'gate.yaml'
            path.write_text(yaml.safe_dump(play))
            for operation, approval, allowed in (
                ('deploy', None, False), ('deploy', 'destroy dyn2', False), ('deploy', 'deploy dyn1', False),
                ('deploy', 'deploy dyn2', True), ('destroy', None, False), ('rotate', None, True),
                ('rotate', 'rotate dyn1', False),
            ):
                args = ['-e', 'dyn_operation=' + operation]
                if approval:
                    args.extend(['-e', json.dumps({'dyn_confirm': approval})])
                result = subprocess.run(
                    ['ansible-playbook', '-i', 'localhost,', str(path), *args], stdin=subprocess.DEVNULL,
                    env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                    capture_output=True, text=True, timeout=30,
                )
                with self.subTest(operation=operation, approval=approval):
                    if allowed:
                        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                    else:
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIn('Not approved', result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_failure_in_an_imported_phase_prevents_later_localhost_publication(self):
        # A failed VPN phase must stop later localhost phases too.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ansible.cfg').write_text('[defaults]\n')
            source = yaml.safe_load((PROJECT / 'deploy.yaml').read_text())[1]
            (root / 'fail.yaml').write_text(yaml.safe_dump([{
                'name': 'Offline failing phase', 'hosts': 'localhost', 'gather_facts': False,
                'any_errors_fatal': source['any_errors_fatal'],
                'tasks': [{'name': 'Simulated VPN failure', 'ansible.builtin.fail': {'msg': 'offline failure'}}],
            }]))
            plays = copy.deepcopy(yaml.safe_load((PROJECT / 'provision.yaml').read_text()))
            imported = plays[3]
            imported['ansible.builtin.import_playbook'] = 'fail.yaml'
            publication = {'name': 'Must never publish', 'hosts': 'localhost', 'gather_facts': False,
                           'tasks': [{'name': 'Unexpected publication', 'ansible.builtin.file': {
                               'path': str(root / 'published'), 'state': 'touch', 'mode': '0600',
                           }}]}
            path = root / 'failure.yaml'
            path.write_text(yaml.safe_dump([imported, publication]))
            result = subprocess.run(
                ['ansible-playbook', '-i', 'localhost,', '-c', 'local', str(path)],
                env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                capture_output=True, text=True, timeout=30,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse((root / 'published').exists(), result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_incomplete_or_unreachable_node_cannot_reach_monitoring_or_publication(self):
        bootstrap_gate = yaml.safe_load((PROJECT / 'bootstrap.yaml').read_text())[-1]
        deployment_gate = yaml.safe_load((PROJECT / 'deploy.yaml').read_text())[-2]
        for gate, verified in [(bootstrap_gate, False), (deployment_gate, True)]:
            for unreachable in (False, True):
                with self.subTest(gate=gate['name'], unreachable=unreachable), tempfile.TemporaryDirectory() as directory:
                    root = Path(directory)
                    (root / 'ansible.cfg').write_text('[defaults]\n')
                    inventory = {'all': {'hosts': {'dyn1_admin': {
                        'ansible_host': '127.0.0.1', 'ansible_port': 1, 'ansible_connection': 'ssh',
                        'ansible_ssh_args': '-o ConnectTimeout=1 -o ConnectionAttempts=1 -o BatchMode=yes',
                        'dyn_admin_verified': verified, 'dyn_vpn_deployed': False,
                    }}}}
                    (root / 'hosts').write_text(yaml.safe_dump(inventory))
                    checkpoint = copy.deepcopy(gate)
                    checkpoint.pop('vars_files')
                    checkpoint['vars'] = {'dyn_name': 'dyn1'}
                    plays = [{'name': 'Controller remains active', 'hosts': 'localhost', 'gather_facts': False,
                              'tasks': [{'name': 'Seed controller', 'ansible.builtin.debug': {'msg': 'offline'}}]}]
                    if unreachable:
                        plays.append({'name': 'Unreachable node phase', 'hosts': 'dyn1_admin', 'gather_facts': False,
                                      'any_errors_fatal': True,
                                      'tasks': [{'name': 'Closed local SSH port', 'ansible.builtin.command': 'id -u',
                                                 'changed_when': False}]})
                    plays.extend([checkpoint, {
                        'name': 'Monitoring or publication must not run', 'hosts': 'localhost', 'gather_facts': False,
                        'tasks': [{'name': 'Unexpected side effect', 'ansible.builtin.file': {
                            'path': str(root / 'side-effect'), 'state': 'touch', 'mode': '0600',
                        }}],
                    }])
                    path = root / 'gate.yaml'
                    path.write_text(yaml.safe_dump(plays))
                    result = subprocess.run(
                        ['ansible-playbook', '-i', str(root / 'hosts'), str(path)],
                        env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                        capture_output=True, text=True, timeout=30,
                    )
                    self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
                    self.assertFalse((root / 'side-effect').exists(), result.stdout + result.stderr)
                    if not unreachable:
                        self.assertIn('did not finish', result.stdout + result.stderr)


class PreflightGuardTests(unittest.TestCase):
    """Run the real first preflight task so version and inventory drift is caught."""

    def inventory(self, monitoring_server='remote_workstation', monitored=('remote_workstation', 'nk1')):
        return yaml.safe_dump({'all': {
            'hosts': {'ge2': None},
            'children': {
                'monitoring_servers': {'hosts': {monitoring_server: None}},
                'monitored_nodes': {'hosts': {name: None for name in monitored}},
            },
        }})

    def run_guard(self, *args, inventory=None):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'ansible.cfg').write_text('[defaults]\n')
            inventory_path = root / 'hosts'
            inventory_path.write_text(inventory or self.inventory())
            tasks = yaml.safe_load((PROJECT / 'tasks/lifecycle-preflight.yaml').read_text())
            play = [{'name': 'Offline preflight guard', 'hosts': 'localhost', 'connection': 'local',
                     'gather_facts': False, 'tasks': tasks[:1]}]
            path = root / 'guard.yaml'
            path.write_text(yaml.safe_dump(play))
            return subprocess.run(
                ['ansible-playbook', '-i', str(inventory_path), *args, str(path)],
                stdin=subprocess.DEVNULL,
                env={**os.environ, 'ANSIBLE_CONFIG': str(root / 'ansible.cfg')},
                capture_output=True, text=True, timeout=30,
            )

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_only_a_plain_supervised_run_passes_the_guard(self):
        accepted = self.run_guard()
        self.assertEqual(accepted.returncode, 0, accepted.stdout + accepted.stderr)
        rejected = [('--check',), ('--limit', 'localhost'),
                    ('--tags', 'all,extra'), ('--skip-tags', 'extra')]
        for args in rejected:
            with self.subTest(args=args):
                result = self.run_guard(*args)
                self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)

    @unittest.skipUnless(shutil.which('ansible-playbook'), 'Ansible required')
    def test_the_shared_inventory_shape_is_enforced(self):
        wrong_server = self.run_guard(inventory=self.inventory(monitoring_server='other_host'))
        self.assertNotEqual(wrong_server.returncode, 0, wrong_server.stdout + wrong_server.stderr)
        no_monitored = self.run_guard(inventory=self.inventory(monitored=()))
        self.assertNotEqual(no_monitored.returncode, 0, no_monitored.stdout + no_monitored.stderr)
