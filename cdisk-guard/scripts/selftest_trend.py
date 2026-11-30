#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""disk_trend 隔离回归测试；不读取真实磁盘、配置或历史文件。"""
import datetime
import math
import os
import sys
import unittest


HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import disk_trend as T


GIB = 1024 ** 3
TOTAL = 100 * GIB
BASE = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc).timestamp()
RESULT_KEYS = {
    "status", "direction", "confidence", "r2", "samples", "span_days",
    "daily_change_bytes", "eta_days", "threshold_pct", "free_pct",
    "message", "short_message",
}


def linear_samples(count=48, step=900, start_free=50 * GIB,
                   daily_change=-GIB, total=TOTAL, base=BASE):
    rows = []
    for index in range(count):
        elapsed_days = index * step / 86400.0
        rows.append({
            "ts": base + index * step,
            "total_bytes": total,
            "free_bytes": int(round(start_free + daily_change * elapsed_days)),
        })
    return rows


class ConfigTests(unittest.TestCase):
    def test_defaults_and_independent_normalization(self):
        expected = {
            "enabled": True,
            "sample_interval_sec": 900,
            "history_days": 30,
            "max_samples": 4000,
            "min_samples": 24,
            "min_span_hours": 6,
        }
        self.assertEqual(T.DEFAULT_TREND, expected)
        first = T.normalize_config()
        second = T.normalize_config()
        self.assertEqual(first, expected)
        self.assertIsNot(first, second)
        first["enabled"] = False
        self.assertTrue(second["enabled"])
        self.assertTrue(T.DEFAULT_TREND["enabled"])

    def test_partial_config_and_unknown_keys(self):
        raw = {"enabled": False, "sample_interval_sec": 60.5,
               "min_samples": 6, "future_option": {"ignored": True}}
        before = dict(raw)
        result = T.normalize_config(raw)
        self.assertFalse(result["enabled"])
        self.assertEqual(result["sample_interval_sec"], 60.5)
        self.assertEqual(result["min_samples"], 6)
        self.assertEqual(result["history_days"], 30)
        self.assertNotIn("future_option", result)
        self.assertEqual(raw, before)

    def test_invalid_config_is_rejected(self):
        invalid = [
            [], "trend", {"enabled": 1}, {"sample_interval_sec": 0},
            {"sample_interval_sec": True}, {"sample_interval_sec": math.inf},
            {"history_days": -1}, {"history_days": math.nan},
            {"max_samples": 1.5}, {"max_samples": False},
            {"min_samples": 2}, {"min_span_hours": 0},
        ]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError):
                    T.normalize_config(raw)


class SamplingTests(unittest.TestCase):
    def test_interval_deduplication_updates_bucket_and_does_not_mutate(self):
        original = []
        disk = {"total_bytes": TOTAL, "free_bytes": 50 * GIB}
        first = T.append_sample(original, disk, now=BASE)
        self.assertEqual(original, [])
        self.assertEqual(first, [{"ts": BASE, "total_bytes": TOTAL,
                                  "free_bytes": 50 * GIB}])

        updated = T.append_sample(
            first, {"total_bytes": TOTAL, "free_bytes": 49 * GIB},
            now=BASE + 800)
        self.assertEqual(len(updated), 1)
        self.assertEqual(updated[0]["ts"], BASE + 800)
        self.assertEqual(updated[0]["free_bytes"], 49 * GIB)
        self.assertEqual(first[0]["free_bytes"], 50 * GIB)

        boundary = T.append_sample(updated, disk, now=BASE + 900)
        self.assertEqual(len(boundary), 2)
        self.assertEqual([row["ts"] for row in boundary], [BASE + 800, BASE + 900])

    def test_out_of_order_samples_are_sorted_and_newest_bucket_wins(self):
        rows = [
            {"ts": BASE + 1000, "total_bytes": TOTAL, "free_bytes": 40 * GIB},
            {"ts": BASE, "total_bytes": TOTAL, "free_bytes": 50 * GIB},
        ]
        result = T.append_sample(
            rows, {"total_bytes": TOTAL, "free_bytes": 45 * GIB},
            now=BASE + 800)
        self.assertEqual([row["ts"] for row in result], [BASE + 800, BASE + 1000])
        self.assertEqual(result[0]["free_bytes"], 45 * GIB)
        self.assertEqual(rows[0]["ts"], BASE + 1000)

    def test_history_days_and_max_samples_prune_oldest(self):
        cfg = {"history_days": 1, "max_samples": 3, "sample_interval_sec": 60}
        timestamps = [BASE - 2 * 86400, BASE - 2 * 3600, BASE - 3600,
                      BASE, BASE + 3600]
        rows = [
            {"ts": ts, "total_bytes": TOTAL,
             "free_bytes": (50 - index) * GIB}
            for index, ts in enumerate(timestamps)
        ]
        result = T.append_sample(
            rows, {"total_bytes": TOTAL, "free_bytes": 30 * GIB},
            now=BASE + 2 * 3600, config=cfg)
        self.assertEqual(len(result), 3)
        self.assertEqual(result[0]["ts"], BASE)
        self.assertEqual(result[-1]["ts"], BASE + 2 * 3600)
        self.assertTrue(all(row["ts"] >= BASE + 2 * 3600 - 86400
                            for row in result))

    def test_disabled_sampling_only_prunes(self):
        rows = [{"ts": BASE, "total_bytes": TOTAL, "free_bytes": 50 * GIB}]
        result = T.append_sample(
            rows, {"total_bytes": TOTAL, "free_bytes": 1 * GIB},
            now=BASE + 900, config={"enabled": False})
        self.assertEqual(result, rows)
        self.assertIsNot(result, rows)

    def test_datetime_and_invalid_disk(self):
        now = datetime.datetime(2026, 1, 1, tzinfo=datetime.timezone.utc)
        result = T.append_sample(
            [], {"total_bytes": TOTAL, "free_bytes": TOTAL}, now=now)
        self.assertEqual(result[0]["ts"], BASE)
        for disk in ({}, {"total_bytes": 0, "free_bytes": 0},
                     {"total_bytes": TOTAL, "free_bytes": TOTAL + 1},
                     {"total_bytes": True, "free_bytes": 0}):
            with self.subTest(disk=disk):
                with self.assertRaises(ValueError):
                    T.append_sample([], disk, now=BASE)


