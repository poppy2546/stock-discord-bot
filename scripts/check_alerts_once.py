"""Read-only price alert & emergency move checker for Antigravity Scheduled Automation.

Uses bot.config (for certifi SSL + env loading) and bot.storage_supabase
to inspect active alerts and portfolio emergency moves against live Yahoo Finance
prices without mutating stored alert state.
"""
import json
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import bot.config as config  # noqa: E402, F401 - initializes .env & certifi SSL
import yfinance as yf  # noqa: E402
import bot.alerts as alerts  # noqa: E402
import bot.portfolio as portfolio  # noqa: E402
import bot.storage_supabase as storage  # noqa: E402


def _fetch_latest_quotes(symbols: list[str]) -> dict[str, dict]:
    quotes: dict[str, dict] = {}
    for sym in sorted(set(symbols)):
        try:
            ticker = yf.Ticker(sym)
            hist = ticker.history(period="5d", interval="1d")
            if hist is not None and not hist.empty and "Close" in hist:
                closes = hist["Close"].dropna()
                if len(closes) >= 1:
                    curr = float(closes.iloc[-1])
                    prev = float(closes.iloc[-2]) if len(closes) >= 2 else curr
                    if curr > 0:
                        chg = ((curr - prev) / prev) * 100.0 if prev > 0 else 0.0
                        quotes[sym] = {"price": round(curr, 2), "change_pct": round(chg, 2)}
        except Exception:
            continue
    return quotes


def _collect_portfolio_symbols() -> set[str]:
    syms: set[str] = set()
    local_port = portfolio.load_portfolio_data() or {}
    for sym in (local_port.get("holdings") or {}).keys():
        if sym:
            syms.add(sym)
    user_ports = portfolio.load_user_portfolios() or {}
    for uid, pdata in user_ports.items():
        if uid in getattr(storage, "_SUPABASE_IGNORED_UIDS", set()):
            continue
        for sym in (pdata.get("holdings") or {}).keys():
            if sym:
                syms.add(sym)
    return syms


def main() -> int:
    if getattr(storage, "_SUPABASE_ENABLED", False):
        try:
            storage.restore_user_data_from_supabase()
        except Exception:
            pass

    all_alerts = alerts.load_user_alerts() or {}
    active = []
    for uid, items in all_alerts.items():
        if uid in getattr(storage, "_SUPABASE_IGNORED_UIDS", set()):
            continue
        for item in items or []:
            if not item.get("triggered", False) and item.get("symbol"):
                active.append({"user_id": uid, **item})

    port_syms = _collect_portfolio_symbols()
    alert_syms = {a["symbol"] for a in active}
    quotes = _fetch_latest_quotes(list(alert_syms | port_syms | {"^VIX"}))

    triggered = []
    near_target = []
    summary = []

    for item in active:
        sym = item["symbol"]
        target = float(item["target_price"])
        cond = item.get("condition", "lte")
        q = quotes.get(sym)
        if not q:
            summary.append({"symbol": sym, "target": target, "condition": cond, "price": None, "status": "unavailable"})
            continue

        price = q["price"]
        hit = (price <= target) if cond == "lte" else (price >= target)
        dist_pct = round(((price - target) / target) * 100.0, 2) if target else 0.0
        entry = {
            "id": item.get("id"),
            "symbol": sym,
            "condition": cond,
            "target": target,
            "price": price,
            "change_pct": q["change_pct"],
            "dist_pct": dist_pct,
        }
        if hit:
            entry["status"] = "TRIGGERED"
            triggered.append(entry)
        elif abs(dist_pct) <= 1.5:
            entry["status"] = "NEAR"
            near_target.append(entry)
        else:
            entry["status"] = "WATCHING"
        summary.append(entry)

    port_changes = {sym: quotes[sym] for sym in port_syms if sym in quotes}
    vix_info = quotes.get("^VIX")
    emergencies = alerts.detect_emergency_signals(port_changes, vix_info=vix_info)

    out = {
        "active_count": len(active),
        "triggered_count": len(triggered),
        "near_count": len(near_target),
        "emergency_count": len(emergencies),
        "vix": vix_info,
        "emergencies": emergencies,
        "triggered": triggered,
        "near_target": near_target,
        "all": summary,
    }
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
