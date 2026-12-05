import tempfile
import unittest
from pathlib import Path

from src.backup import backup_database, verify_database
from src.durable_stream_auditor import DurableStreamAuditor


class SQLiteBackupTests(unittest.TestCase):
    def test_backup_contains_committed_wal_state_and_passes_integrity_check(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "state.sqlite3"
            destination = root / "backups" / "state-copy.sqlite3"
            auditor = DurableStreamAuditor(source)
            result = auditor.consume({
                "record_id": "close-1", "call_id": "closed-call",
                "call_closed": True, "events_complete": True,
            })
            self.assertEqual(result["status"], "pass")

            size = backup_database(source, destination)
            auditor.close()

            self.assertGreater(size, 0)
            verify_database(destination)
            copy = DurableStreamAuditor(destination)
            self.assertEqual(copy.result_for_call("closed-call"), result)
            copy.close()

    def test_backup_rejects_source_as_destination(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "state.sqlite3"
            auditor = DurableStreamAuditor(source)
            auditor.close()
            with self.assertRaisesRegex(ValueError, "differ"):
                backup_database(source, source)

    def test_backup_rejects_missing_source(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(FileNotFoundError):
                backup_database(Path(directory) / "missing.sqlite3",
                                Path(directory) / "copy.sqlite3")


if __name__ == "__main__":
    unittest.main()
