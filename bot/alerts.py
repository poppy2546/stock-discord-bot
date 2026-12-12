import datetime
import re

import discord

import bot.config as config
import bot.market_data as market_data
import bot.storage_supabase as storage

_RE_THOUSAND_COMMA = re.compile(r"(?<=\d),(?=\d{3}\b)")
_RE_ALERT_LEAD = re.compile(
    r"^\s*(?:[-*•]\s*)?(?:[/!]?(?:alert_set|alerts?|set|add)\b\s*)+",
    re.IGNORECASE,
)
_RE_ALERT_PAIR = re.compile(
    r"([A-Za-z$][A-Za-z0-9._-]{0,14})\s*(?:<=|>=|<|>|=|:|\s)+\$?\s*([0-9]+(?:\.[0-9]+)?)"
)

EMERGENCY_STOCK_PCT = 5.0
EMERGENCY_ETF_PCT = 2.5
EMERGENCY_VIX_LEVEL = 28.0
EMERGENCY_VIX_SPIKE_PCT = 15.0


def get_us_market_state(now_utc: datetime.datetime | None = None) -> tuple[bool, str]:
    """Return (is_open, ny_date_str) for US regular trading hours (Mon-Fri 09:30-16:15 ET)."""
    now = now_utc or datetime.datetime.now(datetime.timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=datetime.timezone.utc)
    ny_now = None
    try:
        from zoneinfo import ZoneInfo
        ny_now = now.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        try:
            import pytz
            ny_now = now.astimezone(pytz.timezone("America/New_York"))
        except Exception:
            # Fallback EST (UTC-5) if tzdata/pytz unavailable
            ny_now = now.astimezone(datetime.timezone(datetime.timedelta(hours=-5)))
    ny_date = ny_now.strftime("%Y-%m-%d")
    minutes = ny_now.hour * 60 + ny_now.minute
    is_open = (0 <= ny_now.weekday() <= 4) and (9 * 60 + 30 <= minutes <= 16 * 60 + 15)
    return is_open, ny_date


def detect_emergency_signals(
    price_changes: dict[str, dict],
    vix_info: dict | None = None,
    expected_bar_date: str | None = None,
) -> list[dict]:
    """Detect sudden emergency moves: stock ±5%, ETF ±2.5%, or VIX panic (>=28 or +15%).
    When expected_bar_date is provided, skips any quote whose bar_date does not match (prevents stale-bar false alarms).
    """
    signals: list[dict] = []
    if vix_info:
        vix_bar = vix_info.get("bar_date")
        if not expected_bar_date or not vix_bar or vix_bar == expected_bar_date:
            vix_p = float(vix_info.get("price") or 0)
            vix_chg = float(vix_info.get("change_pct") or 0)
            if vix_p >= EMERGENCY_VIX_LEVEL or vix_chg >= EMERGENCY_VIX_SPIKE_PCT:
                signals.append({
                    "kind": "VIX_PANIC",
                    "symbol": "^VIX",
                    "price": round(vix_p, 2),
                    "change_pct": round(vix_chg, 2),
                    "threshold_pct": EMERGENCY_VIX_SPIKE_PCT,
                    "bar_date": vix_bar or expected_bar_date,
                })

    move_signals: list[dict] = []
    for sym, info in (price_changes or {}).items():
        if not info:
            continue
        bar_date = info.get("bar_date")
        if expected_bar_date and bar_date and bar_date != expected_bar_date:
            continue
        price = float(info.get("price") or 0)
        chg = float(info.get("change_pct") or 0)
        if price <= 0:
            continue
        threshold = EMERGENCY_ETF_PCT if sym in config.ETF_SYMBOLS else EMERGENCY_STOCK_PCT
        if abs(chg) >= threshold:
            move_signals.append({
                "kind": "FLASH_DROP" if chg < 0 else "FLASH_SPIKE",
                "symbol": sym,
                "price": round(price, 2),
                "change_pct": round(chg, 2),
                "threshold_pct": threshold,
                "bar_date": bar_date or expected_bar_date,
            })

    move_signals.sort(key=lambda s: abs(s["change_pct"]), reverse=True)
    signals.extend(move_signals)
    return signals


def parse_alert_pairs(raw_text: str) -> list[tuple[str, float]]:
    """Parse one or more (ticker, price) pairs from free-form / copy-pasted text."""
    if not raw_text:
        return []
    normalized = _RE_THOUSAND_COMMA.sub("", str(raw_text))
    pairs: list[tuple[str, float]] = []
    seen: set[tuple[str, float]] = set()
    for segment in re.split(r"[\r\n,;]+", normalized):
        cleaned = _RE_ALERT_LEAD.sub("", segment).strip()
        if not cleaned:
            continue
        for match in _RE_ALERT_PAIR.finditer(cleaned):
            sym = config.clean_ticker(match.group(1))
            if not sym:
                continue
            try:
                price = round(float(match.group(2)), 2)
            except ValueError:
                continue
            if not config._is_valid_number(price):
                continue
            key = (sym, price)
            if key not in seen:
                seen.add(key)
                pairs.append(key)
    return pairs


