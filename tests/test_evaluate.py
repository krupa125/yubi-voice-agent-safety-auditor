"""Tests for labeled evaluation reporting."""
import json
import tempfile
import unittest
from pathlib import Path

from evaluate import score


class EvaluationTests(unittest.TestCase):
    def test_score_reports_perfect_match_for_hand_labeled_examples(self):
        rows = [
            {"case_id": "clean", "expected_status": "pass", "call_id": "1", "events_complete": True, "events": []},
            {"case_id": "bad", "expected_status": "violation", "call_id": "2", "events_complete": True, "events": [{"type": "balance_disclosed", "timestamp": "2026-12-03T09:00:00Z"}]},
        ]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
            report = score(path)
        self.assertEqual(report["cases"], 2)
        self.assertEqual(report["accuracy"], 1.0)
        self.assertEqual(report["confusion_matrix"]["violation"]["violation"], 1)

    def test_score_rejects_unknown_expected_label(self):
        row = {"expected_status": "maybe", "call_id": "1", "events_complete": True, "events": []}
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            path.write_text(json.dumps(row) + "\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "invalid expected_status"):
                score(path)

    def test_score_rejects_duplicate_json_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "cases.jsonl"
            path.write_text(
                '{"case_id":"first","case_id":"second","expected_status":"pass",'
                '"call_id":"1","events_complete":true,"events":[]}\n',
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "duplicate JSON object key"):
                score(path)


if __name__ == "__main__":
    unittest.main()
