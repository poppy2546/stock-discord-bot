import datetime

import discord

import bot.config as config
import bot.market_data as market_data
import bot.storage_supabase as storage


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
