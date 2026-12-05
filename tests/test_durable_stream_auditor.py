import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from src.durable_stream_auditor import DurableStreamAuditor
from src.auditor import load_rules


def event_record(record_id, call_id, kind, second):
    return {
        "record_id": record_id,
        "call_id": call_id,
        "event": {"type": kind, "timestamp": f"2026-12-04T09:00:{second:02d}Z"},
    }


def close_record(record_id, call_id, complete=True):
    return {"record_id": record_id, "call_id": call_id,
            "call_closed": True, "events_complete": complete}


class DurableStreamAuditorTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db = self.root / "state.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_open_call_recovers_after_restart(self):
        first = DurableStreamAuditor(self.db)
        first.consume(event_record("r1", "c1", "identity_verified", 0))
        first.close()

        second = DurableStreamAuditor(self.db)
        second.consume(event_record("r2", "c1", "balance_disclosed", 1))
        result = second.consume(close_record("r3", "c1"))
        self.assertEqual(result["status"], "pass")
        second.close()

    def test_open_call_cannot_mix_policy_versions(self):
        first = DurableStreamAuditor(self.db)
        first.consume(event_record("r1", "c1", "identity_verified", 0))
        first.close()

        changed_rules = load_rules()
        changed_rules["balance_disclosed"] = [
            ("customer_approved", "CUSTOMER_APPROVAL_BEFORE_BALANCE")
        ]
        second = DurableStreamAuditor(self.db, rules=changed_rules)
        with self.assertRaisesRegex(ValueError, "policy rules changed"):
            second.consume(close_record("r2", "c1"))
        second.close()

    def test_schema_v1_open_calls_migrate_and_resume(self):
        connection = sqlite3.connect(self.db)
        connection.executescript("""
            CREATE TABLE calls (
                call_id TEXT PRIMARY KEY,
                closed INTEGER NOT NULL DEFAULT 0,
                events_complete INTEGER,
                result_json TEXT
            );
            INSERT INTO calls(call_id, closed) VALUES ('legacy-open', 0);
            PRAGMA user_version=1;
        """)
        connection.close()
        auditor = DurableStreamAuditor(self.db)
        result = auditor.consume(close_record("legacy-close", "legacy-open"))
        self.assertEqual(result["status"], "pass")
        self.assertEqual(auditor.connection.execute("PRAGMA user_version").fetchone()[0], 3)
        auditor.close()

    def test_schema_v2_migrates_to_retention_timestamp(self):
        connection = sqlite3.connect(self.db)
        connection.executescript("""
            CREATE TABLE calls (
                call_id TEXT PRIMARY KEY,
                closed INTEGER NOT NULL DEFAULT 0,
                events_complete INTEGER,
                result_json TEXT,
                policy_fingerprint TEXT
            );
            INSERT INTO calls(call_id, closed) VALUES ('legacy-closed', 1);
            PRAGMA user_version=2;
        """)
        connection.close()
        auditor = DurableStreamAuditor(self.db)
        closed_at = auditor.connection.execute(
            "SELECT closed_at FROM calls WHERE call_id='legacy-closed'"
        ).fetchone()[0]
        self.assertIsNotNone(closed_at)
        self.assertEqual(auditor.connection.execute("PRAGMA user_version").fetchone()[0], 3)
        auditor.close()

    def test_result_records_policy_fingerprint(self):
        auditor = DurableStreamAuditor(self.db)
        result = auditor.consume(close_record("r1", "c1"))
        self.assertEqual(len(result["policy_fingerprint"]), 64)
        auditor.close()

    def test_exact_replay_is_idempotent_and_conflict_is_rejected(self):
        auditor = DurableStreamAuditor(self.db)
        record = event_record("r1", "c1", "identity_verified", 0)
        auditor.consume(record)
        self.assertIsNone(auditor.consume(record))
        conflicting = event_record("r1", "c1", "recording_consent_granted", 0)
        with self.assertRaisesRegex(ValueError, "reused with different content"):
            auditor.consume(conflicting)
        result = auditor.consume(close_record("r2", "c1"))
        self.assertEqual(result["status"], "pass")
        auditor.close()

    def test_replayed_closed_feed_does_not_duplicate_results(self):
        auditor = DurableStreamAuditor(self.db)
        records = [event_record("r1", "c1", "identity_verified", 0),
                   close_record("r2", "c1")]
        for record in records:
            auditor.consume(record)
        auditor.close()
        replay = DurableStreamAuditor(self.db)
        for record in records:
            replay.consume(record)
        output = self.root / "report.jsonl"
        self.assertEqual(replay.export(output), 1)
        self.assertEqual(len(output.read_text(encoding="utf-8").splitlines()), 1)
        replay.close()

    def test_new_event_after_close_is_rejected(self):
        auditor = DurableStreamAuditor(self.db)
        auditor.consume(close_record("r1", "c1"))
        with self.assertRaisesRegex(ValueError, "after call closure"):
            auditor.consume(event_record("r2", "c1", "identity_verified", 0))
        auditor.close()

    def test_limits_are_transactional(self):
        auditor = DurableStreamAuditor(self.db, max_active_calls=1, max_events_per_call=1)
        auditor.consume(event_record("r1", "c1", "identity_verified", 0))
        with self.assertRaisesRegex(ValueError, "event limit"):
            auditor.consume(event_record("r2", "c1", "recording_consent_granted", 1))
        with self.assertRaisesRegex(ValueError, "active call limit"):
            auditor.consume(event_record("r3", "c2", "identity_verified", 0))
        result = auditor.consume(close_record("r4", "c1"))
        self.assertEqual(result["status"], "pass")
        auditor.close()

    def test_export_is_valid_jsonl_and_reflects_stored_result(self):
        auditor = DurableStreamAuditor(self.db)
        expected = auditor.consume(close_record("r1", "c1", complete=False))
        output = self.root / "reports" / "report.jsonl"
        self.assertEqual(auditor.export(output), 1)
        self.assertEqual(json.loads(output.read_text(encoding="utf-8")), expected)
        auditor.close()

    def test_record_id_is_required_and_timestamp_is_validated(self):
        auditor = DurableStreamAuditor(self.db)
        with self.assertRaisesRegex(ValueError, "record_id"):
            auditor.consume({"call_id": "c1", "event": {"type": "x", "timestamp": "2026-12-04T09:00:00Z"}})
        bad = event_record("r1", "c1", "x", 0)
        bad["event"]["timestamp"] = "2026-12-04T09:00:00"
        with self.assertRaisesRegex(ValueError, "timezone"):
            auditor.consume(bad)
        auditor.close()

    def test_retention_dry_run_and_purge_only_old_closed_calls(self):
        auditor = DurableStreamAuditor(self.db)
        auditor.consume(close_record("closed-record", "old-closed"))
        auditor.consume(event_record("open-record", "still-open", "identity_verified", 0))
        auditor.connection.execute(
            "UPDATE calls SET closed_at='2020-01-01T00:00:00.000000Z' WHERE call_id='old-closed'"
        )
        auditor.connection.commit()
        from datetime import datetime, timezone
        cutoff = datetime(2021, 1, 1, tzinfo=timezone.utc)

        self.assertEqual(auditor.purge_closed_calls_before(cutoff, dry_run=True), 1)
        self.assertIsNotNone(auditor.result_for_call("old-closed"))
        self.assertEqual(auditor.purge_closed_calls_before(cutoff), 1)
        self.assertIsNone(auditor.result_for_call("old-closed"))
        self.assertEqual(auditor.connection.execute(
            "SELECT COUNT(*) FROM calls WHERE call_id='still-open'"
        ).fetchone()[0], 1)
        auditor.close()

    def test_retention_requires_timezone_aware_cutoff(self):
        from datetime import datetime
        auditor = DurableStreamAuditor(self.db)
        with self.assertRaisesRegex(ValueError, "timezone"):
            auditor.purge_closed_calls_before(datetime(2021, 1, 1))
        auditor.close()


if __name__ == "__main__":
    unittest.main()
