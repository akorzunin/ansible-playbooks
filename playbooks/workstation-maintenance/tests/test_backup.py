import importlib.util
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[1] / "files/backup.py"
SPEC = importlib.util.spec_from_file_location("workstation_backup", SCRIPT)
BACKUP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BACKUP)


class BackupTests(unittest.TestCase):
    def test_snapshot_includes_committed_wal_but_not_uncommitted_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / 'live.db'
            destination = Path(temp) / 'snapshot' / 'live.db'
            with closing(sqlite3.connect(source)) as live:
                live.execute('PRAGMA journal_mode=WAL')
                live.execute('CREATE TABLE fixtures (name TEXT)')
                live.execute("INSERT INTO fixtures VALUES ('committed')")
                live.commit()
                live.execute("INSERT INTO fixtures VALUES ('uncommitted')")
                self.assertTrue(source.with_suffix('.db-wal').exists())
                BACKUP.snapshot_database(source, destination)
            self.assertFalse(destination.with_suffix('.db-wal').exists())
            with closing(sqlite3.connect(destination)) as snapshot:
                self.assertEqual(snapshot.execute('SELECT name FROM fixtures').fetchall(), [('committed',)])
