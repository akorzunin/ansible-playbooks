"""Verify replacement refreshes manual SSH access without touching real inventories."""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

import yaml

PROJECT = Path(__file__).resolve().parent


class CherryAccessTests(unittest.TestCase):
    def test_verified_bootstrap_persists_the_administrator_for_retry(self):
        task = yaml.safe_load((PROJECT / 'bootstrap.yaml').read_text())[1]['post_tasks'][0]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'private').mkdir()
            inventory = root / 'private/inventory.yaml'
            original = {'all': {'children': {'vpn_test': {'hosts': {'cherry_vpn_test': {
                'ansible_user': 'root', 'cherry_server_id': '123', 'ansible_host': '192.0.2.1',
            }}}}}}
            inventory.write_text(json.dumps(original, indent=2))
            config = root / 'ansible.cfg'
            config.write_text('[defaults]\n')
            playbook = root / 'persist.yaml'
            playbook.write_text(yaml.safe_dump([{
                'name': 'Offline retry persistence', 'hosts': 'localhost', 'connection': 'local',
                'gather_facts': False,
                'vars': {'ansible_user': 'vpnadmin', 'dyn_private': str(root / 'private')}, 'tasks': [task],
            }]))
            for _ in range(2):
                result = subprocess.run(
                    ['ansible-playbook', '-i', 'localhost,', str(playbook)],
                    env={**os.environ, 'ANSIBLE_CONFIG': str(config)},
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            original['all']['children']['vpn_test']['hosts']['cherry_vpn_test']['ansible_user'] = 'vpnadmin'
            self.assertEqual(json.loads(inventory.read_text()), original)

    def test_replacement_updates_one_managed_block_preserving_vault_and_symlink(self):
        plays = yaml.safe_load((PROJECT / "deploy.yaml").read_text())
        self.assertEqual("bootstrap.yaml", plays[0]["ansible.builtin.import_playbook"])
        self.assertEqual(plays[1]["hosts"], "vpn_test_admin")
        task = next(task for task in plays[1]["pre_tasks"] if 'ansible.builtin.blockinfile' in task)
        self.assertEqual(task["delegate_to"], "localhost")
        self.assertFalse(task["become"])
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "infra/cherry-vpn"
            project.mkdir(parents=True)
            source = root / "private-hosts"
            original = "seed:\n  hosts:\n    old:\n      password: !vault |\n        ciphertext-fixture\n"
            source.write_text(original)
            (root / "hosts").symlink_to(source)
            config = root / "ansible.cfg"
            config.write_text("[defaults]\n")
            playbook = project / "persist.yaml"
            playbook.write_text(yaml.safe_dump([{
                "name": "Offline access persistence", "hosts": "localhost",
                "connection": "local", "gather_facts": False,
                "vars": {"dyn_name": "dyn1"}, "tasks": [task],
            }]))
            variables = {
                "ansible_host": "192.0.2.1", "ansible_user": "vpnadmin",
                "ansible_ssh_private_key_file": "/private/admin",
                "ansible_ssh_common_args": "-o StrictHostKeyChecking=yes -o UserKnownHostsFile=/private/known_hosts",
            }

            def persist():
                result = subprocess.run(
                    ["ansible-playbook", "-i", "localhost,", str(playbook), "-e", json.dumps(variables)],
                    env={**os.environ, "ANSIBLE_CONFIG": str(config)},
                    capture_output=True, text=True, timeout=30,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            persist()
            first = source.read_text()
            persist()
            self.assertEqual(source.read_text(), first)
            variables.update(ansible_host="192.0.2.2", ansible_ssh_private_key_file="/new path/admin",
                             ansible_ssh_common_args="-o StrictHostKeyChecking=yes -o UserKnownHostsFile='/new path/known_hosts'")
            persist()
            saved = source.read_text()
            self.assertTrue((root / "hosts").is_symlink())
            self.assertTrue(saved.startswith(original))
            self.assertEqual(saved.count("# BEGIN ANSIBLE BOOTSTRAP dyn1"), 1)
            self.assertNotIn("192.0.2.1", saved)
            # Ignore the unrelated Vault-tagged prefix, which must remain byte-for-byte intact.
            host = yaml.safe_load(saved[len(original):])["bootstrap_dyn1"]["hosts"]["dyn1"]
            self.assertEqual(host["ansible_port"], 22)
            for key, value in variables.items():
                self.assertEqual(host[key], value)


if __name__ == "__main__":
    unittest.main()
