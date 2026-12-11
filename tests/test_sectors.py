"""Pure in-memory unit tests for sector-adaptive scoring, ETF tiers, and portfolio caps.

No network calls, no Discord webhooks/bots, and no Windows Toast notifications.
"""
import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import scan_stocks
from scanner import indicators, scoring, sectors


EXPECTED_FV_KEYS = {
    "is_etf",
    "sector_raw",
    "industry",
    "fund_score",
    "val_score",
    "risk_score",
    "portfolio_fit",
    "fwd_pe",
    "peg",
    "rev_growth",
    "market_cap",
    "earnings_days",
    "earnings_soon",
}


def _bull_macro():
    return {"regime": "Risk-On (Bull)", "macro_score": 15, "hurdle": 82, "10y_yield": 4.1}


def _risk_off_macro(y10=4.1):
    return {"regime": "Risk-Off (Bear)", "macro_score": 6, "hurdle": 88, "10y_yield": y10}


def _clean_tech():
    return {
        "price": 150.0,
        "ema20": 148.0,
        "ema50": 140.0,
        "ema200": 120.0,
        "ema_dist": 1.3,
        "rsi": 55.0,
        "atr": 3.0,
    }


def _clean_fv(sector_raw="Technology"):
    return {
        "is_etf": False,
        "sector_raw": sector_raw,
        "industry": sector_raw,
        "fund_score": 25,
        "val_score": 15,
        "risk_score": 8,
        "portfolio_fit": 5,
        "fwd_pe": 25.0,
        "peg": 1.3,
        "rev_growth": "20.0%",
        "market_cap": 500e9,
        "earnings_days": 30,
        "earnings_soon": False,
    }


class TestSectorProfilesLookup(unittest.TestCase):
    def test_all_named_profiles_and_default_fallback(self):
        expected_names = [
            "Technology",
            "Semiconductors",
            "Communication Services",
            "Consumer Cyclical",
            "Healthcare",
            "Consumer Defensive",
            "Financial Services",
            "Utilities",
            "Energy",
            "Real Estate",
            "Industrials",
            "Basic Materials",
            "DEFAULT",
        ]
        for name in expected_names:
            self.assertIn(name, sectors.SECTOR_PROFILES)
            self.assertIs(sectors.get_sector_profile(name), sectors.SECTOR_PROFILES[name])

        # Industry specialization & partial match for Semiconductors
        self.assertIs(
            sectors.get_sector_profile("Technology", industry="Semiconductors"),
            sectors.SECTOR_PROFILES["Semiconductors"],
        )
        self.assertIs(
            sectors.get_sector_profile("Technology", industry="Semiconductor Equipment & Materials"),
            sectors.SECTOR_PROFILES["Semiconductors"],
        )

        # Whitespace stripping & unknown/empty/None fallbacks
        self.assertIs(sectors.get_sector_profile("  Healthcare  "), sectors.SECTOR_PROFILES["Healthcare"])
        self.assertIs(sectors.get_sector_profile("UnknownSector"), sectors.SECTOR_PROFILES["DEFAULT"])
        self.assertIs(sectors.get_sector_profile(""), sectors.SECTOR_PROFILES["DEFAULT"])
        self.assertIs(sectors.get_sector_profile(None), sectors.SECTOR_PROFILES["DEFAULT"])
        self.assertIs(sectors.get_sector_profile(None, industry=None), sectors.SECTOR_PROFILES["DEFAULT"])


