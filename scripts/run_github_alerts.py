"""GitHub Actions price alert & emergency move notifier.

Checks active user price alerts and portfolio emergency moves against live
Yahoo Finance quotes, sends private Discord DM embeds via Bot REST API, and
persists triggered / emergency dedup state back to Supabase so local bot and
Actions stay in sync.
"""
import argparse
import json
import os
import sys

ROOT_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

# bot.config validates DISCORD_BOT_TOKEN at import time; allow --dry-run without token.
_PLACEHOLDER_TOKEN = "dry-run-placeholder"
os.environ.setdefault("DISCORD_BOT_TOKEN", _PLACEHOLDER_TOKEN)

import bot.config as config  # noqa: E402, F401 - initializes .env & certifi SSL
import yfinance as yf  # noqa: E402
import bot.alerts as alerts  # noqa: E402
import bot.portfolio as portfolio  # noqa: E402
import bot.storage_supabase as storage  # noqa: E402
import discord_notifier  # noqa: E402


def _extract_quote_from_df(df) -> dict | None:
    if df is None or df.empty or "Close" not in df:
        return None
    closes = df["Close"].dropna()
    if len(closes) < 1:
        return None
    curr = float(closes.iloc[-1])
    prev = float(closes.iloc[-2]) if len(closes) >= 2 else curr
    if curr <= 0:
        return None
    chg = ((curr - prev) / prev) * 100.0 if prev > 0 else 0.0
    bar_date = None
    try:
        idx_last = closes.index[-1]
        bar_date = idx_last.strftime("%Y-%m-%d") if hasattr(idx_last, "strftime") else str(idx_last)[:10]
    except Exception:
        bar_date = None
    return {"price": round(curr, 2), "change_pct": round(chg, 2), "bar_date": bar_date}


def _fetch_latest_quotes(symbols: list[str]) -> dict[str, dict]:
    unique_syms = sorted(set(symbols))
    if not unique_syms:
        return {}
    quotes: dict[str, dict] = {}
    try:
        data = yf.download(
            unique_syms,
            period="5d",
            interval="1d",
            group_by="ticker",
            progress=False,
            threads=True,
        )
        if data is not None and not data.empty:
            if len(unique_syms) == 1:
                q = _extract_quote_from_df(data)
                if q:
                    quotes[unique_syms[0]] = q
            else:
                top_cols = set(data.columns.get_level_values(0))
                for sym in unique_syms:
                    if sym in top_cols:
                        q = _extract_quote_from_df(data[sym])
                        if q:
                            quotes[sym] = q
    except Exception:
        pass

    for sym in unique_syms:
        if sym in quotes:
            continue
        try:
            hist = yf.Ticker(sym).history(period="5d", interval="1d")
            q = _extract_quote_from_df(hist)
            if q:
                quotes[sym] = q
        except Exception:
            continue
    return quotes


def _send_dm_embed(recipient_id: str, content: str, embed: dict, bot_token: str) -> bool:
    if not bot_token or bot_token == _PLACEHOLDER_TOKEN:
        print("⚠️ Missing DISCORD_BOT_TOKEN; skipping DM send.", flush=True)
        return False
    target_id = str(recipient_id or "").strip()
    if not target_id.isdigit():
        target_id = (os.getenv("DISCORD_OWNER_ID") or "").strip()
    if not target_id.isdigit():
        print(f"⚠️ Invalid Discord recipient_id ({recipient_id}); skipping DM send.", flush=True)
        return False

    headers = {
        "Authorization": f"Bot {bot_token}",
        "Content-Type": "application/json",
        "User-Agent": "StockAdvisorBot-Actions/1.0",
    }
    try:
        ch = discord_notifier._post_discord_json(
            "https://discord.com/api/v10/users/@me/channels",
            {"recipient_id": target_id},
            headers,
        )
        channel_id = (ch or {}).get("id")
        if not channel_id:
            print(f"❌ Failed to open DM channel for {target_id}", flush=True)
            return False
        res = discord_notifier._post_discord_json(
            f"https://discord.com/api/v10/channels/{channel_id}/messages",
            {"content": content, "embeds": [embed]},
            headers,
        )
        return res is not None
    except Exception as e:
        print(f"❌ Failed to send Discord DM to {target_id}: {e}", flush=True)
        return False


