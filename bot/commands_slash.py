import asyncio
import re

import discord
from discord import app_commands

import bot.alerts as alerts
import bot.config as config
import bot.embeds as embeds
import bot.market_data as market_data
import bot.portfolio as portfolio
import bot.storage_supabase as storage
import bot.views as views


# ==================== AUTOCOMPLETE HELPERS ====================

async def ticker_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    user_id = str(interaction.user.id)
    p_data = portfolio.get_user_portfolio_data(user_id) or {}
    port_syms = list((p_data.get("holdings") or {}).keys())
    port_set = set(port_syms)
    watchlist = storage.get_user_symbols(user_id)
    watchlist_set = set(watchlist)
    combined = list(dict.fromkeys(port_syms + watchlist + config.POPULAR_TICKERS))

    current = config.clean_ticker(current)
    if not current:
        matches = combined[:25]
    else:
        matches = [s for s in combined if current in s]
        if current not in matches and len(current) <= 5:
            matches.insert(0, current)

    def _tag(sym: str) -> str:
        if sym in port_set and sym in watchlist_set:
            return f"{sym} (💼 พอร์ต + ⭐ WL)"
        if sym in port_set:
            return f"{sym} (💼 ในพอร์ต)"
        if sym in watchlist_set:
            return f"{sym} (⭐ ใน Watchlist)"
        return sym

    return [
        app_commands.Choice(name=_tag(sym), value=sym)
        for sym in matches[:25]
    ]


async def watchlist_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    user_id = str(interaction.user.id)
    watchlist = storage.get_user_symbols(user_id)
    current = current.upper().strip()
    matches = [s for s in watchlist if current in s] if current else watchlist
    return [app_commands.Choice(name=sym, value=sym) for sym in matches[:25]]


async def portfolio_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    user_id = str(interaction.user.id)
    p_data = portfolio.get_user_portfolio_data(user_id) or {}
    holdings = list((p_data.get("holdings") or {}).keys())
    current = current.upper().strip()
    matches = [s for s in holdings if current in s] if current else holdings
    return [app_commands.Choice(name=f"{sym} (💼 ในพอร์ต)", value=sym) for sym in matches[:25]]


async def alert_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    user_id = str(interaction.user.id)
    u_alerts = alerts.load_user_alerts().get(user_id, [])
    active_syms = list(dict.fromkeys([a.get("symbol", "") for a in u_alerts if a.get("symbol")]))
    current = current.upper().strip()
    matches = [s for s in active_syms if current in s] if current else active_syms
    return [app_commands.Choice(name=f"{sym} (🔔 ตั้งเตือนไว้)", value=sym) for sym in matches[:25]]