class TestSectorAdaptiveScoring(unittest.TestCase):
    def test_technology_and_semiconductors_fundamentals(self):
        tech = sectors.get_sector_profile("Technology")
        semi = sectors.get_sector_profile("Technology", industry="Semiconductors")

        high_growth = {"rev_growth": 0.25, "earnings_growth": 0.28, "profit_margins": 0.25, "roe": 0.25}
        self.assertGreaterEqual(sectors.score_fundamentals(high_growth, tech), 26)
        self.assertEqual(sectors.score_fundamentals(high_growth, tech), 30)
        self.assertEqual(sectors.score_fundamentals(high_growth, semi), 30)

        cash_burn = {"rev_growth": -0.15, "earnings_growth": -0.40, "profit_margins": -0.25, "roe": -0.10}
        self.assertLessEqual(sectors.score_fundamentals(cash_burn, tech), 5)
        self.assertEqual(sectors.score_fundamentals(cash_burn, tech), 0)

    def test_first_match_short_circuit_and_negative_pm_roe_guard(self):
        tech = sectors.get_sector_profile("Technology")
        # 0.30 matches only first pos_tier (+7), not 7+4+2
        self.assertEqual(sectors.score_fundamentals({"rev_growth": 0.30}, tech), 19)
        # -0.10 matches only first neg_tier (-4), not -4-2
        self.assertEqual(sectors.score_fundamentals({"rev_growth": -0.10}, tech), 8)
        # Negative profit margin blocks positive ROE bonus (12 - 4 = 8, not 10)
        self.assertEqual(sectors.score_fundamentals({"profit_margins": -0.05, "roe": 0.30}, tech), 8)

    def test_communication_services_and_consumer_cyclical(self):
        for name in ("Communication Services", "Consumer Cyclical"):
            prof = sectors.get_sector_profile(name)
            m = {"rev_growth": 0.18, "earnings_growth": 0.18, "profit_margins": 0.18, "roe": 0.18}
            self.assertEqual(sectors.score_fundamentals(m, prof), 30)

    def test_healthcare_and_consumer_defensive_outscore_tech_on_moderate_growth(self):
        moderate = {"rev_growth": 0.10, "earnings_growth": 0.10, "profit_margins": 0.15, "roe": 0.18}
        tech_score = sectors.score_fundamentals(moderate, sectors.get_sector_profile("Technology"))
        for name in ("Healthcare", "Consumer Defensive"):
            hc_score = sectors.score_fundamentals(moderate, sectors.get_sector_profile(name))
            self.assertGreaterEqual(hc_score, 27)
            self.assertGreater(hc_score, tech_score)

    def test_financial_services_fundamentals_valuation_and_roe_bank_risk(self):
        fin = sectors.get_sector_profile("Financial Services")
        strong_bank = {"rev_growth": 0.06, "earnings_growth": 0.06, "profit_margins": 0.25, "roe": 0.18}
        self.assertEqual(sectors.score_fundamentals(strong_bank, fin), 30)

        # Missing ROE must skip tier evaluation (no false -3 penalty)
        self.assertEqual(sectors.score_fundamentals({"roe": None}, fin), 12)
        self.assertEqual(sectors.score_fundamentals({"roe": 0.02}, fin), 9)

        # P/B sanity check on Financial Services (pb_bench=2.0)
        self.assertEqual(sectors.score_valuation({"fwd_pe": 12.0, "pb": 1.2}, fin), 19)  # 9 + 8 + 2
        self.assertEqual(sectors.score_valuation({"fwd_pe": 12.0, "pb": 3.5}, fin), 15)  # 9 + 8 - 2

        # roe_bank risk mode ignores missing FCF
        self.assertEqual(sectors.score_balance_risk({"roe": 0.15, "fcf": None}, fin), 9)
        self.assertEqual(sectors.score_balance_risk({"roe": 0.08, "fcf": None}, fin), 7)
        self.assertEqual(sectors.score_balance_risk({"roe": 0.0, "fcf": None}, fin), 3)
        self.assertEqual(sectors.score_balance_risk({"roe": None, "fcf": None}, fin), 6)

    def test_utilities_energy_real_estate_industrials_basic_materials(self):
        for name, expected_pe in (("Utilities", 20), ("Energy", 18), ("Real Estate", 22)):
            prof = sectors.get_sector_profile(name)
            self.assertEqual(prof["pe_bench"], expected_pe)
            self.assertEqual(prof["risk_mode"], "infra_debt")

            # Lower growth bars + decimal div_yield >= 0.03 bonus (+3)
            m = {
                "rev_growth": 0.05,
                "earnings_growth": 0.06,
                "profit_margins": 0.13,
                "roe": 0.12,
                "div_yield": 0.04,
            }
            self.assertEqual(sectors.score_fundamentals(m, prof), 30)
            self.assertEqual(sectors.score_fundamentals({"div_yield": 0.03}, prof), 15)
            self.assertEqual(sectors.score_fundamentals({"div_yield": 0.025}, prof), 12)

        ind = sectors.get_sector_profile("Industrials")
        mat = sectors.get_sector_profile("Basic Materials")
        self.assertEqual(
            sectors.score_fundamentals(
                {"rev_growth": 0.11, "earnings_growth": 0.13, "profit_margins": 0.13, "roe": 0.16}, ind
            ),
            30,
        )
        self.assertEqual(
            sectors.score_fundamentals(
                {"rev_growth": 0.09, "earnings_growth": 0.11, "profit_margins": 0.13, "roe": 0.13}, mat
            ),
            30,
        )

    def test_infra_debt_vs_fcf_debt_tolerance(self):
        util = sectors.get_sector_profile("Utilities")
        tech = sectors.get_sector_profile("Technology")

        # Debt/FCF = 3.0: infra (<3.5 -> +4 = 10) vs fcf_debt (<3.5 -> +2 = 8)
        m3 = {"fcf": 100.0, "total_debt": 300.0}
        self.assertGreater(sectors.score_balance_risk(m3, util), sectors.score_balance_risk(m3, tech))
        self.assertEqual(sectors.score_balance_risk(m3, util), 10)
        self.assertEqual(sectors.score_balance_risk(m3, tech), 8)

        # Debt/FCF = 5.0: infra (<6.0 -> +2 = 8) vs fcf_debt (>4.5 -> -1 = 5)
        m5 = {"fcf": 100.0, "total_debt": 500.0}
        self.assertEqual(sectors.score_balance_risk(m5, util), 8)
        self.assertEqual(sectors.score_balance_risk(m5, tech), 5)

        # Cash burn: infra vs fcf_debt
        self.assertEqual(sectors.score_balance_risk({"fcf": -10.0, "total_debt": 50.0}, util), 3)
        self.assertEqual(sectors.score_balance_risk({"fcf": -10.0, "total_debt": 50.0}, tech), 2)
        self.assertEqual(sectors.score_balance_risk({"fcf": -10.0, "total_debt": 0.0}, util), 4)
        self.assertEqual(sectors.score_balance_risk({"fcf": -10.0, "total_debt": 0.0}, tech), 3)

    def test_valuation_sector_pe_bench_and_peg_cross_check(self):
        tech = sectors.get_sector_profile("Technology")
        fin = sectors.get_sector_profile("Financial Services")

        # Same fwd_pe=24 scores higher in Tech (pe_bench=35) than Financial Services (pe_bench=18)
        self.assertGreater(
            sectors.score_valuation({"fwd_pe": 24.0}, tech),
            sectors.score_valuation({"fwd_pe": 24.0}, fin),
        )
        # Low PEG (<1.2 -> +9) still gets extreme P/E cross-check (-2) when fwd_pe > pe_bench * 1.8
        self.assertEqual(sectors.score_valuation({"peg": 1.0, "fwd_pe": 70.0}, tech), 16)
        # Negative forward PE penalty
        self.assertEqual(sectors.score_valuation({"fwd_pe": -10.0}, tech), 5)

    def test_nan_inf_bool_magicmock_safety_and_clamping(self):
        fin = sectors.get_sector_profile("Financial Services")
        util = sectors.get_sector_profile("Utilities")

        bad_vals = [None, float("nan"), float("inf"), float("-inf"), True, False, "N/A", MagicMock()]
        for bad in bad_vals:
            f = sectors.score_fundamentals(
                {"rev_growth": bad, "earnings_growth": bad, "profit_margins": bad, "roe": bad, "div_yield": bad},
                fin,
            )
            v = sectors.score_valuation({"peg": bad, "fwd_pe": bad, "pb": bad}, fin)
            r_bank = sectors.score_balance_risk({"roe": bad, "fcf": bad, "total_debt": bad}, fin)
            r_util = sectors.score_balance_risk({"fcf": bad, "total_debt": bad}, util)
            self.assertEqual(f, 12)
            self.assertEqual(v, 9)
            self.assertEqual(r_bank, 6)
            self.assertEqual(r_util, 6)

        # Non-dict guards & missing_all_fund cap
        self.assertEqual(sectors.score_fundamentals(None, None), 12)
        self.assertEqual(sectors.score_valuation("bad", "bad"), 9)
        self.assertEqual(sectors.score_balance_risk(None, None), 6)
        self.assertEqual(
            sectors.score_fundamentals({"div_yield": 0.05, "missing_all_fund": True}, util),
            12,
        )

        # Extreme output clamping [0, 30], [0, 20], [0, 10]
        extreme_hi = {"rev_growth": 5.0, "earnings_growth": 5.0, "profit_margins": 0.9, "roe": 0.9, "div_yield": 0.2}
        extreme_lo = {"rev_growth": -5.0, "earnings_growth": -5.0, "profit_margins": -0.9, "roe": -0.9}
        self.assertTrue(0 <= sectors.score_fundamentals(extreme_hi, util) <= 30)
        self.assertTrue(0 <= sectors.score_fundamentals(extreme_lo, fin) <= 30)
        self.assertTrue(0 <= sectors.score_valuation({"peg": 0.2, "pb": 0.5}, fin) <= 20)
        self.assertTrue(0 <= sectors.score_valuation({"peg": 10.0, "pb": 10.0}, fin) <= 20)
        self.assertTrue(0 <= sectors.score_balance_risk({"fcf": 1e9, "total_debt": 0.0}, util) <= 10)