class PredictionTests(unittest.TestCase):
    def assert_result_shape(self, result):
        self.assertEqual(set(result), RESULT_KEYS)
        self.assertIn(result["status"], {
            "insufficient", "stable", "draining", "recovering", "critical",
            "disabled",
        })
        self.assertIn(result["confidence"], {"low", "medium", "high"})
        self.assertIn(result["direction"], {"up", "down", "flat", "unknown"})
        self.assertTrue(result["message"])
        self.assertTrue(result["short_message"])

    def test_cross_day_regression_and_eta(self):
        rows = linear_samples(count=72, step=3600, start_free=60 * GIB,
                              daily_change=-2 * GIB)
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "draining")
        self.assertEqual(result["direction"], "down")
        self.assertAlmostEqual(result["r2"], 1.0, places=6)
        self.assertAlmostEqual(result["daily_change_bytes"], -2 * GIB, delta=1000)
        expected_eta = ((rows[-1]["free_bytes"] - 10 * GIB) / (2 * GIB))
        self.assertAlmostEqual(result["eta_days"], expected_eta, delta=0.01)
        self.assertEqual(result["span_days"], 2.958333)
        self.assertEqual(result["samples"], 72)
        self.assertEqual(result["confidence"], "high")

    def test_insufficient_sample_count(self):
        rows = linear_samples(count=23, step=3600, start_free=60 * GIB)
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["samples"], 23)
        self.assertIsNone(result["r2"])
        self.assertIsNone(result["daily_change_bytes"])
        self.assertIsNone(result["eta_days"])

    def test_insufficient_time_span(self):
        rows = linear_samples(count=48, step=60, start_free=60 * GIB,
                              daily_change=-GIB)
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "insufficient")
        self.assertLess(result["span_days"], 0.04)
        self.assertIsNone(result["eta_days"])

    def test_stable_when_fluctuation_is_small(self):
        rows = linear_samples(count=48, step=900, start_free=50 * GIB,
                              daily_change=0)
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "stable")
        self.assertEqual(result["direction"], "flat")
        self.assertEqual(result["daily_change_bytes"], 0)
        self.assertIsNone(result["eta_days"])

    def test_draining_has_positive_eta(self):
        rows = linear_samples(count=48, step=900, start_free=20 * GIB,
                              daily_change=-GIB)
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "draining")
        self.assertEqual(result["direction"], "down")
        expected_eta = (rows[-1]["free_bytes"] - 10 * GIB) / GIB
        self.assertAlmostEqual(result["eta_days"], expected_eta, delta=0.01)
        self.assertEqual(result["free_pct"], round(rows[-1]["free_bytes"] * 100.0
                                                   / TOTAL, 4))

    def test_recovering_has_no_eta(self):
        rows = linear_samples(count=48, step=900, start_free=10 * GIB,
                              daily_change=GIB)
        result = T.predict(rows, "C:\\", threshold_pct=5)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "recovering")
        self.assertEqual(result["direction"], "up")
        self.assertGreater(result["daily_change_bytes"], 0)
        self.assertIsNone(result["eta_days"])

    def test_current_below_threshold_is_critical(self):
        rows = linear_samples(count=48, step=900, start_free=5 * GIB,
                              daily_change=0)
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "critical")
        self.assertEqual(result["free_pct"], 5.0)
        self.assertIsNone(result["eta_days"])

        # 当前状态优先于历史预测；即使只有一笔也能确认 critical。
        single = T.predict(rows[-1:], "C:\\", threshold_pct=10)
        self.assertEqual(single["status"], "critical")
        self.assertEqual(single["confidence"], "low")

        # 判断使用未四舍五入的比例，避免临界值被显示精度掩盖。
        boundary = [{"ts": BASE, "total_bytes": 100000000,
                     "free_bytes": 9999999}]
        rounded = T.predict(boundary, "C:\\", threshold_pct=10)
        self.assertEqual(rounded["free_pct"], 10.0)
        self.assertEqual(rounded["status"], "critical")

    def test_disabled_short_circuits_prediction(self):
        rows = linear_samples(count=48, step=900, start_free=GIB,
                              daily_change=-GIB)
        result = T.predict(rows, "C:\\", threshold_pct=10,
                           config={"enabled": False})
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "disabled")
        self.assertEqual(result["direction"], "unknown")
        self.assertIsNone(result["r2"])
        self.assertIsNone(result["eta_days"])

    def test_one_or_two_outliers_do_not_claim_imminent_exhaustion(self):
        for positions in ((12,), (12, 35)):
            with self.subTest(positions=positions):
                rows = linear_samples(count=48, step=900, start_free=50 * GIB,
                                      daily_change=0)
                for position in positions:
                    rows[position]["free_bytes"] = GIB
                result = T.predict(rows, "C:\\", threshold_pct=5)
                self.assert_result_shape(result)
                self.assertEqual(result["status"], "stable")
                self.assertEqual(result["samples"], 48)
                self.assertIsNone(result["eta_days"])

        # 末端连续两点突降也不能单独决定趋势。
        rows = linear_samples(count=48, step=900, start_free=50 * GIB,
                              daily_change=0)
        rows[-2]["free_bytes"] = 10 * GIB
        rows[-1]["free_bytes"] = 9 * GIB
        result = T.predict(rows, "C:\\", threshold_pct=5)
        self.assertEqual(result["status"], "stable")
        self.assertIsNone(result["eta_days"])

    def test_high_noise_has_low_confidence_and_no_eta(self):
        rows = []
        for index in range(96):
            rows.append({
                "ts": BASE + index * 900,
                "total_bytes": TOTAL,
                "free_bytes": int(round(50 * GIB + math.sin(index * 1.7) * 8 * GIB)),
            })
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assert_result_shape(result)
        self.assertEqual(result["status"], "stable")
        self.assertEqual(result["confidence"], "low")
        self.assertLess(result["r2"], 0.6)
        self.assertIsNone(result["eta_days"])

    def test_invalid_samples_are_ignored_and_input_is_unchanged(self):
        rows = linear_samples(count=48, step=900, start_free=50 * GIB,
                              daily_change=0)
        rows.extend([
            None,
            {"ts": math.nan, "total_bytes": TOTAL, "free_bytes": 0},
            {"ts": BASE, "total_bytes": 0, "free_bytes": 0},
            {"ts": BASE, "total_bytes": TOTAL, "free_bytes": TOTAL + 1},
            {"ts": BASE, "total_bytes": TOTAL},
        ])
        before = [dict(row) for row in rows if isinstance(row, dict)]
        result = T.predict(rows, "C:\\", threshold_pct=10)
        self.assertEqual(result["status"], "stable")
        self.assertEqual(result["samples"], 48)
        self.assertEqual([row for row in rows if isinstance(row, dict)], before)

    def test_threshold_validation(self):
        for threshold in (-1, 101, math.nan, math.inf, True, "10"):
            with self.subTest(threshold=threshold):
                with self.assertRaises(ValueError):
                    T.predict([], "C:\\", threshold)


if __name__ == "__main__":
    unittest.main(verbosity=2)
