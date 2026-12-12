import bot.config as _config  # noqa: F401 - initializes env, stdio/logs, certifi CA, .env, yfinance

import asyncio, datetime, hashlib, json, math, os, re, shutil, sys, tempfile, threading, time, types, warnings
import urllib, urllib.error, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor

from aiohttp import web
import discord
from discord import app_commands
from discord.ext import commands, tasks
import yfinance as yf

from scan_stocks import (
    MACRO_TICKERS, SEMI_TICKERS, TRUE_SEMI_CAP, _parse_iso_ts,
    analyze_fundamentals_and_valuation, analyze_macro, apply_relative_strength,
    calculate_technical, classify_macro_regime, compute_entry_zone,
    compute_position_size, decide_action, get_session,
)
from bot.config import (
    BOT_START_TIME, BOT_TOKEN, DATA_DIR, DISCORD_OWNER_ID, ETF_SYMBOLS,
    MY_GUILD_ID, POPULAR_TICKERS, POPULAR_TICKERS_SET, PORTFOLIO_FILE,
    SECTOR_MAP, TICKER_ALIASES, USER_ALERT_FILE, USER_PORTFOLIO_FILE,
    USER_WATCHLIST_FILE, _MAX_PORTFOLIO_HOLDINGS, _MAX_WATCHLIST_SIZE,
    _RE_CLASS_SHARE, _RE_LEADING_SIGNS, _RE_PREFIX_TYPO, _RE_VALID_TICKER,
    _WAS_STARTED_AS_PYTHONW, _clean_category, _executor, _fetch_executor,
    _file_lock, _guild_id_env, _is_valid_number, _load_env, _owner_id_env,
    _resolve_data_path, _supabase_sync_lock, clean_ticker,
    get_process_memory_mb, make_progress_bar,
)
import bot.storage_supabase as _storage
from bot.storage_supabase import (
    _RE_SQL_IDENT, _SUPABASE_IGNORED_UIDS, _SUPABASE_SYNC_DEBOUNCE_SEC,
    _compute_user_payload_hash, _flush_supabase_sync, _is_valid_supabase_config,
    _read_json_cached, _run_debounced_supabase_sync, _schedule_supabase_sync,
    _supabase_upsert_all_users, _toggle_watchlist_ticker, _write_json_cached,
    _write_json_local_only, get_user_symbols, load_user_watchlists,
    restore_user_data_from_supabase, save_user_watchlists,
)
import bot.market_data as _market_data
from bot.market_data import (
    _evict_oldest, analyze_all_around_fundamentals, evaluate_stock,
    fetch_ticker_data, get_cached_macro, get_cached_price,
    is_valid_ticker, trim_memory,
)
import bot.portfolio as _portfolio
from bot.portfolio import (
    _compute_user_semi_exposure, _is_admin_or_owner, add_user_portfolio_holding,
    build_portfolio_embed, clear_user_portfolio, get_user_portfolio_data,
    is_portfolio_owner, load_portfolio_data, load_user_portfolios,
    remove_user_portfolio_holding, save_user_portfolios, set_user_portfolio_cash,
)
import bot.alerts as _alerts
from bot.alerts import (
    add_user_alert, add_user_alerts_batch, build_alerts_embed,
    detect_emergency_signals, get_us_market_state, load_user_alerts,
    parse_alert_pairs, remove_user_alert, save_user_alerts,
)
import bot.embeds as _embeds
from bot.embeds import (
    _PERIOD_ROW_MAP, build_check_embed, build_compare_embed, build_help_embed,
    build_history_embed, build_macro_embed, build_playbook_embed,
    build_price_embed, build_scan_embed, build_status_embed, build_watchlist_embed,
)
import bot.views as _views
from bot.views import (
    AlertsView, CheckView, ConfirmActionView, HistoryView, PortfolioAddModal,
    PortfolioCashModal, PortfolioRemoveModal, PortfolioView, PriceView,
    QuickAlertModal, ScanView, StatusView, WatchlistView,
    _resolve_ticker_from_interaction,
)
import bot.commands_slash as _commands_slash
from bot.commands_slash import (
    _add_tickers_for_user, _remove_tickers_for_user, alert_autocomplete,
    period_autocomplete, portfolio_autocomplete, slash_add, slash_alert_list,
    slash_alert_remove, slash_alert_set, slash_bot_status, slash_check,
    slash_clear_watchlist, slash_compare, slash_help, slash_history,
    slash_macro, slash_playbook, slash_port_add, slash_port_cash,
    slash_port_clear, slash_port_remove, slash_portfolio, slash_price,
    slash_remove, slash_reset_watchlist, slash_restart, slash_scan,
    slash_watchlist, ticker_autocomplete, watchlist_autocomplete,
)
import bot.commands_prefix as _commands_prefix
from bot.commands_prefix import (
    cmd_add, cmd_alert, cmd_alert_set, cmd_check, cmd_clear, cmd_compare, cmd_help,
    cmd_history, cmd_macro, cmd_playbook, cmd_portfolio, cmd_price,
    cmd_remove, cmd_restart, cmd_scan, cmd_status, cmd_sync, cmd_wl,
)