def add_user_alerts_batch(user_id_str, channel_id, raw_text: str, current_price=None) -> tuple[int, str]:
    pairs = parse_alert_pairs(raw_text)
    if not pairs:
        return (
            0,
            "⚠️ ไม่พบคู่หุ้นและราคาที่ถูกต้อง — ตัวอย่างการวาง:\n"
            "`!alert set MSFT 435, TSM 315, GOOGL 260`\n"
            "หรือวางหลายบรรทัด เช่น `/alert_set MSFT 435` แล้วขึ้นบรรทัดใหม่",
        )
    if len(pairs) > 20:
        return 0, "⚠️ ตั้งแจ้งเตือนได้ไม่เกินครั้งละ 20 รายการครับ"
    if len(pairs) == 1:
        sym, price = pairs[0]
        ok, msg = add_user_alert(user_id_str, channel_id, sym, price, current_price=current_price)
        return (1 if ok else 0), msg

    success_cnt = 0
    lines = []
    for sym, price in pairs:
        ok, msg = add_user_alert(user_id_str, channel_id, sym, price, current_price=current_price)
        if ok:
            success_cnt += 1
        lines.append(msg)
    header = f"🔔 ตั้งแจ้งเตือนแบบกลุ่มเสร็จสิ้น (**{success_cnt}/{len(pairs)}** รายการ):"
    return success_cnt, header + "\n" + "\n".join(lines)


# ==================== PRICE ALERT STORAGE & HELPERS ====================

def load_user_alerts():
    return storage._read_json_cached(config.USER_ALERT_FILE, dict)


def save_user_alerts(data):
    storage._write_json_cached(config.USER_ALERT_FILE, data)


def add_user_alert(user_id_str, channel_id, ticker, target_price, current_price=None):
    ticker = config.clean_ticker(ticker)
    if not ticker or not config._is_valid_number(target_price):
        return False, "⚠️ ชื่อหุ้นหรือราคาเป้าหมายไม่ถูกต้อง"
    target_price = float(target_price)

    if current_price is None:
        cached_p = market_data.get_cached_price(ticker)
        if cached_p > 0:
            current_price = cached_p
        else:
            data = market_data.fetch_ticker_data(ticker)
            if data and data.get('tech'):
                current_price = data['tech'].get('price', target_price)
            else:
                current_price = target_price
    if not config._is_valid_number(current_price):
        current_price = target_price

    condition = "gte" if target_price >= current_price else "lte"
    cond_desc = f"ขึ้นแตะหรือทะลุ ${target_price:.2f}" if condition == "gte" else f"ย่อลงแตะหรือต่ำกว่า ${target_price:.2f}"

    with config._file_lock:
        alerts = load_user_alerts()
        user_list = alerts.get(str(user_id_str), [])

        if len(user_list) >= 20:
            return False, "⚠️ คุณมีรายการแจ้งเตือนครบโควตา 20 รายการแล้ว กรุณาลบรายการเก่าออกก่อน"

        alert_id = f"{ticker}_{target_price:.2f}_{condition}"
        for a in user_list:
            if a.get('symbol') == ticker and abs(a.get('target_price', 0) - target_price) < 0.001 and not a.get('triggered', False):
                return False, f"ℹ️ มีรายการแจ้งเตือน `{ticker}` ที่ราคา `${target_price:.2f}` อยู่แล้ว"

        new_alert = {
            "id": alert_id,
            "symbol": ticker,
            "target_price": round(float(target_price), 2),
            "condition": condition,
            "channel_id": int(channel_id) if channel_id else None,
            "created_at": datetime.datetime.now().isoformat(),
            "initial_price": round(float(current_price), 2),
            "triggered": False
        }
        user_list.append(new_alert)
        alerts[str(user_id_str)] = user_list
        save_user_alerts(alerts)
    return True, f"✅ ตั้งแจ้งเตือน `{ticker}` เมื่อราคา{cond_desc} สำเร็จ! (ราคาปัจจุบัน: `${current_price:.2f}`)"


def remove_user_alert(user_id_str, ticker_or_id):
    ticker_or_id = str(ticker_or_id or "").strip()
    if not ticker_or_id:
        return 0
    with config._file_lock:
        alerts = load_user_alerts()
        user_list = alerts.get(str(user_id_str), [])
        if not user_list:
            return 0
        clean_sym = config.clean_ticker(ticker_or_id)
        rem = [a for a in user_list if a.get('id') == ticker_or_id or (clean_sym and a.get('symbol') == clean_sym)]
        if not rem:
            return 0
        new_list = [a for a in user_list if a not in rem]
        alerts[str(user_id_str)] = new_list
        save_user_alerts(alerts)
        return len(rem)


def build_alerts_embed(user_name, user_id_str):
    alerts = load_user_alerts()
    user_list = [a for a in alerts.get(str(user_id_str), []) if not a.get('triggered', False)]

    embed = discord.Embed(
        title=f"🔔 รายการแจ้งเตือนราคาของคุณ ({user_name})",
        color=0x3498DB
    )
    if not user_list:
        embed.description = (
            "ขณะนี้คุณยังไม่มีการตั้งเตือนราคาหุ้นครับ\n\n"
            "💡 **วิธีตั้งเตือนราคา:**\n"
            "• `/alert_set <ticker> <target_price>` เช่น `/alert_set NVDA 250`\n"
            "• หรือกดปุ่ม `[🔔 ตั้งเตือนราคา]` ในหน้า `/price` ได้ทันที"
        )
        return embed

    lines = []
    for a in user_list:
        sym = a.get('symbol')
        target = a.get('target_price')
        init_p = a.get('initial_price', target)
        cond = "📈 ขึ้นแตะ ≥" if a.get('condition') == "gte" else "📉 ย่อลงแตะ ≤"
        lines.append(f"• **`{sym}`**: {cond} **${target:.2f}** (ตั้งไว้ตอน `${init_p:.2f}`)")

    embed.description = f"รายการแจ้งเตือนที่กำลังเปิดใช้งาน ({len(user_list)} รายการ):\n\n" + "\n".join(lines)
    embed.set_footer(text="ระบบจะตรวจสอบราคาอัตโนมัติและส่งข้อความเตือนเมื่อราคาแตะเป้า")
    return embed
