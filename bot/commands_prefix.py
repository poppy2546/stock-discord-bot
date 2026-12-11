import asyncio

from discord.ext import commands

import bot.alerts as alerts
import bot.commands_slash as commands_slash
import bot.config as config
import bot.embeds as embeds
import bot.portfolio as portfolio
import bot.storage_supabase as storage
import bot.views as views


# ==================== PREFIX COMMANDS FALLBACK ====================

@commands.command(name="status", aliases=["bot_status"])
async def cmd_status(ctx):
    embed = embeds.build_status_embed()
    view = views.StatusView()
    await ctx.send(embed=embed, view=view)


@commands.command(name="restart")
async def cmd_restart(ctx):
    if not await portfolio._is_admin_or_owner(ctx.author, ctx.guild, ctx.channel):
        await ctx.send("⛔ คำสั่งนี้สงวนไว้สำหรับเจ้าของบอทหรือ Admin เท่านั้นครับ")
        return
    await ctx.send("🔄 กำลังรีสตาร์ตบอท กรุณารอสักครู่...")
    await config.request_restart(f"สั่งรีสตาร์ตผ่าน !restart โดย {ctx.author.display_name}")


@commands.command(name="playbook", aliases=["advice", "crash", "crisis"])
async def cmd_playbook(ctx):
    loop = asyncio.get_running_loop()
    embed = await loop.run_in_executor(config._executor, embeds.build_playbook_embed)
    await ctx.send(embed=embed)


@commands.command(name="watchlist", aliases=["wl"])
async def cmd_wl(ctx):
    user_id = str(ctx.author.id)
    symbols = storage.get_user_symbols(user_id)
    embed = embeds.build_watchlist_embed(ctx.author.display_name, symbols)
    view = views.WatchlistView(user_id, ctx.author.display_name)
    await ctx.send(embed=embed, view=view)


@commands.command(name="add")
async def cmd_add(ctx, *, tickers: str = ""):
    if not tickers:
        await ctx.send("⚠️ กรุณาระบุชื่อหุ้น เช่น `!add TSLA` หรือ `!add AAPL, AMD, PLTR`")
        return
    embed, err_msg = await commands_slash._add_tickers_for_user(
        str(ctx.author.id),
        tickers,
        ctx.author.display_name,
        "⚠️ กรุณาระบุชื่อหุ้นที่ถูกต้อง เช่น `!add TSLA` หรือ `!add AAPL, AMD, PLTR`",
    )
    if err_msg:
        await ctx.send(err_msg)
        return
    await ctx.send(embed=embed)


@commands.command(name="remove", aliases=["rm", "del"])
async def cmd_remove(ctx, *, tickers: str = ""):
    if not tickers:
        await ctx.send("⚠️ กรุณาระบุชื่อหุ้น เช่น `!remove TSLA`")
        return
    removed, _, current = commands_slash._remove_tickers_for_user(str(ctx.author.id), tickers)
    if removed:
        await ctx.send(f"🗑️ ลบ `{', '.join(removed)}` ออกจาก Watchlist ส่วนตัวของคุณแล้ว! (คงเหลือ: `{', '.join(current)}`)" if current else f"🗑️ ลบ `{', '.join(removed)}` เรียบร้อย (ขณะนี้ Watchlist ของคุณว่างเปล่า)")
    else:
        await ctx.send("⚠️ ไม่พบหุ้นดังกล่าวใน Watchlist ของคุณ")


@commands.command(name="clear", aliases=["reset", "clear_watchlist", "reset_watchlist"])
async def cmd_clear(ctx):
    user_id = str(ctx.author.id)
    with config._file_lock:
        watchlists = storage.load_user_watchlists()
        watchlists[user_id] = []
        storage.save_user_watchlists(watchlists)
    await ctx.send(f"🗑️ ล้าง Watchlist ส่วนตัวของคุณ ({ctx.author.display_name}) เป็นค่าว่างเปล่าเรียบร้อยแล้ว")


@commands.command(name="scan")
async def cmd_scan(ctx):
    user_id = str(ctx.author.id)
    symbols = storage.get_user_symbols(user_id)
    if not symbols:
        embed = embeds.build_scan_embed([], ctx.author.display_name)
        await ctx.send(embed=embed)
        return

    async with ctx.typing():
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_scan_embed, symbols, ctx.author.display_name, user_id)
        view = views.ScanView(user_id, ctx.author.display_name)
        await ctx.send(embed=embed, view=view)


