import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from src.transaction_gate import TransactionConflictError, TransactionExecutionGate


class TransactionExecutionGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.database = Path(self.temp.name) / "transactions.sqlite3"

    def tearDown(self):
        self.temp.cleanup()

    def test_replay_returns_the_same_fill_without_a_second_row(self):
        gate = TransactionExecutionGate(self.database)
        first = gate.execute_once("txn-1", {"amount_minor": 2500, "currency": "INR"})
        second = gate.execute_once("txn-1", {"currency": "INR", "amount_minor": 2500})
        self.assertEqual(first["fill_id"], second["fill_id"])
        self.assertFalse(first["replayed"])
        self.assertTrue(second["replayed"])
        self.assertEqual(gate.fill_count("txn-1"), 1)
        gate.close()

    def test_reusing_idempotency_key_with_changed_payload_is_rejected(self):
        gate = TransactionExecutionGate(self.database)
        gate.execute_once("txn-1", {"amount_minor": 2500, "currency": "INR"})
        with self.assertRaisesRegex(TransactionConflictError, "different details"):
            gate.execute_once("txn-1", {"amount_minor": 2501, "currency": "INR"})
        self.assertEqual(gate.fill_count("txn-1"), 1)
        gate.close()

    def test_concurrent_retries_across_connections_create_one_fill(self):
        request = {"amount_minor": 9900, "currency": "USD"}

        def submit(_):
            gate = TransactionExecutionGate(self.database)
            try:
                return gate.execute_once("txn-concurrent", request)
            finally:
                gate.close()

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(submit, range(24)))
        self.assertEqual(len({item["fill_id"] for item in results}), 1)
        check = TransactionExecutionGate(self.database)
        self.assertEqual(check.fill_count("txn-concurrent"), 1)
        check.close()

    def test_self_test_proves_local_at_most_once_invariant(self):
        gate = TransactionExecutionGate(self.database)
        result = gate.self_test()
        self.assertEqual(result["attempts"], 2)
        self.assertEqual(result["simulated_fills"], 1)
        self.assertTrue(result["same_fill_id_on_replay"])
        self.assertIn("external processor", result["scope"])
        gate.close()

    def test_amount_and_currency_are_validated(self):
        gate = TransactionExecutionGate(self.database)
        with self.assertRaisesRegex(ValueError, "positive integer"):
            gate.execute_once("txn-1", {"amount_minor": True, "currency": "INR"})
        with self.assertRaisesRegex(ValueError, "three-letter"):
            gate.execute_once("txn-2", {"amount_minor": 1, "currency": "inr"})
        gate.close()


if __name__ == "__main__":
    unittest.main()
