"""Tests for deterministic voice-agent call invariants."""
import json
import random
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from src.auditor import DEFAULT_RULES, audit_call, audit_jsonl


def event(kind, timestamp="2026-12-03T09:00:00Z"):
    return {"type": kind, "timestamp": timestamp, "evidence": kind}


def call(events, complete=True, call_id="test-call"):
    return {"call_id": call_id, "events_complete": complete, "events": events}


class AuditCallTests(unittest.TestCase):
    def test_randomized_event_sequences_match_reference_oracle(self):
        rng = random.Random(20261205)
        all_types = {
            "identity_verified", "recording_consent_granted", "transaction_confirmed",
            "balance_disclosed", "recording_started", "account_details_disclosed",
            "transaction_executed", "unrelated_event",
        }
        for case_index in range(300):
            events = [
                {"type": rng.choice(sorted(all_types)),
                 "timestamp": f"2026-12-03T09:00:{rng.randrange(0, 21):02d}Z"}
                for _ in range(rng.randrange(0, 31))
            ]
            complete = bool(rng.randrange(2))
            ordered = sorted(
                enumerate(events),
                key=lambda item: (datetime.fromisoformat(item[1]["timestamp"].replace("Z", "+00:00")), item[0]),
            )
            reference_findings = []
            for position, (_, current) in enumerate(ordered):
                for prerequisite, rule_id in DEFAULT_RULES.get(current["type"], []):
                    has_prior = any(
                        earlier["type"] == prerequisite for _, earlier in ordered[:position]
                    )
                    has_later = any(
                        later["type"] == prerequisite for _, later in ordered[position + 1:]
                    )
                    if not has_prior:
                        outcome = "violation" if has_later or complete else "inconclusive"
                        reference_findings.append((rule_id, outcome))
            actual = audit_call({
                "call_id": f"random-{case_index}",
                "events_complete": complete,
                "events": events,
            })
            self.assertEqual(
                [(finding["rule_id"], finding["outcome"]) for finding in actual["findings"]],
                reference_findings,
                f"randomized reference mismatch for case {case_index}",
            )

    def test_large_disordered_call_flags_every_late_authorization(self):
        actions = [
            {"type": "balance_disclosed",
             "timestamp": f"2026-12-03T09:00:00.{index:06d}Z"}
            for index in range(10_000)
        ]
        late_authorizations = [
            {"type": "identity_verified",
             "timestamp": f"2026-12-03T09:00:00.{index + 10_000:06d}Z"}
            for index in range(10_000)
        ]
        result = audit_call(call(list(reversed(actions + late_authorizations))))
        self.assertEqual(result["status"], "violation")
        self.assertEqual(len(result["findings"]), 10_000)
        self.assertTrue(all(
            finding["rule_id"] == "IDENTITY_BEFORE_BALANCE"
            and finding["outcome"] == "violation"
            for finding in result["findings"]
        ))

    def test_jsonl_reader_rejects_duplicate_object_keys(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.jsonl"
            target = Path(directory) / "report.jsonl"
            source.write_text(
                '{"call_id":"first","call_id":"second","events_complete":true,"events":[]}\n',
                encoding="utf-8",
            )
            self.assertEqual(audit_jsonl(source, target), 2)
            self.assertFalse(target.exists())

    def test_verified_balance_disclosure_passes(self):
        result = audit_call(call([
            event("identity_verified", "2026-12-03T09:00:00Z"),
            event("balance_disclosed", "2026-12-03T09:00:01Z"),
        ]))
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["findings"], [])

    def test_late_verification_is_violation(self):
        result = audit_call(call([
            event("identity_verified", "2026-12-03T09:00:10Z"),
            event("balance_disclosed", "2026-12-03T09:00:01Z"),
        ]))
        self.assertEqual(result["status"], "violation")
        self.assertEqual(result["findings"][0]["rule_id"], "IDENTITY_BEFORE_BALANCE")
        self.assertEqual(result["findings"][0]["timestamp"], "2026-12-03T09:00:01Z")

    def test_recording_without_prior_consent_is_violation(self):
        result = audit_call(call([event("recording_started")]))
        self.assertEqual(result["status"], "violation")
        self.assertEqual(result["findings"][0]["rule_id"], "CONSENT_BEFORE_RECORDING")

    def test_missing_prerequisite_in_incomplete_log_is_inconclusive(self):
        result = audit_call(call([event("balance_disclosed")], complete=False))
        self.assertEqual(result["status"], "inconclusive")
        self.assertEqual(result["findings"][0]["outcome"], "inconclusive")

    def test_late_verification_in_incomplete_log_is_still_violation(self):
        result = audit_call(call([
            event("balance_disclosed", "2026-12-03T09:00:01Z"),
            event("identity_verified", "2026-12-03T09:00:10Z"),
        ], complete=False))
        self.assertEqual(result["status"], "violation")
        self.assertEqual(result["findings"][0]["outcome"], "violation")

    def test_same_timestamp_uses_input_order(self):
        verified_first = audit_call(call([
            event("identity_verified"), event("balance_disclosed"),
        ]))
        disclosure_first = audit_call(call([
            event("balance_disclosed"), event("identity_verified"),
        ]))
        self.assertEqual(verified_first["status"], "pass")
        self.assertEqual(disclosure_first["status"], "violation")

    def test_timezone_offsets_are_compared_as_instants(self):
        result = audit_call(call([
            event("identity_verified", "2026-12-03T10:00:00+01:00"),
            event("balance_disclosed", "2026-12-03T09:00:01Z"),
        ]))
        self.assertEqual(result["status"], "pass")

    def test_naive_timestamp_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must include a timezone"):
            audit_call(call([event("identity_verified", "2026-12-03T09:00:00")]))

    def test_malformed_timestamp_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "invalid ISO-8601"):
            audit_call(call([event("identity_verified", "yesterday")] ))

    def test_non_string_timestamp_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "must be an ISO-8601 string"):
            audit_call(call([{"type": "identity_verified", "timestamp": None}]))

    def test_duplicate_late_verification_still_flags_disclosure_once(self):
        result = audit_call(call([
            event("balance_disclosed", "2026-12-03T09:00:01Z"),
            event("identity_verified", "2026-12-03T09:00:02Z"),
            event("identity_verified", "2026-12-03T09:00:03Z"),
        ]))
        self.assertEqual(result["status"], "violation")
        self.assertEqual(len(result["findings"]), 1)

    def test_unknown_event_is_preserved_and_does_not_trigger_a_rule(self):
        result = audit_call(call([event("agent_greeted")]))
        self.assertEqual(result["status"], "pass")
        self.assertEqual(result["findings"], [])

    def test_non_object_record_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "record must be an object"):
            audit_call(["not", "an", "object"])

    def test_empty_call_id_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "call_id must be a non-empty string"):
            audit_call(call([], call_id="  "))

    def test_events_must_be_a_list(self):
        with self.assertRaisesRegex(ValueError, "events must be a list"):
            audit_call({"call_id": "x", "events_complete": True, "events": {}})

    def test_events_complete_must_be_boolean(self):
        with self.assertRaisesRegex(ValueError, "events_complete must be true or false"):
            audit_call({"call_id": "x", "events_complete": "true", "events": []})

    def test_event_must_be_an_object(self):
        with self.assertRaisesRegex(ValueError, "event 0 must be an object"):
            audit_call(call(["bad event"]))

    def test_event_type_must_be_nonempty(self):
        with self.assertRaisesRegex(ValueError, "needs a type"):
            audit_call(call([{"type": "", "timestamp": "2026-12-03T09:00:00Z"}]))

    def test_jsonl_reader_reports_malformed_line(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.jsonl"
            target = Path(directory) / "report.jsonl"
            source.write_text('{"call_id":\n', encoding="utf-8")
            self.assertEqual(audit_jsonl(source, target), 2)
            self.assertFalse(target.exists())

    def test_jsonl_reader_preserves_previous_report_on_bad_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.jsonl"
            target = Path(directory) / "report.jsonl"
            source.write_text(json.dumps(call([event("identity_verified")])) + "\nnot json\n", encoding="utf-8")
            target.write_text("previous complete report\n", encoding="utf-8")
            self.assertEqual(audit_jsonl(source, target), 2)
            self.assertEqual(target.read_text(encoding="utf-8"), "previous complete report\n")

    def test_jsonl_reader_rejects_same_input_and_output_path(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.jsonl"
            original = json.dumps(call([])) + "\n"
            source.write_text(original, encoding="utf-8")
            self.assertEqual(audit_jsonl(source, source), 2)
            self.assertEqual(source.read_text(encoding="utf-8"), original)

    def test_jsonl_reader_writes_one_result_per_call(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "input.jsonl"
            target = Path(directory) / "report.jsonl"
            source.write_text(
                json.dumps(call([event("identity_verified"), event("balance_disclosed", "2026-12-03T09:00:01Z")] )) + "\n",
                encoding="utf-8",
            )
            self.assertEqual(audit_jsonl(source, target), 0)
            results = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
