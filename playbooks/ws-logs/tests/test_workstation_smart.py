import importlib.util
import unittest
from pathlib import Path


COLLECTOR = Path(__file__).resolve().parents[1] / "files/workstation-smart.py"
SPEC = importlib.util.spec_from_file_location("workstation_smart", COLLECTOR)
SMART = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(SMART)


def ata_sample(endurance_valid=True):
    return {
        "smart_status": {"passed": True},
        "ata_smart_error_log": {"summary": {"count": 0}},
        "ata_smart_attributes": {"table": [
            {"id": 5, "raw": {"value": 0}}, {"id": 199, "raw": {"value": 3}},
        ]},
        "ata_device_statistics": {"pages": [{"number": 7, "table": [
            {"offset": 8, "value": 100, "flags": {"valid": endurance_valid}},
        ]}]},
    }


class WorkstationSmartTests(unittest.TestCase):
    def test_endurance_and_error_counts_are_not_inferred_from_health_status(self):
        samples = dict(SMART.measurements(ata_sample(), 0))
        self.assertEqual(samples['health_failed'], 0)
        self.assertEqual(samples['endurance_used_percent'], 100)
        self.assertEqual(samples['crc_error_count'], 3)
        self.assertNotIn('pending', samples)

    def test_unsupported_endurance_is_not_reported_as_healthy(self):
        self.assertNotIn('endurance_used_percent', dict(SMART.measurements(ata_sample(False), 0)))

    def test_smart_failure_flags_do_not_look_like_collection_failures(self):
        samples = dict(SMART.measurements(ata_sample(), 0x88))
        self.assertEqual(samples['health_failed'], 1)
        self.assertEqual(samples['self_test_failed'], 1)

    def test_partial_or_failed_reads_are_rejected(self):
        for status in (1, 2, 4, -9):
            with self.subTest(status=status), self.assertRaises(ValueError):
                list(SMART.measurements({}, status))