class TestEtfTiersAndMacro(unittest.TestCase):
    def test_core_and_unknown_etf_always_55(self):
        macros = [_bull_macro(), _risk_off_macro(), {"regime": "Neutral", "10y_yield": 4.0}, None]
        for sym in ("VOO", "VTI", "SPY", "IVV", "XYZ", "", None):
            for macro in macros:
                scores = sectors.score_etf_profile(sym, macro=macro)
                self.assertEqual(scores, (25, 16, 9, 5), f"Failed for {sym} under {macro}")
                self.assertEqual(sum(scores), 55)

    def test_growth_etfs(self):
        for sym in ("QQQM", "QQQ", "SMH", "XLK"):
            self.assertEqual(sum(sectors.score_etf_profile(sym, macro=_bull_macro())), 56)
            self.assertEqual(sum(sectors.score_etf_profile(sym, macro=_risk_off_macro())), 52)
            self.assertEqual(sum(sectors.score_etf_profile(sym, macro=None)), 55)
        # Whitespace & lowercase normalization
        self.assertEqual(sum(sectors.score_etf_profile("  qqqm ", macro=_bull_macro())), 56)

    def test_defensive_etfs(self):
        for sym in ("SCHD", "XLV", "XLU", "XLP"):
            self.assertEqual(sum(sectors.score_etf_profile(sym, macro=_bull_macro())), 53)
            self.assertEqual(sum(sectors.score_etf_profile(sym, macro=_risk_off_macro())), 57)
            self.assertEqual(sum(sectors.score_etf_profile(sym, macro=None)), 55)

    def test_commodity_etfs_and_non_numeric_10y_yield(self):
        for sym in ("GLD", "SLV", "USO"):
            base = sectors.score_etf_profile(sym, macro={"regime": "Risk-On (Bull)", "10y_yield": 4.0})
            self.assertEqual(base, (24, 16, 8, 5))
            self.assertEqual(sum(base), 53)

            off = sectors.score_etf_profile(sym, macro=_risk_off_macro(y10=4.0))
            self.assertEqual(off, (24, 16, 10, 5))
            self.assertEqual(sum(off), 55)

            hi_yield = sectors.score_etf_profile(sym, macro={"regime": "Risk-On (Bull)", "10y_yield": 4.5})
            self.assertEqual(hi_yield, (24, 16, 10, 5))
            self.assertEqual(sum(hi_yield), 55)

            na_yield = sectors.score_etf_profile(sym, macro={"regime": "Risk-On (Bull)", "10y_yield": "N/A"})
            self.assertEqual(na_yield, (24, 16, 8, 5))

            nan_yield = sectors.score_etf_profile(sym, macro={"regime": "Risk-On (Bull)", "10y_yield": float("nan")})
            self.assertEqual(nan_yield, (24, 16, 8, 5))


