import unittest

from benchmark import run


class BenchmarkTests(unittest.TestCase):
    def test_repeated_benchmark_reports_sample_statistics(self):
        result = run(12, 3)
        self.assertEqual(result["runs"], 3)
        self.assertEqual(len(result["per_run"]), 3)
        self.assertEqual(len(result["throughput_calls_per_second_samples"]), 3)
        self.assertGreater(result["throughput_calls_per_second_median"], 0)
        self.assertGreaterEqual(result["throughput_calls_per_second_stdev"], 0)

    def test_benchmark_rejects_nonpositive_workload(self):
        with self.assertRaisesRegex(ValueError, "must be positive"):
            run(0, 2)


if __name__ == "__main__":
    unittest.main()
