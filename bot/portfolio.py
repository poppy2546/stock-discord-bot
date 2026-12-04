import datetime
import json
import math

import discord

from scan_stocks import SEMI_TICKERS, _parse_iso_ts
import bot.config as config
import bot.market_data as market_data
import bot.storage_supabase as storage


# ==================== PORTFOLIO DATA & EMBED ====================

def load_portfolio_data():
    return storage._read_json_cached(config.PORTFOLIO_FILE, lambda: None)


def load_user_portfolios():
    return storage._read_json_cached(config.USER_PORTFOLIO_FILE, dict)


def save_user_portfolios(data):
    storage._write_json_cached(config.USER_PORTFOLIO_FILE, data)
    try:
        p_data = load_portfolio_data() or {}
        owner_uid = str(config.DISCORD_OWNER_ID or p_data.get("owner_id") or "").strip()
        if owner_uid and owner_uid in data and owner_uid not in {"unit_test_user_888", "test_user_999", "friend_123"}:
            owner_doc = dict(data[owner_uid])
            owner_doc.setdefault("owner_id", owner_uid)
            storage._write_json_local_only(config.PORTFOLIO_FILE, owner_doc)
    except Exception:
        pass


def get_user_portfolio_data(user_id_str):
    """ดึงข้อมูลพอร์ตของ User หากไม่มีและเป็นเจ้าของ ให้ fallback ไปที่ portfolio_holdings.json (และใช้ฝั่งที่อัปเดตล่าสุดเสมอ)"""
    user_id_str = str(user_id_str) if user_id_str else ""
    portfolios = load_user_portfolios()
    p_data = load_portfolio_data()
    json_owner = str((p_data or {}).get("owner_id") or (p_data or {}).get("discord_user_id") or "").strip()
    is_owner = not user_id_str or (config.DISCORD_OWNER_ID and user_id_str == str(config.DISCORD_OWNER_ID)) or (json_owner and user_id_str == json_owner)

    if user_id_str and user_id_str in portfolios:
        u_port = portfolios[user_id_str]
        if is_owner and p_data and p_data.get("holdings"):
            if _parse_iso_ts(p_data.get("updated_at")) > _parse_iso_ts(u_port.get("updated_at")):
                return p_data
        return u_port

    if is_owner:
        return p_data

    return None


def add_user_portfolio_holding(user_id_str, ticker, shares, avg_cost, category="General", mode="set", spend_thb=0.0):
    user_id_str = str(user_id_str)
    ticker = config.clean_ticker(ticker)
    if not ticker or not config._is_valid_number(shares) or not config._is_valid_number(avg_cost, allow_zero=True):
        return False
    if not config._is_valid_number(spend_thb, allow_zero=True):
        spend_thb = 0.0
    cat_input = config._clean_category(category)

    with config._file_lock:
        portfolios = load_user_portfolios()
        user_port = portfolios.get(user_id_str)
        if not user_port:
            base = get_user_portfolio_data(user_id_str)
            if base and "holdings" in base:
                user_port = json.loads(json.dumps(base))
            else:
                user_port = {
                    "updated_at": datetime.datetime.now().isoformat(),
                    "source": "Dime! App Portfolio",
                    "holdings": {}
                }

        if "holdings" not in user_port:
            user_port["holdings"] = {}

        if ticker not in user_port["holdings"] and len(user_port["holdings"]) >= config._MAX_PORTFOLIO_HOLDINGS:
            return False

        existing = user_port["holdings"].get(ticker, {})
        add_shares = float(shares)
        buy_price = float(avg_cost)
        cat_val = cat_input if cat_input != "General" else config._clean_category(existing.get("category", "General"))

        if mode == "buy" and existing:
            old_sh = float(existing.get("shares", 0))
            old_avg = float(existing.get("avg_cost_usd", 0))
            old_cost = float(existing.get("total_cost_usd", round(old_sh * old_avg, 2)))
            add_cost = round(add_shares * buy_price, 2)
            new_sh = round(old_sh + add_shares, 7)
            new_cost = round(old_cost + add_cost, 2)
            new_avg = round((old_sh * old_avg + add_shares * buy_price) / new_sh, 4) if new_sh > 0 else buy_price
            user_port["holdings"][ticker] = {
                **existing,
                "shares": new_sh,
                "avg_cost_usd": new_avg,
                "total_cost_usd": new_cost,
                "category": cat_val,
            }
            summary = dict(user_port.get("portfolio_summary") or {})
            fx_r = float(summary.get("fx_rate_thb") or 33.67)
            deduct_thb = float(spend_thb) if spend_thb > 0 else round(add_cost * fx_r, 2)
            if "cash_thb" in summary:
                summary["cash_thb"] = round(max(0.0, float(summary["cash_thb"]) - deduct_thb), 2)
                user_port["portfolio_summary"] = summary
        else:
            user_port["holdings"][ticker] = {
                **existing,
                "shares": round(add_shares, 7),
                "avg_cost_usd": round(buy_price, 4),
                "total_cost_usd": round(add_shares * buy_price, 2),
                "category": cat_val,
            }

        user_port["updated_at"] = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
        portfolios[user_id_str] = user_port
        save_user_portfolios(portfolios)
        return True