class TestExtensibilityContract(unittest.TestCase):
    def test_add_sector_and_etf_via_dict_patch_only(self):
        minimal_sector = {
            "rev_bars": (((0.12, 7),), ((-0.05, -4),)),
            "earn_bars": (((0.12, 7),), ((-0.05, -4),)),
            "pm_bar": (((0.15, 4),), ((0.0, -4),)),
            "roe_bar": (((0.15, 2),), ()),
            "pe_bench": 26,
        }
        with patch.dict(sectors.SECTOR_PROFILES, {"Aerospace": minimal_sector}), \
             patch.dict(sectors.ETF_TIERS, {"ARKK": "GROWTH"}):
            prof = sectors.get_sector_profile("Aerospace")
            self.assertIs(prof, minimal_sector)
            self.assertEqual(
                sectors.score_fundamentals(
                    {"rev_growth": 0.15, "earnings_growth": 0.15, "profit_margins": 0.20, "roe": 0.20}, prof
                ),
                30,
            )
            self.assertEqual(sectors.score_valuation({"fwd_pe": 18.0}, prof), 17)
            self.assertEqual(sectors.score_balance_risk({"fcf": 100.0, "total_debt": 100.0}, prof), 10)
            self.assertEqual(sum(sectors.score_etf_profile("ARKK", macro=_bull_macro())), 56)