async def period_autocomplete(interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
    options = [
        ("5 วัน (5d)", "5d"),
        ("1 เดือน (1mo)", "1mo"),
        ("3 เดือน (3mo)", "3mo"),
        ("6 เดือน (6mo)", "6mo"),
        ("1 ปี (1y)", "1y"),
    ]
    current = current.lower().strip()
    return [
        app_commands.Choice(name=label, value=val)
        for label, val in options if current in val or current in label.lower()
    ]


# ==================== SHARED WATCHLIST HELPERS ====================

async def _add_tickers_for_user(user_id: str, tickers: str, display_name: str, usage_hint: str) -> tuple[discord.Embed | None, str | None]:
    raw_list = list(dict.fromkeys([config.clean_ticker(s) for s in re.split(r'[,;\s]+', tickers) if config.clean_ticker(s)]))
    if not raw_list:
        return None, usage_hint
    if len(raw_list) > 15:
        return None, "⚠️ เพื่อความเสถียรของระบบ กรุณาเพิ่มหุ้นไม่เกินครั้งละ 15 ตัวครับ"

    with config._file_lock:
        watchlists = storage.load_user_watchlists()
        current_snap = list(watchlists.get(user_id, []))

    if len(current_snap) >= config._MAX_WATCHLIST_SIZE:
        return None, f"⚠️ Watchlist ของคุณมีหุ้นครบ {config._MAX_WATCHLIST_SIZE} ตัวแล้ว (จำกัดสูงสุด {config._MAX_WATCHLIST_SIZE} ตัว) กรุณาลบตัวที่ไม่ใช้ออกก่อนครับ"

    already_in = []
    to_validate = []
    for sym in raw_list:
        if len(current_snap) + len(to_validate) >= config._MAX_WATCHLIST_SIZE:
            break
        if sym in current_snap:
            already_in.append(sym)
        else:
            to_validate.append(sym)

    valid_syms = []
    invalid = []
    if to_validate:
        loop = asyncio.get_running_loop()

        def _check_batch(batch):
            return list(config._fetch_executor.map(market_data.is_valid_ticker, batch))

        val_flags = await loop.run_in_executor(config._executor, _check_batch, to_validate)
        for sym, is_val in zip(to_validate, val_flags):
            if is_val:
                valid_syms.append(sym)
            else:
                invalid.append(sym)

    added = []
    with config._file_lock:
        watchlists = storage.load_user_watchlists()
        current = list(watchlists.get(user_id, []))
        for sym in valid_syms:
            if len(current) >= config._MAX_WATCHLIST_SIZE:
                break
            if sym in current:
                if sym not in already_in:
                    already_in.append(sym)
            else:
                current.append(sym)
                added.append(sym)
        if added:
            watchlists[user_id] = current
            storage.save_user_watchlists(watchlists)

    embed = discord.Embed(
        title=f"📝 อัปเดต Watchlist ของคุณ ({display_name})",
        color=0x2ECC71 if added else 0xF1C40F
    )
    if added:
        embed.add_field(name="✅ เพิ่มสำเร็จ", value=", ".join([f"`{s}`" for s in added]), inline=False)
    if already_in:
        embed.add_field(name="ℹ️ มีอยู่ในลิสต์อยู่แล้ว", value=", ".join([f"`{s}`" for s in already_in]), inline=False)
    if invalid:
        embed.add_field(name="❌ ไม่พบข้อมูลหุ้น (โปรดตรวจตัวสะกด)", value=", ".join([f"`{s}`" for s in invalid]), inline=False)

    embed.add_field(
        name=f"📌 ลิสต์ปัจจุบันของคุณ ({len(current)} ตัว)",
        value=", ".join([f"`{s}`" for s in current]) if current else "*ไม่มีหุ้นในลิสต์*",
        inline=False
    )
    return embed, None


def _remove_tickers_for_user(user_id: str, ticker: str) -> tuple[list[str], list[str], list[str]]:
    raw_list = list(dict.fromkeys([config.clean_ticker(s) for s in re.split(r'[,;\s]+', ticker) if config.clean_ticker(s)]))
    with config._file_lock:
        watchlists = storage.load_user_watchlists()
        current = list(watchlists.get(user_id, []))
        removed = []
        not_found = []
        for sym in raw_list:
            if sym in current:
                current.remove(sym)
                removed.append(sym)
            else:
                not_found.append(sym)
        if removed:
            watchlists[user_id] = current
            storage.save_user_watchlists(watchlists)
    return removed, not_found, current


async def _clear_watchlist_impl(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    with config._file_lock:
        watchlists = storage.load_user_watchlists()
        watchlists[user_id] = []
        storage.save_user_watchlists(watchlists)
    embed = embeds.build_watchlist_embed(interaction.user.display_name, [])
    view = views.WatchlistView(user_id, interaction.user.display_name)
    await interaction.response.send_message(content="🗑️ **ล้าง Watchlist ส่วนตัวของคุณให้ว่างเปล่าเรียบร้อยแล้ว**", embed=embed, view=view, ephemeral=True)


# ==================== SLASH COMMANDS ====================

@app_commands.command(name="watchlist", description="ดูรายการหุ้นใน Watchlist ส่วนตัวของคุณ (เริ่มต้นว่างเปล่า)")
async def slash_watchlist(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    symbols = storage.get_user_symbols(user_id)
    embed = embeds.build_watchlist_embed(interaction.user.display_name, symbols)
    view = views.WatchlistView(user_id, interaction.user.display_name)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


@app_commands.command(name="add", description="เพิ่มหุ้นเข้า Watchlist ส่วนตัว (ใส่ได้หลายตัวคั่นด้วยลูกน้ำ เช่น NVDA, AAPL, PLTR)")
@app_commands.describe(tickers="ชื่อย่อหุ้นที่ต้องการเพิ่ม (คั่นด้วยลูกน้ำหรือเว้นวรรค)")
async def slash_add(interaction: discord.Interaction, tickers: str):
    await interaction.response.defer(ephemeral=True)
    embed, err_msg = await _add_tickers_for_user(
        str(interaction.user.id),
        tickers,
        interaction.user.display_name,
        "⚠️ กรุณาระบุชื่อย่อหุ้น เช่น `/add AAPL` หรือ `/add NVDA, AMD, PLTR`",
    )
    if err_msg:
        await interaction.followup.send(err_msg, ephemeral=True)
        return
    await interaction.followup.send(embed=embed, ephemeral=True)


@app_commands.command(name="remove", description="ลบหุ้นออกจาก Watchlist ส่วนตัวของคุณ")
@app_commands.autocomplete(ticker=watchlist_autocomplete)
@app_commands.describe(ticker="ชื่อหุ้นที่ต้องการลบ (มีแนะนำเฉพาะหุ้นใน Watchlist ของคุณ)")
async def slash_remove(interaction: discord.Interaction, ticker: str):
    removed, not_found, current = _remove_tickers_for_user(str(interaction.user.id), ticker)

    embed = discord.Embed(
        title=f"🗑️ ผลการลบหุ้นออกจาก Watchlist ({interaction.user.display_name})",
        color=0xE74C3C if removed else 0xF1C40F
    )
    if removed:
        embed.add_field(name="🗑️ ลบสำเร็จ", value=", ".join([f"`{s}`" for s in removed]), inline=False)
    if not_found:
        embed.add_field(name="⚠️ ไม่พบใน Watchlist", value=", ".join([f"`{s}`" for s in not_found]), inline=False)

    embed.add_field(
        name=f"📌 ลิสต์คงเหลือ ({len(current)} ตัว)",
        value=", ".join([f"`{s}`" for s in current]) if current else "*ไม่มีหุ้นในลิสต์ (ว่างเปล่า)*",
        inline=False
    )
    await interaction.response.send_message(embed=embed, ephemeral=True)


@app_commands.command(name="clear_watchlist", description="ล้างหุ้นทั้งหมดใน Watchlist ส่วนตัวของคุณให้ว่างเปล่า")
async def slash_clear_watchlist(interaction: discord.Interaction):
    await _clear_watchlist_impl(interaction)


@app_commands.command(name="reset_watchlist", description="ล้างหุ้นใน Watchlist ส่วนตัวกลับเป็นค่าว่างเริ่มต้น")
async def slash_reset_watchlist(interaction: discord.Interaction):
    await _clear_watchlist_impl(interaction)


@app_commands.command(name="scan", description="สแกนและจัดอันดับหุ้นตามระบบ Quant ใน Watchlist ส่วนตัวของคุณ")
async def slash_scan(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    symbols = storage.get_user_symbols(user_id)
    if not symbols:
        embed = embeds.build_scan_embed([], interaction.user.display_name)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return

    await interaction.response.defer(ephemeral=True)
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, embeds.build_scan_embed, symbols, interaction.user.display_name, user_id)
    view = views.ScanView(user_id, interaction.user.display_name)
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)


@app_commands.command(name="check", description="วิเคราะห์คะแนนเจาะลึก 5 มิติของหุ้นรายตัว (Fundamental, Tech, Valuation)")
@app_commands.autocomplete(ticker=ticker_autocomplete)
@app_commands.describe(ticker="ชื่อย่อหุ้น เช่น NVDA, TSLA, AAPL")
async def slash_check(interaction: discord.Interaction, ticker: str):
    user_id = str(interaction.user.id)
    ticker = config.clean_ticker(ticker)
    if not ticker:
        embed, _ = embeds.build_check_embed(ticker, user_id)
        await interaction.response.send_message(embed=embed, ephemeral=True)
        return
    await interaction.response.defer()
    loop = asyncio.get_running_loop()
    embed, ev = await loop.run_in_executor(config._executor, embeds.build_check_embed, ticker, user_id)
    if ev is None:
        await interaction.followup.send(embed=embed)
        return
    view = views.CheckView(ticker, user_id)
    await interaction.followup.send(embed=embed, view=view)


@app_commands.command(name="price", description="เช็คข้อมูลราคาตลาดแบบละเอียด (Day Range, Volume, RVOL)")
@app_commands.autocomplete(ticker=ticker_autocomplete)
@app_commands.describe(ticker="ชื่อย่อหุ้น เช่น NVDA, AAPL")
async def slash_price(interaction: discord.Interaction, ticker: str):
    user_id = str(interaction.user.id)
    ticker = config.clean_ticker(ticker)
    if not ticker:
        await interaction.response.send_message(embed=embeds.build_price_embed(ticker), ephemeral=True)
        return
    await interaction.response.defer()
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, embeds.build_price_embed, ticker)
    view = views.PriceView(ticker, user_id)
    await interaction.followup.send(embed=embed, view=view)


@app_commands.command(name="history", description="ดูตารางราคาย้อนหลัง พร้อมผลตอบแทนรอบช่วงเวลา")
@app_commands.autocomplete(ticker=ticker_autocomplete, period=period_autocomplete)
@app_commands.describe(ticker="ชื่อย่อหุ้น", period="ช่วงเวลา (5d, 1mo, 3mo, 6mo, 1y)")
async def slash_history(interaction: discord.Interaction, ticker: str, period: str = "1mo"):
    ticker = config.clean_ticker(ticker)
    if not ticker:
        await interaction.response.send_message(embed=embeds.build_history_embed(ticker, period), ephemeral=True)
        return
    await interaction.response.defer()
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, embeds.build_history_embed, ticker, period)
    view = views.HistoryView(ticker, period)
    await interaction.followup.send(embed=embed, view=view)