def remove_user_portfolio_holding(user_id_str, ticker):
    user_id_str = str(user_id_str)
    ticker = config.clean_ticker(ticker)
    if not ticker:
        return False
    with config._file_lock:
        portfolios = load_user_portfolios()

        user_port = portfolios.get(user_id_str)
        if not user_port:
            base = get_user_portfolio_data(user_id_str)
            if base and "holdings" in base:
                user_port = json.loads(json.dumps(base))
            else:
                return False

        holdings = user_port.get("holdings", {})
        if ticker in holdings:
            del holdings[ticker]
            # คำนวณยอดรวมใหม่จากหุ้นที่เหลือ เพื่อไม่ให้ summary ค้างค่าเดิม
            summary = user_port.get("portfolio_summary")
            if isinstance(summary, dict):
                t_cost = sum(float(h.get("total_cost_usd", float(h.get("shares", 0)) * float(h.get("avg_cost_usd", 0)))) for h in holdings.values())
                t_val = sum(float(h.get("current_value_usd", 0)) for h in holdings.values())
                fx_r = float(summary.get("fx_rate_thb") or 33.67)
                summary.update({
                    "total_assets": len(holdings),
                    "total_cost_usd": round(t_cost, 2),
                    "total_value_usd": round(t_val, 2),
                    "total_value_thb": round(t_val * fx_r, 2),
                    "total_pnl_usd": round(t_val - t_cost, 2),
                    "total_pnl_pct": round((t_val - t_cost) / t_cost * 100, 2) if t_cost > 0 else 0.0,
                })
            user_port["updated_at"] = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
            portfolios[user_id_str] = user_port
            save_user_portfolios(portfolios)
            return True
        return False


def clear_user_portfolio(user_id_str):
    user_id_str = str(user_id_str)
    with config._file_lock:
        portfolios = load_user_portfolios()
        portfolios[user_id_str] = {
            "updated_at": datetime.datetime.now().isoformat(),
            "source": "Dime! App Portfolio",
            "holdings": {}
        }
        save_user_portfolios(portfolios)
        return True


def set_user_portfolio_cash(user_id_str, amount_thb: float, mode: str = "set") -> tuple[bool, float]:
    """อัปเดตยอดเงินสดคงเหลือในพอร์ต (THB): mode='set' ตั้งยอดใหม่, 'add' เติมเงิน, 'sub' ถอน/หักเงิน"""
    user_id_str = str(user_id_str)
    if mode not in ("set", "add", "sub"):
        return False, 0.0
    if not config._is_valid_number(amount_thb, allow_zero=(mode == "set"), max_val=1e9):
        return False, 0.0
    with config._file_lock:
        portfolios = load_user_portfolios()
        user_port = portfolios.get(user_id_str)
        if not user_port:
            user_port = {
                "updated_at": datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds"),
                "source": "Dime! App Portfolio",
                "holdings": {},
                "portfolio_summary": {},
            }
        summary = dict(user_port.get("portfolio_summary") or {})
        curr_cash = float(summary.get("cash_thb") or 0.0)
        if mode == "set":
            new_cash = round(float(amount_thb), 2)
        elif mode == "add":
            new_cash = round(curr_cash + float(amount_thb), 2)
        else:
            new_cash = round(max(0.0, curr_cash - float(amount_thb)), 2)
        if not config._is_valid_number(new_cash, allow_zero=True, max_val=1e9):
            return False, curr_cash
        summary["cash_thb"] = new_cash
        user_port["portfolio_summary"] = summary
        user_port["updated_at"] = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
        portfolios[user_id_str] = user_port
        save_user_portfolios(portfolios)
        return True, new_cash