@commands.command(name="check")
async def cmd_check(ctx, ticker: str):
    ticker = config.clean_ticker(ticker)
    if not ticker:
        embed, _ = embeds.build_check_embed(ticker, str(ctx.author.id))
        await ctx.send(embed=embed)
        return
    async with ctx.typing():
        loop = asyncio.get_running_loop()
        embed, ev = await loop.run_in_executor(config._executor, embeds.build_check_embed, ticker, str(ctx.author.id))
        if ev is None:
            await ctx.send(embed=embed)
            return
        view = views.CheckView(ticker, str(ctx.author.id))
        await ctx.send(embed=embed, view=view)


@commands.command(name="price")
async def cmd_price(ctx, ticker: str):
    ticker = config.clean_ticker(ticker)
    if not ticker:
        await ctx.send(embed=embeds.build_price_embed(ticker))
        return
    async with ctx.typing():
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_price_embed, ticker)
        view = views.PriceView(ticker, str(ctx.author.id))
        await ctx.send(embed=embed, view=view)


@commands.command(name="history", aliases=["hist"])
async def cmd_history(ctx, ticker: str, period: str = "1mo"):
    ticker = config.clean_ticker(ticker)
    if not ticker:
        await ctx.send(embed=embeds.build_history_embed(ticker, period))
        return
    async with ctx.typing():
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_history_embed, ticker, period)
        view = views.HistoryView(ticker, period)
        await ctx.send(embed=embed, view=view)


@commands.command(name="compare", aliases=["vs"])
async def cmd_compare(ctx, ticker1: str, ticker2: str):
    ticker1 = config.clean_ticker(ticker1)
    ticker2 = config.clean_ticker(ticker2)
    async with ctx.typing():
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_compare_embed, ticker1, ticker2)
        await ctx.send(embed=embed)


@commands.command(name="macro")
async def cmd_macro(ctx):
    async with ctx.typing():
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_macro_embed)
        await ctx.send(embed=embed)