class TestAnalyzeFundamentalsBackwardCompatibility(unittest.TestCase):
    def test_etf_fast_path_never_touches_info_and_preserves_13_keys(self):
        class GuardedTicker:
            ticker = "QQQM"

            @property
            def info(self):
                raise AssertionError("is_etf=True fast path must NOT access ticker_obj.info")

        # Old 3-arg call
        res3 = indicators.analyze_fundamentals_and_valuation(GuardedTicker(), True, None)
        self.assertEqual(set(res3.keys()), EXPECTED_FV_KEYS)
        self.assertTrue(res3["is_etf"])
        self.assertEqual(res3["fund_score"] + res3["val_score"] + res3["risk_score"] + res3["portfolio_fit"], 55)

        # New 5-arg call with Risk-On macro
        res5 = indicators.analyze_fundamentals_and_valuation(
            GuardedTicker(), is_etf=True, info=None, ticker_sym="QQQM", macro=_bull_macro()
        )
        self.assertEqual(set(res5.keys()), EXPECTED_FV_KEYS)
        self.assertEqual(res5["fund_score"] + res5["val_score"] + res5["risk_score"] + res5["portfolio_fit"], 56)

    def test_quotetype_etf_detection_and_magicmock_ticker_guard(self):
        mock_ticker = MagicMock()
        # Mock's .ticker is a MagicMock, not str; quoteType=='ETF' should still work via info['symbol']
        etf_info = {"quoteType": "ETF", "symbol": "SCHD", "category": "Large Value"}
        res = indicators.analyze_fundamentals_and_valuation(
            mock_ticker, is_etf=False, info=etf_info, macro=_risk_off_macro()
        )
        self.assertEqual(set(res.keys()), EXPECTED_FV_KEYS)
        self.assertTrue(res["is_etf"])
        self.assertEqual(res["industry"], "Large Value")
        self.assertEqual(res["fund_score"] + res["val_score"] + res["risk_score"] + res["portfolio_fit"], 57)

        # info=None reads from ticker_obj.info
        mock_ticker.info = {"quoteType": "ETF", "symbol": "VOO"}
        res_from_obj = indicators.analyze_fundamentals_and_valuation(mock_ticker, is_etf=False, info=None)
        self.assertTrue(res_from_obj["is_etf"])
        self.assertEqual(
            res_from_obj["fund_score"] + res_from_obj["val_score"] + res_from_obj["risk_score"] + res_from_obj["portfolio_fit"],
            55,
        )

    def test_equity_13_keys_nan_debt_mcap_and_dividend_yield_normalization(self):
        base_info = {
            "sector": "Utilities",
            "industry": "Utilities - Regulated Electric",
            "revenueGrowth": 0.01,
            "earningsGrowth": 0.01,
            "profitMargins": 0.08,
            "returnOnEquity": 0.08,
            "totalDebt": float("nan"),
            "marketCap": float("nan"),
        }
        # Baseline without dividend yield: 12 + 2(rev>0) + 2(earn>0) + 1(pm>0.06) = 17
        res_none = indicators.analyze_fundamentals_and_valuation(None, False, dict(base_info))
        self.assertEqual(set(res_none.keys()), EXPECTED_FV_KEYS)
        self.assertFalse(res_none["is_etf"])
        self.assertEqual(res_none["market_cap"], 0.0)
        self.assertEqual(res_none["fund_score"], 17)

        # trailingAnnualDividendYield=0.04 -> +3 bonus
        res_trail_4 = indicators.analyze_fundamentals_and_valuation(
            None, False, {**base_info, "trailingAnnualDividendYield": 0.04}
        )
        self.assertEqual(res_trail_4["fund_score"], 20)

        # trailingAnnualDividendYield=0.28 (28% decimal, must NOT be /100) -> +3 bonus
        res_trail_28 = indicators.analyze_fundamentals_and_valuation(
            None, False, {**base_info, "trailingAnnualDividendYield": 0.28}
        )
        self.assertEqual(res_trail_28["fund_score"], 20)

        # dividendYield=0.04 (decimal test mock) -> +3 bonus
        res_div_dec = indicators.analyze_fundamentals_and_valuation(
            None, False, {**base_info, "dividendYield": 0.04}
        )
        self.assertEqual(res_div_dec["fund_score"], 20)

        # dividendYield=4.0 (yfinance percentage 4.0%) -> +3 bonus
        res_div_pct = indicators.analyze_fundamentals_and_valuation(
            None, False, {**base_info, "dividendYield": 4.0}
        )
        self.assertEqual(res_div_pct["fund_score"], 20)

        # dividendYield=0.20 (yfinance percentage 0.20% -> 0.002) -> NO bonus
        res_div_tiny = indicators.analyze_fundamentals_and_valuation(
            None, False, {**base_info, "dividendYield": 0.20}
        )
        self.assertEqual(res_div_tiny["fund_score"], 17)