async def is_portfolio_owner(user) -> bool:
    """ตรวจสอบว่าเป็นเจ้าของพอร์ตหรือไม่"""
    if user is None:
        return False
    # 1. เช็คจาก DISCORD_OWNER_ID ใน .env
    if config.DISCORD_OWNER_ID and user.id == config.DISCORD_OWNER_ID:
        return True

    # 2. เช็คจาก owner_id ในไฟล์ portfolio_holdings.json
    try:
        p_data = load_portfolio_data()
        if p_data:
            json_owner = p_data.get("owner_id") or p_data.get("discord_user_id")
            if json_owner and str(user.id) == str(json_owner):
                return True
    except Exception:
        pass

    # 3. Fallback: เช็คว่าเป็นเจ้าของ Discord Application (ผู้สร้างบอท) หรือไม่
    try:
        bot = config.get_bot()
        if bot is not None and await bot.is_owner(user):
            return True
    except Exception:
        pass

    return False


async def _is_admin_or_owner(user, guild=None, channel=None) -> bool:
    if await is_portfolio_owner(user):
        return True
    if not (config.MY_GUILD_ID and guild and getattr(guild, "id", None) == config.MY_GUILD_ID):
        return False
    try:
        if channel and hasattr(user, "guild_permissions"):
            if user.guild_permissions.administrator:
                return True
        if channel:
            perms = channel.permissions_for(user)
            if perms and perms.administrator:
                return True
    except Exception:
        pass
    return False


def _compute_user_semi_exposure(user_id=None) -> float | None:
    try:
        p_data = get_user_portfolio_data(user_id) if user_id else load_portfolio_data()
        holdings = (p_data or {}).get("holdings") or {}
        if not holdings:
            return None
        tot_v = sum(float(h.get("current_value_usd", 0)) for h in holdings.values())
        if tot_v <= 0:
            return None
        semi_v = sum(float(h.get("current_value_usd", 0)) for s, h in holdings.items() if s in SEMI_TICKERS)
        return semi_v / tot_v
    except Exception:
        return None