@app_commands.command(name="compare", description="เปรียบเทียบหุ้น 2 ตัวแบบตัวต่อตัว (คะแนน 5 มิติ, P/E, PEG, RSI)")
@app_commands.autocomplete(ticker1=ticker_autocomplete, ticker2=ticker_autocomplete)
@app_commands.describe(ticker1="หุ้นตัวที่ 1 (เช่น NVDA)", ticker2="หุ้นตัวที่ 2 (เช่น TSM)")
async def slash_compare(interaction: discord.Interaction, ticker1: str, ticker2: str):
    await interaction.response.defer()
    loop = asyncio.get_running_loop()
    ticker1 = config.clean_ticker(ticker1)
    ticker2 = config.clean_ticker(ticker2)
    embed = await loop.run_in_executor(config._executor, embeds.build_compare_embed, ticker1, ticker2)
    await interaction.followup.send(embed=embed)


@app_commands.command(name="macro", description="ตรวจสอบสภาวะตลาดรวม (Macro Regime, VIX, 10Y Yield, SPX)")
async def slash_macro(interaction: discord.Interaction):
    await interaction.response.defer()
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, embeds.build_macro_embed)
    await interaction.followup.send(embed=embed)


@app_commands.command(name="portfolio", description="ดูภาพรวมพอร์ตโฟลิโอของคุณ (มูลค่ารวม, PnL, สัดส่วนสินทรัพย์)")
async def slash_portfolio(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, interaction.user.display_name, True)
    view = views.PortfolioView(user_id, interaction.user.display_name)
    await interaction.followup.send(embed=embed, view=view, ephemeral=True)


