"""Mocked resilience & data-integrity tests for scan_stocks.py (no network, no Toast/Discord)."""
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import scan_stocks as ss  # noqa: E402


def _make_df(n=220, start=100.0, step=0.5, seed=0):
    rng = np.random.default_rng(seed)
    close = start + step * np.arange(n) + rng.normal(0, 0.2, n)
    idx = pd.bdate_range("2025-01-01", periods=n)
    return pd.DataFrame({
        "Open": close,
        "High": close + 0.5,
        "Low": close - 0.5,
        "Close": close,
        "Volume": np.full(n, 1_000_000.0),
    }, index=idx)


class TestScanResilience(unittest.TestCase):
    def test_flat_price_rsi_is_50_and_non_positive_filtered(self):
        idx = pd.bdate_range("2025-01-01", periods=60)
        flat = pd.DataFrame({"Close": np.full(60, 100.0), "Volume": np.full(60, 1e6)}, index=idx)
        self.assertAlmostEqual(ss.calculate_technical(flat)["rsi"], 50.0)

        df = _make_df(220)
        df.iloc[-1, df.columns.get_loc("Close")] = 0.0
        df.iloc[5, df.columns.get_loc("Close")] = -10.0
        tech = ss.calculate_technical(df)
        self.assertTrue(tech and tech["price"] > 0 and np.isfinite(tech["ema_dist"]))

        self.assertEqual(ss.calculate_technical(None), {})
        self.assertEqual(ss.calculate_technical(pd.DataFrame()), {})
        self.assertEqual(ss.calculate_technical(_make_df(30)), {})

    def test_retry_call_succeeds_and_timeout_does_not_hang(self):
        calls = {"n": 0}
        def flaky():
            calls["n"] += 1
            if calls["n"] < 2:
                raise RuntimeError("transient")
            return "ok"
        with patch.object(ss.time, "sleep", lambda s: None):
            self.assertEqual(ss._retry_call(flaky, retries=3, backoff=0), "ok")
        self.assertEqual(calls["n"], 2)

        start = time.time()
        with self.assertRaises(TimeoutError):
            ss._retry_call(lambda: threading.Event().wait(5), retries=1, backoff=0, timeout=0.15)
        self.assertLess(time.time() - start, 1.5)

    def test_extract_ticker_df_multiindex_both_orders(self):
        a, b = _make_df(60), _make_df(60, seed=1)
        batch = pd.concat({"AAA": a, "BBB": b}, axis=1)
        self.assertEqual(len(ss._extract_ticker_df(batch, "AAA", ["AAA", "BBB"])), 60)
        self.assertEqual(len(ss._extract_ticker_df(batch.swaplevel(axis=1), "BBB", ["AAA", "BBB"])), 60)
        self.assertTrue(ss._extract_ticker_df(batch, "MISSING", ["AAA", "BBB"]).empty)

    def test_main_skips_bad_ticker_and_writes_summary(self):
        idx = pd.bdate_range("2025-06-01", periods=120)
        spx = np.linspace(4000, 5000, 120)
        macro_df = pd.concat({"Close": pd.DataFrame({
            "^GSPC": spx, "^NDX": spx, "^VIX": np.full(120, 15.0),
            "^TNX": np.full(120, 4.2), "THB=X": np.full(120, 34.0),
        }, index=idx)}, axis=1)

        def fake_download(tickers, *a, **k):
            if "^GSPC" in tickers:
                return macro_df
            frames = {s: _make_df(220, seed=i) for i, s in enumerate(tickers) if s != "NVDA"}
            return pd.concat(frames, axis=1)

        class FakeTicker:
            def __init__(self, sym, **kw):
                self.sym = sym
            @property
            def info(self):
                if self.sym == "AMZN":
                    raise ConnectionError("info timeout")
                return {"revenueGrowth": 0.25, "earningsGrowth": 0.25, "forwardPE": 22, "pegRatio": 1.0,
                        "totalDebt": 1, "freeCashflow": 100}
            def history(self, period="1y"):
                return pd.DataFrame() if self.sym == "NVDA" else _make_df(220)

        with tempfile.TemporaryDirectory() as td:
            fake_file = os.path.join(td, "scan_stocks.py")
            with patch.object(ss, "__file__", fake_file), \
                 patch.object(ss, "load_latest_portfolio", lambda: None), \
                 patch.object(ss, "save_refreshed_portfolio", lambda *a, **k: None), \
                 patch.object(ss, "PORTFOLIO_HOLDINGS", {}), \
                 patch.object(ss, "MAX_RETRIES", 1), \
                 patch.object(ss, "RETRY_BACKOFF", 0), \
                 patch.object(ss.yf, "download", fake_download), \
                 patch.object(ss.yf, "Ticker", FakeTicker), \
                 patch("win_toast.send_windows_notification", lambda *a, **k: None), \
                 patch("discord_notifier.send_discord_notification", lambda *a, **k: None):
                ss.main()
            report = open(os.path.join(td, "latest_report.txt"), encoding="utf-8").read()
            self.assertIn("⚠️ Ticker ที่ข้าม/ดึงข้อมูลไม่ได้ (2 ตัว):", report)
            self.assertIn("• NVDA:", report)
            self.assertIn("• AMZN:", report)
            self.assertIn("TSM", report)


if __name__ == "__main__":
    unittest.main()
