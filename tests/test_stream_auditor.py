"""Tests for interleaved event-stream replay."""
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from src.stream_auditor import EventStreamAuditor, audit_event_stream


def event_record(call_id, kind, timestamp="2026-12-04T09:00:00Z"):
    return {"call_id": call_id, "event": {"type": kind, "timestamp": timestamp}}


def close_record(call_id, complete=True):
    return {"call_id": call_id, "call_closed": True, "events_complete": complete}


class EventStreamAuditorTests(unittest.TestCase):
    def test_interleaved_calls_are_emitted_when_closed(self):
        auditor = EventStreamAuditor()
        self.assertIsNone(auditor.consume(event_record("a", "balance_disclosed")))
        self.assertIsNone(auditor.consume(event_record("b", "recording_started")))
        self.assertIsNone(auditor.consume(event_record("a", "identity_verified", "2026-12-04T09:00:01Z")))
        result = auditor.consume(close_record("a"))
        self.assertEqual(result["call_id"], "a")
        self.assertEqual(result["status"], "violation")
        result = auditor.consume(close_record("b", complete=False))
        self.assertEqual(result["status"], "inconclusive")

    def test_late_event_after_close_is_rejected(self):
        auditor = EventStreamAuditor()
        auditor.consume(close_record("a"))
        with self.assertRaisesRegex(ValueError, "after call closure"):
            auditor.consume(event_record("a", "identity_verified"))

    def test_active_call_limit_is_enforced(self):
        auditor = EventStreamAuditor(max_active_calls=1)
        auditor.consume(event_record("a", "identity_verified"))
        with self.assertRaisesRegex(ValueError, "active call limit"):
            auditor.consume(event_record("b", "identity_verified"))

    def test_event_limit_is_enforced(self):
        auditor = EventStreamAuditor(max_events_per_call=1)
        auditor.consume(event_record("a", "identity_verified"))
        with self.assertRaisesRegex(ValueError, "event limit"):
            auditor.consume(event_record("a", "balance_disclosed"))

    def test_invalid_close_metadata_is_rejected(self):
        auditor = EventStreamAuditor()
        with self.assertRaisesRegex(ValueError, "events_complete must be true or false"):
            auditor.consume({"call_id": "a", "call_closed": True, "events_complete": "yes"})

    def test_jsonl_feed_writes_each_closed_call_result(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "feed.jsonl"
            target = Path(directory) / "results.jsonl"
            records = [
                event_record("a", "identity_verified"),
                event_record("a", "balance_disclosed", "2026-12-04T09:00:01Z"),
                close_record("a"),
            ]
            source.write_text("".join(json.dumps(row) + "\n" for row in records), encoding="utf-8")
            self.assertEqual(audit_event_stream(source, target), 0)
            result = json.loads(target.read_text(encoding="utf-8").strip())
            self.assertEqual(result["status"], "pass")

    def test_stdin_feed_writes_result_when_call_closes(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "results.jsonl"
            feed = "\n".join([
                json.dumps(event_record("stdin-call", "identity_verified")),
                json.dumps(event_record("stdin-call", "balance_disclosed", "2026-12-04T09:00:01Z")),
                json.dumps(close_record("stdin-call")),
            ]) + "\n"
            with patch("sys.stdin", io.StringIO(feed)):
                self.assertEqual(audit_event_stream(None, target), 0)
            result = json.loads(target.read_text(encoding="utf-8").strip())
            self.assertEqual(result["status"], "pass")

    def test_end_of_file_with_open_calls_returns_error(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "feed.jsonl"
            target = Path(directory) / "results.jsonl"
            source.write_text(json.dumps(event_record("a", "identity_verified")) + "\n", encoding="utf-8")
            self.assertEqual(audit_event_stream(source, target), 2)


if __name__ == "__main__":
    unittest.main()