@app_commands.command(name="port_add", description="เพิ่ม/ทับค่าหุ้น หรือซื้อถัวเฉลี่ยเพิ่มในพอร์ต (คำนวณต้นทุนใหม่และตัดเงินสดอัตโนมัติ)")
@app_commands.autocomplete(ticker=ticker_autocomplete)
@app_commands.describe(
    ticker="ชื่อย่อหุ้น เช่น NVDA, GOOGL, VOO",
    shares="จำนวนหุ้น (หรือยอดเงินที่ซื้อเพิ่ม หากเลือกโหมดซื้อเพิ่ม THB/USD)",
    avg_cost="ราคาต้นทุนเฉลี่ย หรือราคาที่เคาะซื้อ USD (ใส่ 0 เพื่อใช้ราคาตลาดปัจจุบัน)",
    mode="โหมดการบันทึก: ทับค่าเดิม (set) หรือ ซื้อถัวเพิ่มอัตโนมัติ (buy_thb / buy_usd / buy_shares)",
    category="หมวดหมู่ (ไม่บังคับ) เช่น Semiconductor, Core ETF, Big Tech"
)
@app_commands.choices(mode=[
    app_commands.Choice(name="📝 ทับค่าเดิม (ระบุจำนวนหุ้นรวม + ต้นทุนเฉลี่ย)", value="set"),
    app_commands.Choice(name="💸 ซื้อถัวเพิ่มด้วยเงินบาท (ใส่ยอด THB ในช่อง shares)", value="buy_thb"),
    app_commands.Choice(name="💵 ซื้อถัวเพิ่มด้วยดอลลาร์ (ใส่ยอด USD ในช่อง shares)", value="buy_usd"),
    app_commands.Choice(name="➕ ซื้อถัวเพิ่มตามจำนวนหุ้น (ใส่หุ้นที่ซื้อเพิ่มในช่อง shares)", value="buy_shares"),
])
async def slash_port_add(interaction: discord.Interaction, ticker: str, shares: float, avg_cost: float = 0.0, mode: str = "set", category: str = "General"):
    sym = config.clean_ticker(ticker)
    if not sym or not config._is_valid_number(shares) or not config._is_valid_number(avg_cost, allow_zero=True):
        await interaction.response.send_message("❌ กรุณาระบุชื่อหุ้น จำนวนมากกว่า 0 และราคาที่ถูกต้อง", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)
    loop = asyncio.get_running_loop()

    if avg_cost == 0:
        item = await loop.run_in_executor(config._executor, market_data.fetch_ticker_data, sym)
        if item and item.get("tech") and config._is_valid_number(item["tech"].get("price", 0)):
            avg_cost = float(item["tech"]["price"])
        else:
            await interaction.followup.send(f"❌ ไม่สามารถดึงราคาตลาดของ `{sym}` ได้ กรุณาระบุราคา `avg_cost` ด้วยตนเอง", ephemeral=True)
            return

    p_data = portfolio.get_user_portfolio_data(user_id) or {}
    fx_r = float((p_data.get("portfolio_summary") or {}).get("fx_rate_thb") or 33.67)
    spend_thb = 0.0
    actual_mode = "set"

    if mode == "buy_thb":
        spend_thb = shares
        shares = (spend_thb / fx_r) / avg_cost
        actual_mode = "buy"
    elif mode == "buy_usd":
        spend_thb = round(shares * fx_r, 2)
        shares = shares / avg_cost
        actual_mode = "buy"
    elif mode == "buy_shares":
        spend_thb = round((shares * avg_cost) * fx_r, 2)
        actual_mode = "buy"

    if not portfolio.add_user_portfolio_holding(user_id, sym, shares, avg_cost, category, mode=actual_mode, spend_thb=spend_thb):
        await interaction.followup.send(f"⚠️ ไม่สามารถบันทึก `{sym}` ได้ (อาจครบเพดาน {config._MAX_PORTFOLIO_HOLDINGS} หุ้นในพอร์ตแล้ว)", ephemeral=True)
        return
    embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, interaction.user.display_name, True)
    view = views.PortfolioView(user_id, interaction.user.display_name)
    msg_txt = f"✅ ซื้อถัวเพิ่ม `{sym}` (+{shares:.5f} หุ้น @ ${avg_cost:.2f}) คำนวณต้นทุนเฉลี่ยใหม่และหักเงินสดเรียบร้อย!" if actual_mode == "buy" else f"✅ บันทึกหุ้น `{sym}` (จำนวน {shares:g} หุ้น @ ${avg_cost:.2f}) เข้าพอร์ตของคุณเรียบร้อยแล้ว!"
    await interaction.followup.send(msg_txt, embed=embed, view=view, ephemeral=True)