def main() -> int:
    parser = argparse.ArgumentParser(description="Run US stock alerts via GitHub Actions.")
    parser.add_argument("--dry-run", action="store_true", help="Do not send DMs or write state.")
    parser.add_argument("--force", action="store_true", help="Run even when US market is closed.")
    parser.add_argument("--test-dm", action="store_true", help="Send a test DM to DISCORD_OWNER_ID.")
    args = parser.parse_args()

    bot_token = (os.getenv("DISCORD_BOT_TOKEN") or "").strip()
    owner_id = (os.getenv("DISCORD_OWNER_ID") or "").strip()

    if args.test_dm:
        embed = {
            "title": "✅ ทดสอบแจ้งเตือนแชทส่วนตัว (GitHub Actions)",
            "description": "ระบบแจ้งเตือนราคาหุ้นเปลี่ยนมาส่งเข้า **DM ส่วนตัว** เรียบร้อยแล้ว จะไม่ส่งเข้าห้องสาธารณะ",
            "color": 0x3498DB,
            "footer": {"text": "Stock Advisor • GitHub Actions DM Test"},
        }
        ok = True if args.dry_run else _send_dm_embed(owner_id, "🔔 **ทดสอบการส่งแจ้งเตือนเข้าแชทส่วนตัว**", embed, bot_token)
        print(json.dumps({"test_dm": True, "dry_run": args.dry_run, "sent": ok}, ensure_ascii=False))
        return 0 if ok else 1

    market_open, ny_date = alerts.get_us_market_state()
    if not market_open and not args.force:
        print(json.dumps({"skipped": True, "reason": "us_market_closed", "ny_date": ny_date}, ensure_ascii=False))
        return 0

    if getattr(storage, "_SUPABASE_ENABLED", False):
        restored = storage.restore_user_data_from_supabase()
        if not restored:
            print("⚠️ Supabase restore returned False; using local files if any.", flush=True)
    else:
        print("⚠️ SUPABASE_URL / SUPABASE_KEY not configured; using local JSON only.", flush=True)

    ignored_uids = getattr(storage, "_SUPABASE_IGNORED_UIDS", set())
    all_alerts = alerts.load_user_alerts() or {}
    user_portfolios = portfolio.load_user_portfolios() or {}

    active_syms: set[str] = set()
    for uid, items in all_alerts.items():
        if uid in ignored_uids:
            continue
        for item in items or []:
            if not item.get("triggered", False) and item.get("symbol"):
                active_syms.add(item["symbol"])

    port_syms: set[str] = set()
    for uid, pdata in user_portfolios.items():
        if uid in ignored_uids or not isinstance(pdata, dict):
            continue
        for sym in (pdata.get("holdings") or {}).keys():
            if sym:
                port_syms.add(sym)

    quotes = _fetch_latest_quotes(list(active_syms | port_syms | {"^VIX"}))

    # 1. Check price target alerts
    triggered_by_user: dict[str, list[dict]] = {}
    alerts_modified = False
    for uid, items in all_alerts.items():
        if uid in ignored_uids:
            continue
        for item in items or []:
            if item.get("triggered", False):
                continue
            sym = item.get("symbol")
            if not sym or sym not in quotes:
                continue
            price = quotes[sym]["price"]
            target = float(item.get("target_price") or 0)
            cond = item.get("condition", "lte")
            if target <= 0:
                continue
            hit = (price <= target) if cond == "lte" else (price >= target)
            if hit:
                triggered_by_user.setdefault(str(uid), []).append({
                    "symbol": sym,
                    "target": target,
                    "condition": cond,
                    "price": price,
                    "change_pct": quotes[sym]["change_pct"],
                    "item_ref": item,
                })

    sent_alert_count = 0
    for uid_str, hits in triggered_by_user.items():
        lines = []
        for h in hits:
            arrow = "📉 ย่อลงแตะ ≤" if h["condition"] == "lte" else "📈 ขึ้นแตะ ≥"
            lines.append(
                f"• **`{h['symbol']}`** ล่าสุด **`${h['price']:.2f}`** (`{h['change_pct']:+.2f}%`) — {arrow} `${h['target']:.2f}`"
            )
        embed = {
            "title": "🔔 แจ้งเตือนราคาหุ้นถึงเป้าหมาย!",
            "description": "\n".join(lines),
            "color": 0x2ECC71,
            "footer": {"text": f"Stock Advisor • GitHub Actions ({ny_date})"},
        }
        content = f"🔔 **หุ้นแตะราคาเป้าหมาย {len(hits)} รายการ!**"
        if args.dry_run:
            sent_alert_count += len(hits)
        else:
            if _send_dm_embed(uid_str, content, embed, bot_token):
                for h in hits:
                    h["item_ref"]["triggered"] = True
                alerts_modified = True
                sent_alert_count += len(hits)

    if alerts_modified and not args.dry_run:
        alerts.save_user_alerts(all_alerts)

    # 2. Check emergency signals (only during market open, or --force)
    vix_info = quotes.get("^VIX")
    persisted_updates: dict[str, list[str]] = {}
    sent_emergency_count = 0

    for uid_str, pdata in user_portfolios.items():
        if uid_str in ignored_uids or not isinstance(pdata, dict):
            continue
        holdings = pdata.get("holdings") or {}
        if not holdings:
            continue
        user_changes = {sym: quotes[sym] for sym in holdings.keys() if sym in quotes}
        emergencies = alerts.detect_emergency_signals(
            user_changes,
            vix_info=vix_info,
            expected_bar_date=ny_date if market_open else None,
        )
        persisted_set = set((pdata.get("emergency_sent") or {}).get(ny_date, []))
        fresh = []
        for sig in emergencies:
            sig_tag = f"{sig['kind']}:{sig['symbol']}"
            if sig_tag not in persisted_set:
                persisted_set.add(sig_tag)
                fresh.append(sig)
        if not fresh:
            continue

        lines = []
        for sig in fresh:
            if sig["kind"] == "VIX_PANIC":
                lines.append(f"• **^VIX** พุ่งแตะ **{sig['price']:.2f}** (`{sig['change_pct']:+.2f}%`) — ตลาดผันผวนสูง")
            elif sig["kind"] == "FLASH_DROP":
                lines.append(f"• **{sig['symbol']}** ร่วงแรง **{sig['change_pct']:+.2f}%** (ล่าสุด `${sig['price']:.2f}`)")
            else:
                lines.append(f"• **{sig['symbol']}** พุ่งแรง **{sig['change_pct']:+.2f}%** (ล่าสุด `${sig['price']:.2f}`)")
        embed = {
            "title": "🚨 แจ้งเตือนฉุกเฉิน (Emergency Market Move)",
            "description": "\n".join(lines),
            "color": 0xE74C3C,
            "footer": {"text": f"ตรวจจับช่วงตลาดสหรัฐฯ เปิด ({ny_date}) • แจ้งสูงสุด 1 ครั้ง/วัน/เหตุการณ์"},
        }
        content = "🚨 **ตรวจพบความเคลื่อนไหวฉุกเฉินในพอร์ต!**"
        if args.dry_run:
            sent_emergency_count += len(fresh)
        else:
            if _send_dm_embed(uid_str, content, embed, bot_token):
                persisted_updates[str(uid_str)] = sorted(persisted_set)
                sent_emergency_count += len(fresh)

    if persisted_updates and not args.dry_run:
        latest_ports = portfolio.load_user_portfolios() or {}
        for uid_str, tags in persisted_updates.items():
            entry = latest_ports.get(uid_str) or user_portfolios.get(uid_str) or {}
            em_map = dict(entry.get("emergency_sent") or {})
            em_map[ny_date] = sorted(set(em_map.get(ny_date, [])) | set(tags))
            for old_day in sorted(em_map.keys())[:-3]:
                em_map.pop(old_day, None)
            entry["emergency_sent"] = em_map
            latest_ports[uid_str] = entry
        portfolio.save_user_portfolios(latest_ports)

    flushed = True
    if not args.dry_run and (alerts_modified or persisted_updates):
        flushed = storage._flush_supabase_sync()

    summary = {
        "dry_run": args.dry_run,
        "market_open": market_open,
        "ny_date": ny_date,
        "checked_symbols": len(quotes),
        "triggered_alerts": sent_alert_count,
        "emergency_signals": sent_emergency_count,
        "supabase_flushed": flushed,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return 0 if flushed else 1


if __name__ == "__main__":
    raise SystemExit(main())
