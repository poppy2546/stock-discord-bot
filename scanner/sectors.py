"""Sector-adaptive fundamental, valuation, balance-sheet risk, ETF tier, and cap profiles."""

import math
import numbers


def _p(rev, earn, pm, roe, pe_bench, pb_bench=None, div_yield_bonus=None, risk_mode="fcf_debt"):
    return {
        "rev_bars": rev, "earn_bars": earn, "pm_bar": pm, "roe_bar": roe,
        "pe_bench": pe_bench, "pb_bench": pb_bench,
        "div_yield_bonus": div_yield_bonus, "risk_mode": risk_mode,
    }


_TECH = _p((((0.20, 7), (0.10, 4), (0.0, 2)), ((-0.05, -4), (0.0, -2))),
           (((0.20, 7), (0.10, 4), (0.0, 1)), ((-0.10, -4), (0.0, -2))),
           (((0.20, 4), (0.10, 2)), ((0.0, -4),)), (((0.20, 2),), ()), 35)
_CYC = _p((((0.15, 7), (0.08, 4), (0.0, 2)), ((-0.05, -4), (0.0, -2))),
          (((0.15, 7), (0.08, 4), (0.0, 1)), ((-0.10, -4), (0.0, -2))),
          (((0.15, 4), (0.08, 2)), ((0.0, -4),)), (((0.15, 2),), ()), 30)
_DEF = _p((((0.08, 6), (0.03, 4)), ((-0.03, -3),)),
          (((0.08, 6), (0.04, 3)), ((-0.05, -3),)),
          (((0.12, 3), (0.06, 1)), ((0.0, -4),)), (((0.15, 3),), ()), 28)
_INFRA = _p((((0.04, 5), (0.0, 2)), ((-0.05, -3),)),
            (((0.05, 5), (0.0, 2)), ((-0.05, -3),)),
            (((0.12, 3), (0.06, 1)), ((0.0, -4),)), (((0.10, 2),), ()),
            20, div_yield_bonus=(0.03, 3), risk_mode="infra_debt")

SECTOR_PROFILES = {
    "Technology": dict(_TECH),
    "Semiconductors": dict(_TECH),
    "Communication Services": dict(_CYC),
    "Consumer Cyclical": dict(_CYC),
    "Healthcare": dict(_DEF),
    "Consumer Defensive": dict(_DEF),
    "Financial Services": _p(
        (((0.05, 3),), ((-0.05, -2),)), (((0.05, 2),), ((-0.05, -2),)),
        (((0.20, 7), (0.10, 4)), ((0.0, -4),)), (((0.15, 8), (0.10, 4)), ((0.05, -3),)),
        18, pb_bench=2.0, risk_mode="roe_bank",
    ),
    "Utilities": dict(_INFRA, pe_bench=20),
    "Energy": dict(_INFRA, pe_bench=18),
    "Real Estate": dict(_INFRA, pe_bench=22),
    "Industrials": _p(
        (((0.10, 6), (0.04, 3)), ((-0.05, -3),)), (((0.12, 6), (0.05, 3)), ((-0.08, -3),)),
        (((0.12, 4), (0.06, 2)), ((0.0, -4),)), (((0.15, 2),), ()), 24,
    ),
    "Basic Materials": _p(
        (((0.08, 6), (0.02, 3)), ((-0.05, -3),)), (((0.10, 6), (0.03, 3)), ((-0.08, -3),)),
        (((0.12, 4), (0.06, 2)), ((0.0, -4),)), (((0.12, 2),), ()), 20, risk_mode="infra_debt",
    ),
    "DEFAULT": _p(
        (((0.15, 7), (0.06, 4), (0.0, 2)), ((-0.05, -4), (0.0, -2))),
        (((0.15, 7), (0.06, 4), (0.0, 1)), ((-0.10, -4), (0.0, -2))),
        (((0.15, 4), (0.08, 2)), ((0.0, -4),)), (((0.15, 2),), ()), 28,
    ),
}

ETF_TIERS = {
    "VOO": "CORE", "VTI": "CORE", "SPY": "CORE", "IVV": "CORE",
    "QQQM": "GROWTH", "QQQ": "GROWTH", "SMH": "GROWTH", "XLK": "GROWTH",
    "SCHD": "DEFENSIVE", "XLV": "DEFENSIVE", "XLU": "DEFENSIVE", "XLP": "DEFENSIVE",
    "GLD": "COMMODITY", "SLV": "COMMODITY", "USO": "COMMODITY",
}

SECTOR_CAPS = {
    "Semi": {"cap": 0.45, "tickers": {"NVDA", "TSM", "AVGO"}, "label": "กลุ่มชิป"},
    "Tech+Semi": {
        "cap": 0.60,
        "sectors": {"Technology", "Semiconductors"},
        "tickers": {"NVDA", "TSM", "AVGO", "AAPL", "MSFT", "GOOGL", "META", "AMZN", "AMD", "PLTR"},
        "label": "กลุ่ม Tech+Semi",
    },
}

_RISK_PARAMS = {
    "fcf_debt": (2.0, 3.5, 4.5, 6.0, 2, 3),
    "infra_debt": (3.5, 6.0, 8.0, 10.0, 3, 4),
}


def _to_finite(val):
    if val is None or isinstance(val, bool) or not isinstance(val, (numbers.Real, str)):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _score_tiers(val, tiers):
    v = _to_finite(val)
    if v is None:
        return 0
    pos_tiers, neg_tiers = tiers
    for thresh, pts in pos_tiers:
        if v > thresh:
            return pts
    for thresh, pen in neg_tiers:
        if v < thresh:
            return pen
    return 0