@app_commands.command(name="port_remove", description="ลบหุ้นออกจากพอร์ตโฟลิโอส่วนตัวของคุณ")
@app_commands.autocomplete(ticker=portfolio_autocomplete)
@app_commands.describe(ticker="ชื่อย่อหุ้นที่ต้องการลบ (แนะนำจากหุ้นในพอร์ตของคุณ)")
async def slash_port_remove(interaction: discord.Interaction, ticker: str):
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)
    sym = config.clean_ticker(ticker)
    ok = portfolio.remove_user_portfolio_holding(user_id, sym)
    if not ok:
        await interaction.followup.send(f"⚠️ ไม่พบหุ้น `{sym}` ในพอร์ตโฟลิโอของคุณ", ephemeral=True)
        return
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, interaction.user.display_name, True)
    view = views.PortfolioView(user_id, interaction.user.display_name)
    await interaction.followup.send(f"🗑️ ลบหุ้น `{sym}` ออกจากพอร์ตเรียบร้อยแล้ว", embed=embed, view=view, ephemeral=True)


@app_commands.command(name="port_cash", description="ตั้งค่า เติม หรือถอนยอดเงินสดคงเหลือในพอร์ต (THB)")
@app_commands.describe(
    amount="จำนวนเงินบาท (THB)",
    mode="โหมด: ตั้งยอดใหม่ (set), เติมเงินเพิ่ม (add), ถอน/หักออก (sub)"
)
@app_commands.choices(mode=[
    app_commands.Choice(name="💵 ตั้งยอดเงินสดใหม่ (set)", value="set"),
    app_commands.Choice(name="➕ เติมเงินสดเพิ่ม (add)", value="add"),
    app_commands.Choice(name="➖ ถอน/หักเงินสดออก (sub)", value="sub"),
])
async def slash_port_cash(interaction: discord.Interaction, amount: float, mode: str = "set"):
    user_id = str(interaction.user.id)
    ok, new_cash = portfolio.set_user_portfolio_cash(user_id, amount, mode=mode)
    if not ok:
        await interaction.response.send_message("❌ กรุณาระบุจำนวนเงินสดเป็นตัวเลขที่ถูกต้อง (ไม่ติดลบ)", ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, interaction.user.display_name, False)
    view = views.PortfolioView(user_id, interaction.user.display_name)
    label = {"set": "ตั้งยอดเงินสดใหม่", "add": f"เติมเงินสด +{amount:,.2f} THB", "sub": f"หัก/ถอนเงินสด -{amount:,.2f} THB"}[mode]
    await interaction.followup.send(f"💵 {label} เรียบร้อย! เงินสดคงเหลือ: **{new_cash:,.2f} THB**", embed=embed, view=view, ephemeral=True)