def build_portfolio_embed(user_id=None, user_name="", refresh_live_prices=True):
    data = get_user_portfolio_data(user_id) if user_id else load_portfolio_data()
    display_title_name = f"{user_name}'s Portfolio" if user_name else "Dime! Portfolio"
    if not data or not data.get("holdings"):
        if user_id:
            embed = discord.Embed(
                title=f"💼 พอร์ตโฟลิโอของคุณ ({display_title_name})",
                description=(
                    "ยังไม่มีข้อมูลหุ้นในพอร์ตโฟลิโอของคุณในระบบ\n\n"
                    "**วิธีเริ่มต้นเพิ่มหุ้นในพอร์ต:**\n"
                    "• กดปุ่ม **`[➕ เพิ่ม/แก้หุ้น]`** ด้านล่าง เพื่อกรอกผ่านฟอร์ม\n"
                    "• หรือพิมพ์คำสั่ง: `/port_add <ชื่อย่อหุ้น> <จำนวนหุ้น> <ต้นทุนเฉลี่ย>`\n"
                    "  *(เช่น `/port_add NVDA 1.5 210.0`)*"
                ),
                color=0x3498DB
            )
            return embed
        embed = discord.Embed(
            title="💼 ไม่พบข้อมูลพอร์ตโฟลิโอ (portfolio_holdings.json)",
            description="กรุณาตรวจสอบว่ามีไฟล์ `portfolio_holdings.json` อยู่ในโฟลเดอร์บอทเรียบร้อยแล้ว",
            color=0xE74C3C
        )
        return embed

    summary = data.get("portfolio_summary", {})
    holdings = data.get("holdings", {})
    source_name = f"{user_name}'s Portfolio" if user_name else data.get("source", "Dime! Portfolio")

    symbols = list(holdings.keys())
    fetched_map = {}
    if refresh_live_prices and symbols:
        try:
            fetched_items = list(config._fetch_executor.map(market_data.fetch_ticker_data, symbols))
            for s, item in zip(symbols, fetched_items):
                if item:
                    fetched_map[s] = item
        except Exception as e:
            print(f"Error fetching live prices for portfolio: {e}")

    total_cost_exact = 0.0
    total_cost_sum = 0.0
    total_value = 0.0
    updated_holdings = []

    for sym, h in holdings.items():
        shares = float(h.get("shares", 0))
        avg_cost = float(h.get("avg_cost_usd", 0))
        cost = float(h.get("total_cost_usd", round(shares * avg_cost, 2)))
        category = h.get("category", "General")

        fallback_p = float(h.get("current_price_usd") or avg_cost)
        curr_price = fallback_p if not math.isnan(fallback_p) else avg_cost
        live_item = fetched_map.get(sym)
        if live_item and live_item.get('tech'):
            p_cand = float(live_item['tech'].get('price', 0))
            if not math.isnan(p_cand) and p_cand > 0:
                curr_price = p_cand

        curr_val = round(shares * curr_price, 2)
        pnl_val = round(curr_val - cost, 2)
        pnl_pct = (pnl_val / cost * 100) if cost > 0 else 0.0

        total_cost_exact += shares * avg_cost
        total_cost_sum += cost
        total_value += curr_val

        updated_holdings.append({
            "ticker": sym,
            "shares": shares,
            "avg_cost": avg_cost,
            "curr_price": curr_price,
            "cost": cost,
            "curr_val": curr_val,
            "pnl_val": pnl_val,
            "pnl_pct": pnl_pct,
            "category": category
        })

    total_cost = round(total_cost_exact, 2) if total_cost_exact > 0 else round(total_cost_sum, 2)
    total_value = round(total_value, 2)
    total_pnl = round(total_value - total_cost, 2)
    total_pnl_pct = (total_pnl / total_cost * 100) if total_cost > 0 else 0.0

    updated_holdings.sort(key=lambda x: x["curr_val"], reverse=True)
    for item in updated_holdings:
        item["weight_pct"] = (item["curr_val"] / total_value * 100) if total_value > 0 else 0.0

    if refresh_live_prices and fetched_map and str(user_id or "") not in {"unit_test_user_888", "test_user_999", "friend_123"}:
        try:
            with config._file_lock:
                for item in updated_holdings:
                    sym = item["ticker"]
                    if sym in holdings:
                        holdings[sym]["current_price_usd"] = round(item["curr_price"], 2)
                        holdings[sym]["current_value_usd"] = item["curr_val"]
                        holdings[sym]["pnl_usd"] = item["pnl_val"]
                        holdings[sym]["pnl_pct"] = round(item["pnl_pct"], 2)
                        holdings[sym]["weight_pct"] = round(item["weight_pct"], 2)
                fx_r = float(summary.get("fx_rate_thb") or 33.67)
                if market_data._macro_cache.get('data') and market_data._macro_cache['data'].get('fx_thb'):
                    fx_r = float(market_data._macro_cache['data']['fx_thb'])
                summary.update({
                    "fx_rate_thb": fx_r,
                    "total_assets": len(updated_holdings),
                    "total_cost_usd": total_cost,
                    "total_value_usd": total_value,
                    "total_value_thb": round(total_value * fx_r, 2),
                    "total_pnl_usd": total_pnl,
                    "total_pnl_pct": round(total_pnl_pct, 2),
                })
                data["portfolio_summary"] = summary
                data["price_updated_at"] = datetime.datetime.now(datetime.timezone.utc).astimezone().isoformat(timespec="seconds")
                owner_uid = str(config.DISCORD_OWNER_ID or data.get("owner_id") or "").strip()
                if not user_id or str(user_id) == owner_uid:
                    storage._write_json_local_only(config.PORTFOLIO_FILE, data)
                target_save_uid = str(user_id or owner_uid).strip()
                if target_save_uid:
                    u_ports = load_user_portfolios()
                    if target_save_uid in u_ports or target_save_uid == owner_uid:
                        u_ports[target_save_uid] = data
                        storage._write_json_local_only(config.USER_PORTFOLIO_FILE, u_ports)
        except Exception:
            pass

    color = 0x2ECC71 if total_pnl >= 0 else 0xE74C3C
    pnl_sign = "+" if total_pnl >= 0 else ""
    pnl_emoji = "🟢" if total_pnl >= 0 else "🔴"

    now_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    embed = discord.Embed(
        title=f"💼 สรุปภาพรวมพอร์ตการลงทุน ({source_name})",
        description=f"อัปเดตราคาตลาดสหรัฐฯ ล่าสุด • {now_str}",
        color=color
    )

    embed.add_field(
        name="💰 มูลค่าพอร์ตรวม (Total Value)",
        value=f"**${total_value:,.2f}**\n(ต้นทุน: `${total_cost:,.2f}`)",
        inline=True
    )
    embed.add_field(
        name=f"{pnl_emoji} กำไร/ขาดทุนรวม (Total PnL)",
        value=f"**{pnl_sign}${total_pnl:,.2f}**\n(`{pnl_sign}{total_pnl_pct:.2f}%`)",
        inline=True
    )
    embed.add_field(
        name="📦 สินทรัพย์ทั้งหมด",
        value=f"**{len(updated_holdings)}** ตัว",
        inline=True
    )

    # Category Breakdown
    cats = {}
    for item in updated_holdings:
        c = item["category"]
        cats[c] = cats.get(c, 0.0) + item["curr_val"]
    cat_strs = [f"• **{k}**: {(v/total_value*100):.1f}% (`${v:,.1f}`)" for k, v in cats.items()]
    embed.add_field(
        name="📊 สัดส่วนตามหมวดหมู่ (Allocation)",
        value="\n".join(cat_strs) if cat_strs else "-",
        inline=False
    )

    # Holdings details
    lines = []
    for item in updated_holdings:
        sym = item["ticker"]
        sign = "+" if item["pnl_val"] >= 0 else ""
        sym_emoji = "🟢" if item["pnl_val"] >= 0 else "🔴"
        avg_c = item["avg_cost"]
        avg_c_str = f"{avg_c:.4f}".rstrip("0").rstrip(".")
        if "." not in avg_c_str or len(avg_c_str.split(".")[1]) < 2:
            avg_c_str = f"{avg_c:.2f}"
        lines.append(
            f"{sym_emoji} **`{sym:<5}`** | `${item['curr_price']:.2f}` | ทุนรวม `${item['cost']:.2f}` (ทุน/หุ้น `${avg_c_str}`) | "
            f"**{sign}{item['pnl_pct']:.2f}%** ({sign}${item['pnl_val']:.2f}) | พอร์ต {item['weight_pct']:.1f}%"
        )

    embed.add_field(
        name="📋 รายละเอียดสินทรัพย์ในพอร์ต",
        value="\n".join(lines[:15]) if lines else "ไม่มีรายการ",
        inline=False
    )

    # DCA Simulator for holdings in drawdown
    cash_thb = float(summary.get("cash_thb") or 0.0)
    fx_disp = float(summary.get("fx_rate_thb") or 33.67)
    red_items = [it for it in updated_holdings if it["pnl_pct"] < -1.0 and it["curr_price"] > 0]
    if cash_thb >= 50 and red_items:
        red_items.sort(key=lambda x: x["pnl_pct"])
        tranche_thb = cash_thb if cash_thb <= 1500 else round(cash_thb * 0.40, -1)
        buy_usd = round(tranche_thb / fx_disp, 2)
        sim_strs = []
        for it in red_items[:3]:
            add_sh = buy_usd / it["curr_price"]
            new_sh = it["shares"] + add_sh
            new_cost = it["cost"] + buy_usd
            new_avg = new_cost / new_sh if new_sh > 0 else it["avg_cost"]
            new_val = new_sh * it["curr_price"]
            new_pct = ((new_val - new_cost) / new_cost * 100) if new_cost > 0 else 0.0
            sim_strs.append(
                f"• **`{it['ticker']:<5}`** (@ `${it['curr_price']:.2f}`): ได้ `+{add_sh:.5f}` หุ้น | "
                f"ทุน `${it['avg_cost']:.2f}` ➔ **`${new_avg:.2f}`** (`{it['pnl_pct']:.2f}%` ➔ **`{new_pct:.2f}%`**)"
            )
        embed.add_field(
            name=f"🧮 จำลองผลหลังถัวเฉลี่ย (งบ {tranche_thb:,.0f} THB ≈ ${buy_usd:.2f})",
            value="\n".join(sim_strs),
            inline=False
        )

    embed.set_footer(text="Dime! App Portfolio • ข้อมูลเพื่อประกอบการตัดสินใจส่วนบุคคล")
    return embed
