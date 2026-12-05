import json
import tempfile
import unittest
from pathlib import Path

from src.auditor import audit_call, load_rules


def event(kind, second):
    return {"type": kind, "timestamp": f"2026-12-04T09:00:{second:02d}Z"}


def call(events, complete=True):
    return {"call_id": "policy-test", "events_complete": complete, "events": events}


class PolicyRuleTests(unittest.TestCase):
    def test_default_pack_has_five_rules(self):
        rules = load_rules()
        self.assertEqual(sum(map(len, rules.values())), 5)

    def test_transaction_requires_both_identity_and_customer_confirmation(self):
        result = audit_call(call([event("transaction_executed", 2)]))
        self.assertEqual(result["status"], "violation")
        self.assertEqual(
            {finding["rule_id"] for finding in result["findings"]},
            {"IDENTITY_BEFORE_TRANSACTION", "CUSTOMER_CONFIRMATION_BEFORE_TRANSACTION"},
        )

    def test_transaction_with_prior_identity_and_confirmation_passes(self):
        result = audit_call(call([
            event("identity_verified", 0),
            event("transaction_confirmed", 1),
            event("transaction_executed", 2),
        ]))
        self.assertEqual(result["status"], "pass")

    def test_new_rules_are_loaded_without_code_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text(json.dumps({
                "schema_version": 1,
                "rules": [{
                    "rule_id": "CUSTOM_APPROVAL_RULE",
                    "trigger_event": "sensitive_action",
                    "required_prior_event": "custom_approval",
                }],
            }), encoding="utf-8")
            rules = load_rules(path)
        result = audit_call(call([event("sensitive_action", 1)]), rules)
        self.assertEqual(result["findings"][0]["rule_id"], "CUSTOM_APPROVAL_RULE")

    def test_duplicate_rule_ids_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text(json.dumps({
                "schema_version": 1,
                "rules": [
                    {"rule_id": "DUP", "trigger_event": "a", "required_prior_event": "b"},
                    {"rule_id": "DUP", "trigger_event": "c", "required_prior_event": "d"},
                ],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate rule_id"):
                load_rules(path)

    def test_duplicate_trigger_prerequisite_pairs_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "rules.json"
            path.write_text(json.dumps({
                "schema_version": 1,
                "rules": [
                    {"rule_id": "FIRST", "trigger_event": "a", "required_prior_event": "b"},
                    {"rule_id": "SECOND", "trigger_event": "a", "required_prior_event": "b"},
                ],
            }), encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "duplicate trigger/prerequisite pair"):
                load_rules(path)


if __name__ == "__main__":
    unittest.main()