@app_commands.command(name="port_clear", description="ล้างข้อมูลหุ้นทั้งหมดในพอร์ตโฟลิโอส่วนตัวของคุณ")
async def slash_port_clear(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    display_name = interaction.user.display_name

    async def _do_clear(confirm_interaction: discord.Interaction):
        await confirm_interaction.response.defer(ephemeral=True)
        portfolio.clear_user_portfolio(user_id)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, display_name, False)
        view = views.PortfolioView(user_id, display_name)
        await confirm_interaction.edit_original_response(
            content="🗑️ ล้างข้อมูลพอร์ตโฟลิโอของคุณเรียบร้อยแล้ว",
            embed=embed,
            view=view,
        )

    confirm_view = views.ConfirmActionView(user_id, _do_clear)
    await interaction.response.send_message(
        "⚠️ **ยืนยันการล้างข้อมูลพอร์ตโฟลิโอทั้งหมด?** รายการหุ้นและต้นทุนทั้งหมดในพอร์ตของคุณจะถูกลบ",
        view=confirm_view,
        ephemeral=True,
    )


@app_commands.command(name="alert_set", description="ตั้งแจ้งเตือนราคาหุ้น (ใส่ทีละตัว หรือวางหลายตัวในช่อง ticker เช่น MSFT 435, TSM 315)")
@app_commands.autocomplete(ticker=ticker_autocomplete)
@app_commands.describe(
    ticker="ชื่อย่อหุ้น เช่น NVDA หรือวางหลายรายการ เช่น MSFT 435, TSM 315",
    target_price="ราคาเป้าหมาย USD (เว้นว่างได้ถ้าวางราคาไว้ในช่อง ticker แล้ว)",
)
async def slash_alert_set(interaction: discord.Interaction, ticker: str, target_price: float | None = None):
    await interaction.response.defer(ephemeral=True)
    user_id = str(interaction.user.id)
    loop = asyncio.get_running_loop()
    if target_price is not None:
        _, msg = await loop.run_in_executor(config._executor, alerts.add_user_alert, user_id, interaction.channel_id, ticker, target_price)
    else:
        _, msg = await loop.run_in_executor(config._executor, alerts.add_user_alerts_batch, user_id, interaction.channel_id, ticker)
    await interaction.followup.send(msg, ephemeral=True)