# ==================== LIFECYCLE, WATCHDOG & HEALTH SERVER ====================

_restart_in_progress = False
_health_runner = None


async def perform_graceful_restart(reason: str):
    global _restart_in_progress, _health_runner
    if _restart_in_progress:
        return
    _restart_in_progress = True
    print(f"\n🔄 [AUTO-RESTART TRIGGERED] Reason: {reason}", flush=True)

    # 1. Flush pending cloud sync before exit so recent user edits aren't lost
    if _storage._SUPABASE_ENABLED:
        try:
            loop = asyncio.get_running_loop()
            await asyncio.wait_for(loop.run_in_executor(_config._executor, _storage._flush_supabase_sync), timeout=5.0)
        except Exception:
            pass

    # 2. Clean up HTTP health server to free port 8080 immediately
    if _health_runner:
        try:
            await _health_runner.cleanup()
        except Exception:
            pass

    # 3. Close Discord connection
    try:
        await bot.close()
    except Exception:
        pass

    await asyncio.sleep(2.0)

    # In Docker/Koyeb/Railway or under supervisor, exiting cleanly allows host to restart with 0 MB
    if os.environ.get("RUNNING_UNDER_SUPERVISOR") == "1" or os.name != 'nt':
        print("🔄 [RECYCLE] Clean process exit: container/supervisor will restart fresh...", flush=True)
        os._exit(0)

    script_path = os.path.abspath(__file__)
    working_dir = os.path.dirname(script_path)

    # Windows standalone fallback
    python_exe = sys.executable
    is_pythonw = _config._WAS_STARTED_AS_PYTHONW or ("pythonw" in os.path.basename(sys.executable).lower())
    target_bin = "pythonw.exe" if is_pythonw else "python.exe"

    candidates = [
        os.path.join(working_dir, ".venv", "Scripts", target_bin),
        os.path.join(sys.prefix, "Scripts", target_bin),
        os.path.join(working_dir, ".venv", "Scripts", "pythonw.exe"),
        os.path.join(working_dir, ".venv", "Scripts", "python.exe"),
        os.path.join(sys.prefix, "Scripts", "python.exe"),
        sys.executable,
    ]
    for c in candidates:
        if os.path.exists(c):
            python_exe = c
            break

    import subprocess
    DETACHED_PROCESS = 0x00000008
    CREATE_NEW_PROCESS_GROUP = 0x00000200
    subprocess.Popen(
        [python_exe, script_path],
        cwd=working_dir,
        creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        close_fds=True,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os._exit(0)


async def start_health_check_server():
    global _health_runner
    try:
        port = int(os.getenv("PORT", 8080))
        if not (1 <= port <= 65535):
            port = 8080
    except (TypeError, ValueError):
        port = 8080

    async def handle_ping(request):
        return web.Response(
            text="Bot is running OK",
            content_type="text/plain",
            headers={
                "Connection": "close",
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "no-store",
            }
        )

    app = web.Application(client_max_size=65536)
    app.router.add_get("/", handle_ping)
    app.router.add_get("/health", handle_ping)
    app.router.add_head("/", handle_ping)

    try:
        runner = web.AppRunner(app)
        await runner.setup()
        _health_runner = runner
        site = web.TCPSite(runner, "0.0.0.0", port)
        await site.start()
        print(f"🌐 Health check HTTP server listening on port {port}")
    except Exception as e:
        print(f"Health check server note: {e}")


# ==================== BOT CLIENT & SETUP ====================

class StockAdvisorBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.none()
        intents.guilds = True
        intents.guild_messages = True
        intents.dm_messages = True
        intents.message_content = True
        super().__init__(
            command_prefix=("!", "/"),
            intents=intents,
            help_command=None,
            max_messages=None,
            chunk_guilds_at_startup=False,
            member_cache_flags=discord.MemberCacheFlags.none()
        )

    async def setup_hook(self):
        # ลงทะเบียน Persistent Views ทั้งหมด เพื่อให้ปุ่มกดในแชททำงานได้ตลอดแม้บอทเพิ่งรีสตาร์ตหรืออัปเดต
        for persistent_view in (
            _views.WatchlistView(),
            _views.ScanView(),
            _views.PortfolioView(),
            _views.AlertsView(),
            _views.CheckView(),
            _views.PriceView(),
            _views.HistoryView(),
            _views.StatusView(),
        ):
            self.add_view(persistent_view)

        # ป้องกันปัญหาคำสั่งซ้อนกัน (Duplicate Slash Commands)
        # หากใช้ copy_global_to ไปยัง Guild พร้อมกับ sync() แบบ Global
        # Discord จะแสดงผลคำสั่งซ้ำกัน 2 ชุดในเซิร์ฟเวอร์
        # เคลียร์ Guild commands ให้เป็น 0 และซิงค์เฉพาะ Global commands ชุดเดียว
        if _config.MY_GUILD_ID:
            try:
                guild_obj = discord.Object(id=_config.MY_GUILD_ID)
                self.tree.clear_commands(guild=guild_obj)
                await self.tree.sync(guild=guild_obj)
                print(f"🧹 ล้าง Guild Commands ในเซิร์ฟเวอร์ {_config.MY_GUILD_ID} เรียบร้อย (ป้องกันเมนูซ้ำ)", flush=True)
            except Exception as e:
                print(f"⚠️ Note on clearing guild commands: {e}", flush=True)

        synced_global = await self.tree.sync()
        print(f"✅ ซิงค์ Global Slash Commands สำเร็จ ({len(synced_global)} คำสั่ง, ปราศจากคำสั่งซ้ำ)", flush=True)


bot = StockAdvisorBot()
_config.register_bot(bot)
_config.register_restart_handler(perform_graceful_restart)
_commands_slash.register_slash_commands(bot)
_commands_prefix.register_prefix_commands(bot)


async def _tree_interaction_check(interaction: discord.Interaction) -> bool:
    if interaction.guild_id is None:
        return True
    if _config.MY_GUILD_ID and interaction.guild_id != _config.MY_GUILD_ID:
        if not interaction.response.is_done():
            try:
                await interaction.response.send_message("⛔ บอทนี้จำกัดการใช้งานเฉพาะเซิร์ฟเวอร์ที่ได้รับอนุญาตเท่านั้น", ephemeral=True)
            except Exception:
                pass
        return False
    return True


bot.tree.interaction_check = _tree_interaction_check


@bot.tree.error
async def on_app_command_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
    if isinstance(error, app_commands.CheckFailure):
        return
    if isinstance(error, app_commands.CommandOnCooldown):
        msg = f"⏳ กรุณารออีก {error.retry_after:.1f} วินาทีก่อนใช้คำสั่งนี้อีกครั้ง"
    else:
        cmd_name = interaction.command.name if interaction.command else "unknown"
        print(f"❌ [Slash Error] /{cmd_name}: {type(error).__name__}: {error}", flush=True)
        msg = "❌ เกิดข้อผิดพลาดในการประมวลผลคำสั่ง กรุณาลองใหม่อีกครั้งในอีกสักครู่"
    try:
        if not interaction.response.is_done():
            await interaction.response.send_message(msg, ephemeral=True)
        else:
            await interaction.followup.send(msg, ephemeral=True)
    except Exception:
        pass


@bot.event
async def on_command_error(ctx, error):
    if isinstance(error, (commands.CommandNotFound, commands.CheckFailure)):
        return
    if isinstance(error, commands.MissingRequiredArgument):
        cmd_name = ctx.command.name if ctx.command else ""
        await ctx.send(f"⚠️ ระบุข้อมูลไม่ครบสำหรับ `!{cmd_name}` (ขาด `{error.param.name}`) — ดูวิธีใช้ได้ที่ `!help`")
        return
    if isinstance(error, commands.BadArgument):
        await ctx.send("⚠️ รูปแบบพารามิเตอร์ไม่ถูกต้อง กรุณาตรวจสอบตัวเลขหรือชื่อหุ้นแล้วลองใหม่")
        return
    cmd_name = ctx.command.name if ctx.command else "unknown"
    print(f"❌ [Prefix Error] !{cmd_name}: {type(error).__name__}: {error}", flush=True)
    await ctx.send("❌ เกิดข้อผิดพลาดในการประมวลผลคำสั่ง กรุณาลองใหม่อีกครั้ง")


# ==================== BACKGROUND TASKS ====================

_emergency_notified_by_day: dict[str, set[str]] = {}


def _extract_price_and_change(data: dict) -> dict | None:
    if not data:
        return None
    hist = data.get("hist")
    if hist is not None and len(hist) >= 2 and "Close" in hist:
        closes = hist["Close"].dropna()
        if len(closes) >= 2:
            curr = float(closes.iloc[-1])
            prev = float(closes.iloc[-2])
            try:
                bar_date = closes.index[-1].strftime("%Y-%m-%d")
            except Exception:
                bar_date = None
            if curr > 0 and prev > 0:
                return {"price": curr, "change_pct": ((curr - prev) / prev) * 100.0, "bar_date": bar_date}
    tech = data.get("tech") or {}
    curr = float(tech.get("price") or 0)
    if curr > 0:
        return {"price": curr, "change_pct": 0.0, "bar_date": None}
    return None


@tasks.loop(minutes=3)
async def check_price_alerts_task():
    try:
        alerts = _alerts.load_user_alerts()
        user_portfolios = _portfolio.load_user_portfolios() or {}
        owner_id = str(_config.DISCORD_OWNER_ID) if _config.DISCORD_OWNER_ID else ""
        if owner_id and owner_id not in user_portfolios:
            owner_port = _portfolio.load_portfolio_data()
            if owner_port and owner_port.get("holdings"):
                user_portfolios[owner_id] = owner_port

        all_symbols = set()
        for uid, u_alerts in alerts.items():
            for a in u_alerts:
                if not a.get('triggered', False) and a.get('symbol'):
                    all_symbols.add(a.get('symbol'))
        for uid, pdata in user_portfolios.items():
            if uid in _storage._SUPABASE_IGNORED_UIDS:
                continue
            for sym in (pdata.get("holdings") or {}).keys():
                if sym:
                    all_symbols.add(sym)

        if not all_symbols:
            return
        all_symbols.add("^VIX")

        loop = asyncio.get_running_loop()

        def _fetch_all(sym_list):
            items = list(_config._fetch_executor.map(_market_data.fetch_ticker_data, sym_list))
            return {s: it for s, it in zip(sym_list, items) if it}

        fetched_dict = await loop.run_in_executor(_config._executor, _fetch_all, list(all_symbols))

        triggered_hits = []
        for uid, u_alerts in alerts.items():
            for a in u_alerts:
                if a.get('triggered', False):
                    continue
                sym = a.get('symbol')
                data = fetched_dict.get(sym)
                if not data or not data.get('tech'):
                    continue
                curr_price = float(data['tech'].get('price', 0))
                if curr_price <= 0:
                    continue
                target = float(a.get('target_price', 0))
                cond = a.get('condition', 'gte')

                is_hit = (curr_price >= target) if cond == 'gte' else (curr_price <= target)
                if is_hit:
                    triggered_hits.append((str(uid), a.get('id'), sym, target, curr_price, cond, a.get('channel_id')))

        if triggered_hits:
            to_notify = []
            with _config._file_lock:
                latest_alerts = _alerts.load_user_alerts()
                for uid, aid, sym, target, curr_price, cond, chan_id in triggered_hits:
                    for item in latest_alerts.get(uid, []):
                        if not item.get('triggered', False) and item.get('id') == aid and item.get('symbol') == sym:
                            item['triggered'] = True
                            to_notify.append((uid, sym, target, curr_price, cond, chan_id))
                            break
                if to_notify:
                    _alerts.save_user_alerts(latest_alerts)

            for uid, sym, target, curr_price, cond, channel_id in to_notify:
                try:
                    channel = bot.get_channel(channel_id) if channel_id else None
                    if channel is None and channel_id:
                        try:
                            fetched_ch = await bot.fetch_channel(int(channel_id))
                            # ส่งกลับช่องเดิมเฉพาะกรณีเป็น TextChannel ในกิลด์ที่อนุญาต (ห้ามรั่ว DM ไปห้องรวม)
                            if isinstance(fetched_ch, discord.TextChannel) and (not _config.MY_GUILD_ID or fetched_ch.guild.id == _config.MY_GUILD_ID):
                                channel = fetched_ch
                        except Exception:
                            channel = None

                    embed = discord.Embed(
                        title=f"🚨 แจ้งเตือนราคาหุ้นแตะเป้าหมาย: {sym}",
                        description=f"<@{uid}> หุ้น **{sym}** แตะราคาเป้าหมายที่คุณตั้งไว้แล้วครับ!",
                        color=0x2ECC71 if cond == 'gte' else 0xE74C3C
                    )
                    embed.add_field(name="🎯 ราคาเป้าหมาย", value=f"**${target:.2f}**", inline=True)
                    embed.add_field(name="💲 ราคาล่าสุด", value=f"**${curr_price:.2f}**", inline=True)
                    cond_text = "ขึ้นแตะหรือทะลุเป้า" if cond == 'gte' else "ย่อลงแตะหรือต่ำกว่าเป้า"
                    embed.add_field(name="📌 เงื่อนไข", value=f"{cond_text}", inline=True)
                    embed.set_footer(text="ระบบปิดการแจ้งเตือนรายการนี้แล้ว (เพื่อป้องกันการแจ้งซ้ำ) คุณสามารถตั้งใหม่ได้ตลอดเวลา")

                    sent_dm = False
                    try:
                        user = await bot.fetch_user(int(uid))
                        if user:
                            await user.send(content=f"<@{uid}> 🔔 **แจ้งเตือนราคาหุ้นแตะเป้าหมาย!**", embed=embed)
                            sent_dm = True
                    except Exception as dm_err:
                        print(f"Could not send DM to {uid}: {dm_err}")

                    if not sent_dm and isinstance(channel, discord.TextChannel):
                        await channel.send(content=f"<@{uid}> 🔔 **แจ้งเตือนราคาหุ้นแตะเป้าหมาย!**", embed=embed)
                except Exception as ex:
                    print(f"Error sending alert notification for {sym} to {uid}: {ex}")

        # Emergency Detector: only during US regular trading hours + fresh trading-day bar + persistent dedup (survives restarts)
        market_open, ny_date = _alerts.get_us_market_state()
        if market_open:
            if ny_date not in _emergency_notified_by_day:
                _emergency_notified_by_day.clear()
                _emergency_notified_by_day[ny_date] = set()
            notified_today = _emergency_notified_by_day[ny_date]
            vix_info = _extract_price_and_change(fetched_dict.get("^VIX"))

            persisted_updates: dict[str, list[str]] = {}
            for uid, pdata in user_portfolios.items():
                uid_str = str(uid)
                if uid_str in _storage._SUPABASE_IGNORED_UIDS or not uid_str.isdigit():
                    continue
                holdings = pdata.get("holdings") or {}
                user_changes = {}
                for sym in holdings.keys():
                    info = _extract_price_and_change(fetched_dict.get(sym))
                    if info:
                        user_changes[sym] = info
                emergencies = _alerts.detect_emergency_signals(
                    user_changes, vix_info=vix_info, expected_bar_date=ny_date
                )
                persisted_set = set((pdata.get("emergency_sent") or {}).get(ny_date, []))
                fresh = []
                for sig in emergencies:
                    sig_tag = f"{sig['kind']}:{sig['symbol']}"
                    dedup_key = f"{uid_str}:{sig_tag}"
                    if dedup_key not in notified_today and sig_tag not in persisted_set:
                        notified_today.add(dedup_key)
                        persisted_set.add(sig_tag)
                        fresh.append(sig)
                if fresh:
                    persisted_updates[uid_str] = sorted(persisted_set)
                    lines = []
                    for sig in fresh:
                        if sig["kind"] == "VIX_PANIC":
                            lines.append(f"• **^VIX** พุ่งแตะ **{sig['price']:.2f}** (`{sig['change_pct']:+.2f}%`) — ตลาดผันผวนสูง")
                        elif sig["kind"] == "FLASH_DROP":
                            lines.append(f"• **{sig['symbol']}** ร่วงแรง **{sig['change_pct']:+.2f}%** (ล่าสุด `${sig['price']:.2f}`)")
                        else:
                            lines.append(f"• **{sig['symbol']}** พุ่งแรง **{sig['change_pct']:+.2f}%** (ล่าสุด `${sig['price']:.2f}`)")
                    em_embed = discord.Embed(
                        title="🚨 แจ้งเตือนฉุกเฉิน (Emergency Market Move)",
                        description="\n".join(lines),
                        color=0xE74C3C,
                    )
                    em_embed.set_footer(text=f"ตรวจจับเฉพาะช่วงตลาดสหรัฐฯ เปิด ({ny_date}) • แจ้งสูงสุด 1 ครั้ง/วัน/เหตุการณ์")
                    try:
                        user = await bot.fetch_user(int(uid_str))
                        if user:
                            await user.send(content=f"<@{uid_str}> 🚨 **ตรวจพบความเคลื่อนไหวฉุกเฉินในพอร์ต!**", embed=em_embed)
                    except Exception as em_err:
                        print(f"Could not send emergency DM to {uid_str}: {em_err}")

            if persisted_updates:
                with _config._file_lock:
                    latest_ports = _portfolio.load_user_portfolios() or {}
                    for uid_str, tags in persisted_updates.items():
                        entry = latest_ports.get(uid_str) or user_portfolios.get(uid_str) or {}
                        em_map = dict(entry.get("emergency_sent") or {})
                        em_map[ny_date] = sorted(set(em_map.get(ny_date, [])) | set(tags))
                        # Keep only the latest 3 trading days to keep payload tiny
                        for old_day in sorted(em_map.keys())[:-3]:
                            em_map.pop(old_day, None)
                        entry["emergency_sent"] = em_map
                        latest_ports[uid_str] = entry
                    _portfolio.save_user_portfolios(latest_ports)

        _market_data.trim_memory()
    except Exception as e:
        print(f"Error in check_price_alerts_task: {e}")


@check_price_alerts_task.before_loop
async def before_check_price_alerts_task():
    await bot.wait_until_ready()


_high_latency_count = 0


@tasks.loop(minutes=2)
async def auto_health_watchdog_task():
    global _high_latency_count
    try:
        _market_data.trim_memory()

        now = time.time()
        with _market_data._ticker_cache_lock:
            expired = [k for k, v in _market_data._ticker_cache.items() if now - v.get('timestamp', 0) > 180]
            for k in expired:
                _market_data._ticker_cache.pop(k, None)
            expired_fund = [k for k, v in _market_data._fund_cache.items() if now - v.get('timestamp', 0) > 1800]
            for k in expired_fund:
                _market_data._fund_cache.pop(k, None)

        # 1. Check Container Memory Safety (> 205 MB on 256 MB instances prevents OOM Kill)
        mem_mb = _config.get_process_memory_mb()
        # Default ceiling is 205MB on Linux/container, 320MB on local Windows
        mem_limit = 205.0 if os.name != 'nt' or os.path.exists("/proc/self/status") else 320.0
        if mem_mb > mem_limit:
            await perform_graceful_restart(f"หน่วยความจำใกล้เต็มขีดจำกัด ({mem_mb:.1f} MB > {mem_limit:.0f} MB)")
            return

        # 2. Check 6-Hour Scheduled Recycle
        uptime_sec = now - _config.BOT_START_TIME
        if uptime_sec >= 6 * 3600:
            await perform_graceful_restart(f"ครบกำหนดรอบ 6 ชั่วโมง (Uptime: {uptime_sec/3600:.1f} ชม.)")
            return

        # 3. Check Latency / Heartbeat Sluggishness (> 3.0s consecutively 3 times)
        lat = bot.latency
        if lat is not None and not math.isnan(lat) and lat > 3.0:
            _high_latency_count += 1
            if _high_latency_count >= 3:
                await perform_graceful_restart(f"การตอบสนองหน่วงสะสม (Ping {lat*1000:.0f}ms ต่อเนื่อง)")
                return
        else:
            _high_latency_count = 0

    except Exception as e:
        print(f"Watchdog check note: {e}", flush=True)


@auto_health_watchdog_task.before_loop
async def before_auto_health_watchdog_task():
    await bot.wait_until_ready()


@bot.check
async def globally_block_unauthorized_guilds(ctx):
    if ctx.guild is None:
        return True
    if _config.MY_GUILD_ID and ctx.guild.id != _config.MY_GUILD_ID:
        return False
    return True


_data_restore_done = False


@bot.event
async def on_ready():
    global _data_restore_done
    print(f"🤖 บอทออนไลน์แล้วในชื่อ: {bot.user} (ID: {bot.user.id})")
    if not _data_restore_done and _storage._SUPABASE_ENABLED:
        _data_restore_done = True
        loop = asyncio.get_running_loop()
        if not await loop.run_in_executor(_config._executor, _storage.restore_user_data_from_supabase):
            await loop.run_in_executor(_config._executor, _storage._supabase_upsert_all_users)
    if not check_price_alerts_task.is_running():
        try:
            check_price_alerts_task.start()
            print("🔔 ระบบ Background Task ตรวจสอบราคาหุ้น (Price Alert) เริ่มทำงานแล้ว")
        except Exception as e:
            print(f"Note on starting alerts task: {e}")
    if not auto_health_watchdog_task.is_running():
        try:
            auto_health_watchdog_task.start()
            print("🛡️ ระบบ Watchdog รีสตาร์ตอัตโนมัติ (ทุก 6 ชม. / เมื่อเริ่มหน่วง) เริ่มทำงานแล้ว")
        except Exception as e:
            print(f"Note on starting watchdog task: {e}")
    await bot.change_presence(
        activity=discord.Activity(
            type=discord.ActivityType.watching,
            name="US Stocks 📈 • /help"
        )
    )


async def main():
    # 1. Start HTTP health check server immediately so Render probes succeed in 0.1s
    await start_health_check_server()
    # 2. Run Discord Bot with retry + full error logging (avoids crash-loop restarts on cloud)
    import traceback
    attempt = 0
    while True:
        attempt += 1
        try:
            print(f"🔌 Connecting to Discord (attempt {attempt})...", flush=True)
            await bot.start(_config.BOT_TOKEN)
            break
        except Exception as e:
            print(f"❌ Discord connection failed: {type(e).__name__}: {e}", flush=True)
            traceback.print_exc()
            try:
                await bot.close()
            except Exception:
                pass
            await asyncio.sleep(min(60 * attempt, 600))
            bot.clear()


# ==================== LIVE COMPATIBILITY FACADE ====================

_FORWARD_ATTRS = {
    **{k: _config for k in (
        "BOT_TOKEN", "MY_GUILD_ID", "DISCORD_OWNER_ID", "DATA_DIR",
        "USER_WATCHLIST_FILE", "USER_ALERT_FILE", "USER_PORTFOLIO_FILE", "PORTFOLIO_FILE",
        "_file_lock", "_supabase_sync_lock", "_executor", "_fetch_executor",
        "BOT_START_TIME", "_MAX_PORTFOLIO_HOLDINGS", "_MAX_WATCHLIST_SIZE",
    )},
    **{k: _storage for k in (
        "SUPABASE_URL", "SUPABASE_KEY", "SUPABASE_TABLE", "_SUPABASE_ENABLED",
        "_SUPABASE_IGNORED_UIDS", "_SUPABASE_SYNC_DEBOUNCE_SEC", "_supabase_state_lock",
        "_supabase_last_synced_hash", "_supabase_sync_timer", "_supabase_sync_dirty",
        "_supabase_write_seq", "USER_DATA_FILES", "_suppress_cloud_sync", "_json_mem_cache",
    )},
    **{k: _market_data for k in (
        "_macro_cache", "_macro_lock", "_ticker_cache", "_ticker_cache_lock",
        "_fund_cache", "_MAX_TICKER_CACHE", "_MAX_FUND_CACHE",
    )},
    "is_portfolio_owner": _portfolio,
    "_is_admin_or_owner": _portfolio,
}

for _attr_name, _owner_mod in _FORWARD_ATTRS.items():
    globals()[_attr_name] = getattr(_owner_mod, _attr_name)


class _CompatModule(types.ModuleType):
    def __getattribute__(self, name: str):
        if name in _FORWARD_ATTRS:
            return getattr(_FORWARD_ATTRS[name], name)
        return super().__getattribute__(name)

    def __setattr__(self, name: str, value):
        if name in _FORWARD_ATTRS:
            setattr(_FORWARD_ATTRS[name], name, value)
        super().__setattr__(name, value)


sys.modules[__name__].__class__ = _CompatModule

if __name__ == "__main__":
    asyncio.run(main())