@commands.command(name="portfolio", aliases=["port"])
async def cmd_portfolio(ctx, action: str = "", ticker: str = "", shares: str = "", avg_cost: str = "", category: str = "General"):
    user_id = str(ctx.author.id)
    action = action.lower().strip()

    # 1. Subcommands: !port add <ticker> <shares> <avg_cost> [cat]
    if action in ["add", "set"]:
        if not ticker or not shares or not avg_cost:
            await ctx.send("⚠️ วิธีใช้: `!port add <ชื่อย่อหุ้น> <จำนวนหุ้น> <ต้นทุนเฉลี่ย>` เช่น `!port add NVDA 1.5 210.0`")
            return
        try:
            sh_val = float(shares.replace(",", ""))
            c_val = float(avg_cost.replace("$", "").replace(",", ""))
            if not config._is_valid_number(sh_val) or not config._is_valid_number(c_val, allow_zero=True):
                raise ValueError()
        except ValueError:
            await ctx.send("❌ กรุณาระบุจำนวนหุ้นและต้นทุนเป็นตัวเลขที่ถูกต้อง เช่น `!port add NVDA 1.5 210.0`")
            return
        sym = config.clean_ticker(ticker)
        if not sym:
            await ctx.send("❌ ชื่อย่อหุ้นไม่ถูกต้อง กรุณาระบุเช่น `NVDA`, `VOO`")
            return
        if not portfolio.add_user_portfolio_holding(user_id, sym, sh_val, c_val, category):
            await ctx.send(f"⚠️ ไม่สามารถบันทึก `{sym}` ได้ (อาจครบเพดาน {config._MAX_PORTFOLIO_HOLDINGS} หุ้นในพอร์ตแล้ว)")
            return
        try:
            await ctx.message.delete()
        except Exception:
            pass
        msg = await ctx.send(f"✅ บันทึกหุ้น `{sym}` ในพอร์ตของคุณ ({ctx.author.display_name}) สำเร็จแล้ว!")
        await asyncio.sleep(5)
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # 2. Subcommands: !port remove <ticker>
    if action in ["remove", "rm", "del", "delete"]:
        if not ticker:
            await ctx.send("⚠️ วิธีใช้: `!port remove <ชื่อย่อหุ้น>` เช่น `!port remove NVDA`")
            return
        sym = config.clean_ticker(ticker)
        ok = portfolio.remove_user_portfolio_holding(user_id, sym)
        try:
            await ctx.message.delete()
        except Exception:
            pass
        if ok:
            msg = await ctx.send(f"🗑️ ลบหุ้น `{sym}` ออกจากพอร์ตของคุณแล้ว")
        else:
            msg = await ctx.send(f"⚠️ ไม่พบหุ้น `{sym}` ในพอร์ตของคุณ")
        await asyncio.sleep(5)
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # 3. Subcommands: !port cash <amount|+add|-sub>
    if action in ["cash", "thb"]:
        if not ticker:
            await ctx.send("⚠️ วิธีใช้: `!port cash <ยอดบาท>` เช่น `!port cash 5000`, `!port cash +2000`, `!port cash -500`")
            return
        raw = ticker.strip().replace(",", "").replace("฿", "").upper().replace("THB", "").replace("B", "").strip()
        c_mode = "set"
        if raw.startswith("+"):
            c_mode = "add"
            raw = raw[1:].strip()
        elif raw.startswith("-"):
            c_mode = "sub"
            raw = raw[1:].strip()
        try:
            amt = float(raw)
        except ValueError:
            await ctx.send("❌ กรุณาระบุยอดเงินสดเป็นตัวเลขที่ถูกต้อง เช่น `5000` หรือ `+2000`")
            return
        ok, new_cash = portfolio.set_user_portfolio_cash(user_id, amt, mode=c_mode)
        if not ok:
            await ctx.send("❌ ยอดเงินสดไม่ถูกต้อง (ต้องเป็นตัวเลขที่ไม่ติดลบ)")
            return
        try:
            await ctx.message.delete()
        except Exception:
            pass
        msg = await ctx.send(f"💵 อัปเดตเงินสดพอร์ตของคุณ ({ctx.author.display_name}) เรียบร้อย! คงเหลือ **{new_cash:,.2f} THB**")
        await asyncio.sleep(5)
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # 4. Subcommands: !port clear
    if action in ["clear", "reset"]:
        portfolio.clear_user_portfolio(user_id)
        try:
            await ctx.message.delete()
        except Exception:
            pass
        msg = await ctx.send(f"🗑️ ล้างข้อมูลพอร์ตของคุณ ({ctx.author.display_name}) เรียบร้อยแล้ว")
        await asyncio.sleep(5)
        try:
            await msg.delete()
        except Exception:
            pass
        return

    # 5. View portfolio: ส่งเข้า DM ถ้าพิมพ์ในเซิร์ฟเวอร์ เพื่อความเป็นส่วนตัว
    if ctx.guild:
        try:
            await ctx.message.delete()
        except Exception:
            pass
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, ctx.author.display_name, True)
        view = views.PortfolioView(user_id, ctx.author.display_name)
        try:
            await ctx.author.send(embed=embed, view=view)
            msg = await ctx.send(f"🔒 {ctx.author.mention} ส่งสรุปพอร์ตโฟลิโอของคุณให้ทาง DM ส่วนตัวแล้วครับ เพื่อความเป็นส่วนตัว")
            await asyncio.sleep(5)
            try:
                await msg.delete()
            except Exception:
                pass
        except Exception:
            await ctx.send(embed=embed, view=view)
    else:
        async with ctx.typing():
            loop = asyncio.get_running_loop()
            embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, user_id, ctx.author.display_name, True)
            view = views.PortfolioView(user_id, ctx.author.display_name)
            await ctx.send(embed=embed, view=view)