def get_sector_profile(sector_raw, industry=None):
    if isinstance(industry, str):
        ind = industry.strip()
        if ind in SECTOR_PROFILES:
            return SECTOR_PROFILES[ind]
        if ind and "semiconductor" in ind.lower() and "Semiconductors" in SECTOR_PROFILES:
            return SECTOR_PROFILES["Semiconductors"]
    sec = sector_raw.strip() if isinstance(sector_raw, str) else ""
    return SECTOR_PROFILES.get(sec, SECTOR_PROFILES["DEFAULT"])


def score_etf_profile(ticker, info=None, macro=None):
    sym = ticker.strip().upper() if isinstance(ticker, str) else ""
    tier = ETF_TIERS.get(sym, "CORE")
    m = macro if isinstance(macro, dict) else {}
    regime = str(m.get("regime", "")).lower()
    y10 = _to_finite(m.get("10y_yield")) or 0.0
    is_risk_on, is_risk_off, high_yield = "risk-on" in regime, "risk-off" in regime, y10 >= 4.5

    if tier == "GROWTH":
        return (26, 16, 9, 5) if is_risk_on else ((24, 15, 8, 5) if is_risk_off else (25, 16, 9, 5))
    if tier == "DEFENSIVE":
        return (24, 16, 8, 5) if is_risk_on else ((25, 17, 10, 5) if is_risk_off else (25, 16, 9, 5))
    if tier == "COMMODITY":
        return (24, 16, 10, 5) if (is_risk_off or high_yield) else (24, 16, 8, 5)
    return (25, 16, 9, 5)


def score_fundamentals(metrics, profile):
    m = metrics if isinstance(metrics, dict) else {}
    dflt = SECTOR_PROFILES["DEFAULT"]
    p = profile if isinstance(profile, dict) else dflt
    pm = _to_finite(m.get("profit_margins"))
    roe_tiers = p.get("roe_bar", dflt["roe_bar"])
    if pm is not None and pm < 0:
        roe_tiers = ((), roe_tiers[1] if len(roe_tiers) > 1 else ())

    score = (
        12
        + _score_tiers(m.get("rev_growth"), p.get("rev_bars", dflt["rev_bars"]))
        + _score_tiers(m.get("earnings_growth"), p.get("earn_bars", dflt["earn_bars"]))
        + _score_tiers(pm, p.get("pm_bar", dflt["pm_bar"]))
        + _score_tiers(m.get("roe"), roe_tiers)
    )
    div_bonus = p.get("div_yield_bonus")
    div_y = _to_finite(m.get("div_yield"))
    if div_bonus and div_y is not None and div_y >= div_bonus[0]:
        score += div_bonus[1]
    if m.get("missing_all_fund"):
        score = min(score, 12)
    return max(0, min(30, int(score)))


def score_valuation(metrics, profile):
    m = metrics if isinstance(metrics, dict) else {}
    dflt = SECTOR_PROFILES["DEFAULT"]
    p = profile if isinstance(profile, dict) else dflt
    pe_bench = _to_finite(p.get("pe_bench"))
    if pe_bench is None or pe_bench <= 0:
        pe_bench = dflt["pe_bench"]

    val_score = 9
    peg, fwd_pe, pb = _to_finite(m.get("peg")), _to_finite(m.get("fwd_pe")), _to_finite(m.get("pb"))
    if peg is not None and 0 < peg < 100:
        val_score += 9 if peg < 1.2 else 7 if peg < 1.6 else 4 if peg <= 2.2 else -4 if peg > 3.5 else -2 if peg > 2.8 else 0
        if fwd_pe is not None and fwd_pe > pe_bench * 1.8:
            val_score -= 2
    elif fwd_pe is not None and fwd_pe > 0:
        val_score += (
            8 if fwd_pe < pe_bench * 0.75 else 5 if fwd_pe < pe_bench * 0.95 else
            2 if fwd_pe <= pe_bench * 1.15 else -4 if fwd_pe > pe_bench * 1.6 else
            -2 if fwd_pe > pe_bench * 1.35 else 0
        )
    elif fwd_pe is not None and fwd_pe < 0:
        val_score -= 4

    pb_bench = _to_finite(p.get("pb_bench"))
    if pb_bench is not None and pb_bench > 0 and pb is not None and pb > 0:
        val_score += 2 if pb < pb_bench * 0.75 else (-2 if pb > pb_bench * 1.5 else 0)
    return max(0, min(20, int(val_score)))


def score_balance_risk(metrics, profile):
    m = metrics if isinstance(metrics, dict) else {}
    dflt = SECTOR_PROFILES["DEFAULT"]
    p = profile if isinstance(profile, dict) else dflt
    mode = p.get("risk_mode") or dflt["risk_mode"]
    fcf, debt, roe = _to_finite(m.get("fcf")), max(0.0, _to_finite(m.get("total_debt")) or 0.0), _to_finite(m.get("roe"))

    risk_score = 6
    if mode == "roe_bank":
        if roe is not None:
            risk_score = 9 if roe > 0.12 else 7 if roe > 0.06 else 3 if roe <= 0 else 6
    elif fcf is not None:
        t_best, t_good, t_warn, t_bad, burn_debt, burn_nodebt = _RISK_PARAMS.get(mode, _RISK_PARAMS["fcf_debt"])
        if fcf > 0:
            debt_fcf = debt / (fcf + 1e-9)
            risk_score += (
                4 if debt_fcf < t_best else 2 if debt_fcf < t_good else
                -3 if debt_fcf > t_bad else -1 if debt_fcf > t_warn else 0
            )
        elif fcf < 0:
            risk_score = burn_debt if debt > 0 else burn_nodebt
    return max(0, min(10, int(risk_score)))