@app_commands.command(name="alert_list", description="ดูรายการราคาหุ้นที่ตั้งแจ้งเตือนไว้ทั้งหมดของคุณ")
async def slash_alert_list(interaction: discord.Interaction):
    user_id = str(interaction.user.id)
    embed = alerts.build_alerts_embed(interaction.user.display_name, user_id)
    view = views.AlertsView(user_id, interaction.user.display_name)
    await interaction.response.send_message(embed=embed, view=view, ephemeral=True)


@app_commands.command(name="alert_remove", description="ยกเลิกการแจ้งเตือนราคาหุ้น")
@app_commands.autocomplete(ticker=alert_autocomplete)
@app_commands.describe(ticker="ชื่อย่อหุ้นที่ต้องการยกเลิก (แนะนำจากรายการที่คุณตั้งเตือนไว้)")
async def slash_alert_remove(interaction: discord.Interaction, ticker: str):
    user_id = str(interaction.user.id)
    cnt = alerts.remove_user_alert(user_id, ticker)
    if cnt > 0:
        await interaction.response.send_message(f"🗑️ ลบรายการแจ้งเตือนสำหรับ `{config.clean_ticker(ticker)}` จำนวน {cnt} รายการเรียบร้อยแล้ว", ephemeral=True)
    else:
        await interaction.response.send_message(f"⚠️ ไม่พบรายการแจ้งเตือนที่ตรงกับ `{ticker}` ของคุณ", ephemeral=True)


@app_commands.command(name="playbook", description="คู่มือและกลยุทธ์รับมือตลาดปรับฐานแรง / พอร์ตติดลบ (ถือต่อ vs ช้อนซื้อ vs พัก)")
async def slash_playbook(interaction: discord.Interaction):
    await interaction.response.defer()
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, embeds.build_playbook_embed)
    await interaction.followup.send(embed=embed)


@app_commands.command(name="bot_status", description="ตรวจสอบสถานะ ความเร็ว RAM และรอบรีสตาร์ตอัตโนมัติของบอท")
async def slash_bot_status(interaction: discord.Interaction):
    embed = embeds.build_status_embed()
    view = views.StatusView()
    await interaction.response.send_message(embed=embed, view=view)


@app_commands.command(name="restart", description="คำสั่งแอดมิน: สั่งรีสตาร์ตบอท Discord ทันที")
async def slash_restart(interaction: discord.Interaction):
    if not await portfolio._is_admin_or_owner(interaction.user, interaction.guild, interaction.channel):
        await interaction.response.send_message("⛔ คำสั่งนี้สงวนไว้สำหรับเจ้าของบอทหรือ Admin เท่านั้นครับ", ephemeral=True)
        return
    await interaction.response.send_message("🔄 ได้รับคำสั่งรีสตาร์ตบอท กำลังเริ่มการทำงานใหม่ใน 2 วินาที...", ephemeral=True)
    await config.request_restart(f"สั่งรีสตาร์ตผ่าน /restart โดย {interaction.user.display_name}")


@app_commands.command(name="help", description="ดูคู่มือคำสั่งและวิธีใช้งานบอทวิเคราะห์หุ้น")
async def slash_help(interaction: discord.Interaction):
    embed = embeds.build_help_embed()
    await interaction.response.send_message(embed=embed)


SLASH_COMMANDS = (
    slash_watchlist, slash_add, slash_remove, slash_clear_watchlist, slash_reset_watchlist,
    slash_scan, slash_check, slash_price, slash_history, slash_compare, slash_macro,
    slash_portfolio, slash_port_add, slash_port_remove, slash_port_cash, slash_port_clear,
    slash_alert_set, slash_alert_list, slash_alert_remove,
    slash_playbook, slash_bot_status, slash_restart, slash_help,
)


def register_slash_commands(bot_instance):
    for cmd in SLASH_COMMANDS:
        bot_instance.tree.add_command(cmd)