@commands.command(name="alert", aliases=["alerts"])
async def cmd_alert(ctx, action: str = "list", *, args: str = ""):
    action = action.lower().strip()
    user_id = str(ctx.author.id)
    if action in ["list", "show"]:
        embed = alerts.build_alerts_embed(ctx.author.display_name, user_id)
        view = views.AlertsView(user_id, ctx.author.display_name)
        await ctx.send(embed=embed, view=view)
    elif action in ["set", "add"]:
        if not args.strip():
            await ctx.send("⚠️ วิธีใช้: `!alert set NVDA 250` หรือวางหลายตัวพร้อมกัน เช่น `!alert set MSFT 435, TSM 315`")
            return
        loop = asyncio.get_running_loop()
        _, msg = await loop.run_in_executor(config._executor, alerts.add_user_alerts_batch, user_id, ctx.channel.id, args)
        await ctx.send(msg)
    elif action in ["remove", "rm", "del", "delete"]:
        ticker = args.strip()
        if not ticker:
            await ctx.send("⚠️ วิธีใช้: `!alert remove <ticker>` เช่น `!alert remove NVDA`")
            return
        cnt = alerts.remove_user_alert(user_id, ticker)
        if cnt > 0:
            await ctx.send(f"🗑️ ลบรายการแจ้งเตือนสำหรับ `{config.clean_ticker(ticker)}` จำนวน {cnt} รายการเรียบร้อยแล้ว")
        else:
            await ctx.send("⚠️ ไม่พบรายการแจ้งเตือนที่ตรงกับคำสั่งของคุณ")
    elif action in ["clear", "reset"]:
        with config._file_lock:
            all_alerts = alerts.load_user_alerts()
            all_alerts[user_id] = []
            alerts.save_user_alerts(all_alerts)
        await ctx.send(f"🗑️ ล้างรายการแจ้งเตือนทั้งหมดของคุณ ({ctx.author.display_name}) เรียบร้อยแล้ว")
    else:
        # รองรับการพิมพ์/วางแบบสั้น เช่น !alert MSFT 435, TSM 315
        combined = f"{action} {args}".strip()
        if alerts.parse_alert_pairs(combined):
            loop = asyncio.get_running_loop()
            _, msg = await loop.run_in_executor(config._executor, alerts.add_user_alerts_batch, user_id, ctx.channel.id, combined)
            await ctx.send(msg)
        else:
            await ctx.send("⚠️ คำสั่งย่อยไม่ถูกต้อง: ใช้ `!alert list`, `!alert set <ticker> <price>`, หรือ `!alert rm <ticker>`")


@commands.command(name="alert_set")
async def cmd_alert_set(ctx, *, args: str = ""):
    if not args.strip():
        await ctx.send("⚠️ วิธีใช้: วางคำสั่งได้เลย เช่น `/alert_set MSFT 435` หรือวางหลายบรรทัดพร้อมกัน")
        return
    loop = asyncio.get_running_loop()
    _, msg = await loop.run_in_executor(
        config._executor, alerts.add_user_alerts_batch, str(ctx.author.id), ctx.channel.id, args
    )
    await ctx.send(msg)


@commands.command(name="help")
async def cmd_help(ctx):
    embed = embeds.build_help_embed()
    await ctx.send(embed=embed)


@commands.command(name="sync")
async def cmd_sync(ctx):
    """คำสั่งแอดมิน: ซิงค์และล้างคำสั่ง Slash Commands ที่ซ้ำซ้อน"""
    if not await portfolio._is_admin_or_owner(ctx.author, ctx.guild, ctx.channel):
        await ctx.send("⛔ คำสั่งนี้สงวนไว้สำหรับ Admin หรือเจ้าของบอทเท่านั้น")
        return

    msg = await ctx.send("🔄 กำลังตรวจสอบและจัดระเบียบ Slash Commands...")
    try:
        if ctx.guild:
            ctx.bot.tree.clear_commands(guild=ctx.guild)
            await ctx.bot.tree.sync(guild=ctx.guild)
        synced = await ctx.bot.tree.sync()
        await msg.edit(content=f"✅ จัดการเรียบร้อย! ขณะนี้มี Global Commands `{len(synced)}` คำสั่ง (ล้างคำสั่งซ้ำในเซิร์ฟเวอร์สำเร็จ)")
    except Exception as e:
        print(f"Error in cmd_sync: {type(e).__name__}: {e}", flush=True)
        await msg.edit(content="❌ เกิดข้อผิดพลาดในการซิงค์คำสั่ง กรุณาดู log ของบอท")


PREFIX_COMMANDS = (
    cmd_status, cmd_restart, cmd_playbook, cmd_wl, cmd_add, cmd_remove, cmd_clear,
    cmd_scan, cmd_check, cmd_price, cmd_history, cmd_compare, cmd_macro,
    cmd_portfolio, cmd_alert, cmd_alert_set, cmd_help, cmd_sync,
)


def register_prefix_commands(bot_instance):
    for cmd in PREFIX_COMMANDS:
        bot_instance.add_command(cmd)