class TestSectorCapsIntegration(unittest.TestCase):
    def test_exports_preserved_on_scoring_and_scan_stocks(self):
        self.assertEqual(scoring.SEMI_TICKERS, set(sectors.SECTOR_CAPS["Semi"]["tickers"]))
        self.assertEqual(scoring.TRUE_SEMI_CAP, float(sectors.SECTOR_CAPS["Semi"]["cap"]))
        self.assertEqual(scan_stocks.SEMI_TICKERS, scoring.SEMI_TICKERS)
        self.assertEqual(scan_stocks.TRUE_SEMI_CAP, scoring.TRUE_SEMI_CAP)

    def test_semi_and_tech_semi_cap_overrides_and_extensibility(self):
        tech = _clean_tech()
        macro = _bull_macro()

        # Semi cap via legacy semi_exposure kwarg
        _, raw_a, final_a, ov, reason = scoring.decide_action(
            "NVDA", 90, tech, _clean_fv("Technology"), macro, is_etf=False, semi_exposure=0.45
        )
        self.assertEqual((raw_a, final_a, ov), ("BUY", "HOLD", True))
        self.assertIn("45%", reason)

        # Semi cap via sector_exposures dict
        _, raw_b, final_b, ov_b, reason_b = scoring.decide_action(
            "TSM", 90, tech, _clean_fv("Technology"), macro, is_etf=False, sector_exposures={"Semi": 0.46}
        )
        self.assertEqual((raw_b, final_b, ov_b), ("BUY", "HOLD", True))
        self.assertIn("45%", reason_b)

        # Tech+Semi cap for AAPL
        _, raw_c, final_c, ov_c, reason_c = scoring.decide_action(
            "AAPL", 90, tech, _clean_fv("Technology"), macro, is_etf=False, sector_exposures={"Tech+Semi": 0.65}
        )
        self.assertEqual((raw_c, final_c, ov_c), ("BUY", "HOLD", True))
        self.assertIn("60%", reason_c)

        # ETF should NOT be blocked by sector cap based on sector_raw
        _, raw_e, final_e, ov_e, _ = scoring.decide_action(
            "QQQM", 90, tech, _clean_fv("ETF"), macro, is_etf=True, sector_exposures={"Tech+Semi": 0.70}
        )
        self.assertEqual((raw_e, final_e, ov_e), ("BUY", "BUY", False))

        # Extensible SECTOR_CAPS entry works without modifying decide_action
        with patch.dict(
            sectors.SECTOR_CAPS,
            {"Financials": {"cap": 0.30, "sectors": {"Financial Services"}, "label": "กลุ่มการเงิน"}},
        ):
            _, raw_f, final_f, ov_f, reason_f = scoring.decide_action(
                "JPM", 90, tech, _clean_fv("Financial Services"), macro, is_etf=False, sector_exposures={"Financials": 0.31}
            )
            self.assertEqual((raw_f, final_f, ov_f), ("BUY", "HOLD", True))
            self.assertIn("30%", reason_f)


if __name__ == "__main__":
    unittest.main()
