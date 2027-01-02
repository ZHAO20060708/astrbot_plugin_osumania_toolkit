from __future__ import annotations

import unittest

from astrbot_plugin_osumania_toolkit.algorithm.acc import (
    calculate_acc,
    calculate_acc_change,
    calculate_acc_from_dan,
    calculate_note_counts,
    parse_acc_cmd,
)
from astrbot_plugin_osumania_toolkit.data.dan import dan_data


class AccCommandTests(unittest.TestCase):
    def test_out_of_range_and_nonfinite_values(self):
        for calculate in (calculate_acc, calculate_acc_change):
            for value in ("nan", "inf", "101", "-1", "NaN"):
                result, error = calculate([120], value)
                self.assertIsNone(result, (calculate, value))
                self.assertTrue(error)
        for value in ("99-100-10-10", "99-98-10-10"):
            result, error = calculate_acc_from_dan("beta", value)
            self.assertIsNone(result)
            self.assertIn("首", error)

    def test_reverse_roundoff_can_reach_100_or_zero(self):
        counts = [5000, 400, 50]
        for scores in ("99.97-100-100", "12.34-0-0"):
            cumulative, _ = calculate_acc_change(counts, scores)
            values, err = calculate_acc(counts, "-".join(map(str, cumulative)))
            self.assertIsNone(err)
            self.assertTrue(all(0 <= v <= 100 for v in values))

    def test_single_song_scalar_and_single_note(self):
        for value in ("99.5", "100", "0"):
            self.assertEqual(parse_acc_cmd("b123 1 " + value)[1:4], (value, 123, 1))
        self.assertEqual(calculate_note_counts([(1000, 1, 1000)], 1), [1])

    def test_beta_with_acc_does_not_parse_as_bid(self):
        dan_name, acc_str, bid, num_songs, sv2, rev, errs = parse_acc_cmd(
            "beta 95.99-95.14-95.52-96.45"
        )
        self.assertEqual(dan_name, "beta")
        self.assertEqual(acc_str, "95.99-95.14-95.52-96.45")
        self.assertIsNone(bid)
        self.assertFalse(sv2)
        self.assertFalse(rev)
        self.assertEqual(errs, [])
        res, err = calculate_acc_from_dan(dan_name, acc_str, sv2)
        self.assertIsNone(err)
        self.assertEqual(len(res), 4)

    def test_beta_without_acc_and_eta(self):
        self.assertEqual(parse_acc_cmd("beta")[0], "beta")
        self.assertEqual(parse_acc_cmd("beta")[6], [])
        self.assertEqual(parse_acc_cmd("eta")[0], "eta")
        self.assertEqual(parse_acc_cmd("eta")[6], [])

    def test_all_builtin_dans_parse_without_bid_error(self):
        for key in dan_data.dan_notes:
            dan_name, _, bid, _, _, _, errs = parse_acc_cmd(key)
            self.assertEqual(dan_name, key, f"failed for dan={key}")
            self.assertIsNone(bid, f"unexpected bid for dan={key}")
            self.assertEqual(errs, [], f"unexpected errs for dan={key}: {errs}")

    def test_sv2_unsupported_dan_reports_sv2_error_in_both_orders(self):
        for text in ("beta -sv2", "-sv2 beta"):
            dan_name, _, bid, _, sv2, _, errs = parse_acc_cmd(text)
            self.assertEqual(dan_name, "beta")
            self.assertIsNone(bid)
            self.assertTrue(sv2)
            self.assertTrue(any("ScoreV2" in e for e in errs), errs)

    def test_valid_and_invalid_bid_still_work(self):
        dan_name, acc_str, bid, _, _, _, errs = parse_acc_cmd("b12345 95-95-95-95")
        self.assertIsNone(dan_name)
        self.assertEqual(bid, 12345)
        self.assertEqual(acc_str, "95-95-95-95")
        self.assertEqual(errs, [])

        _, _, bid2, _, _, _, errs2 = parse_acc_cmd("babc")
        self.assertIsNone(bid2)
        self.assertTrue(any("无效的谱面ID: abc" in e for e in errs2), errs2)

    def test_unknown_6k_dan_returns_empty_selection(self):
        dan_name, _, bid, _, _, _, errs = parse_acc_cmd("6k4dan")
        self.assertIsNone(dan_name)
        self.assertIsNone(bid)
        self.assertEqual(errs, [])


if __name__ == "__main__":
    unittest.main()
