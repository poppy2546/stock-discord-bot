import asyncio
import re

import discord

import bot.alerts as alerts
import bot.config as config
import bot.embeds as embeds
import bot.market_data as market_data
import bot.portfolio as portfolio
import bot.storage_supabase as storage


# ==================== INTERACTIVE DISCORD UI VIEWS (ACCOUNT & PORTFOLIO) ====================

class ConfirmActionView(discord.ui.View):
    """ปุ่มยืนยันก่อนทำคำสั่งล้างข้อมูล (กันมือลั่น)"""

    def __init__(self, user_id: str, on_confirm):
        super().__init__(timeout=30)
        self.user_id = str(user_id)
        self._on_confirm = on_confirm

    @discord.ui.button(label="ยืนยันล้างข้อมูล", style=discord.ButtonStyle.danger, emoji="✅")
    async def confirm_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if str(interaction.user.id) != self.user_id:
            await interaction.response.send_message("⛔ ปุ่มยืนยันนี้ไม่ใช่ของคุณ", ephemeral=True)
            return
        self.stop()
        await self._on_confirm(interaction)

    @discord.ui.button(label="ยกเลิก", style=discord.ButtonStyle.secondary, emoji="❌")
    async def cancel_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if str(interaction.user.id) != self.user_id:
            await interaction.response.send_message("⛔ ปุ่มยืนยันนี้ไม่ใช่ของคุณ", ephemeral=True)
            return
        self.stop()
        await interaction.response.edit_message(content="↩️ ยกเลิกการล้างข้อมูลแล้ว (ข้อมูลเดิมยังอยู่ครบ)", view=None)


class WatchlistView(discord.ui.View):
    def __init__(self, user_id: str = "", user_name: str = ""):
        super().__init__(timeout=None)
        self.user_id = str(user_id) if user_id else ""
        self.user_name = user_name

    @discord.ui.button(label="สแกนทันที", style=discord.ButtonStyle.success, emoji="🚀", custom_id="wl:scan")
    async def scan_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        clicker_id = str(interaction.user.id)
        symbols = storage.get_user_symbols(clicker_id)
        if not symbols:
            await interaction.followup.send(
                "⚠️ **Watchlist ของคุณยังว่างเปล่า**\nกรุณาเพิ่มหุ้นด้วยคำสั่ง `/add <ชื่อหุ้น>` เช่น `/add NVDA, AAPL` ก่อนกดสแกนนะครับ",
                ephemeral=True
            )
            return

        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_scan_embed, symbols, interaction.user.display_name, clicker_id)
        view = ScanView(clicker_id, interaction.user.display_name)
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="ล้างลิสต์ให้ว่าง", style=discord.ButtonStyle.danger, emoji="🗑️", custom_id="wl:reset")
    async def reset_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        target_uid = self.user_id or clicker_id
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message(
                f"❌ คุณไม่ใช่เจ้าของ Watchlist นี้ (เฉพาะคุณ **{self.user_name}** เท่านั้นที่สามารถกดล้างลิสต์นี้ได้ครับ)",
                ephemeral=True
            )
            return

        async def _do_clear(confirm_interaction: discord.Interaction):
            with config._file_lock:
                watchlists = storage.load_user_watchlists()
                watchlists[target_uid] = []
                storage.save_user_watchlists(watchlists)
            embed = embeds.build_watchlist_embed(self.user_name or confirm_interaction.user.display_name, [])
            await confirm_interaction.response.edit_message(
                content="🗑️ ล้าง Watchlist ส่วนตัวของคุณเป็นค่าว่างเปล่าเรียบร้อยแล้ว",
                embed=embed,
                view=WatchlistView(target_uid, self.user_name or confirm_interaction.user.display_name),
            )

        confirm_view = ConfirmActionView(target_uid, _do_clear)
        await interaction.response.send_message(
            "⚠️ **ยืนยันการล้าง Watchlist ทั้งหมด?** ข้อมูลรายชื่อหุ้นในลิสต์ส่วนตัวจะถูกลบทั้งหมด",
            view=confirm_view,
            ephemeral=True,
        )


class ScanView(discord.ui.View):
    def __init__(self, user_id: str = "", user_name: str = ""):
        super().__init__(timeout=None)
        self.user_id = str(user_id) if user_id else ""
        self.user_name = user_name

    @discord.ui.button(label="รีเฟรชสแกน", style=discord.ButtonStyle.primary, emoji="🔄", custom_id="scan:refresh")
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ ปุ่มนี้เป็นของ Watchlist ผู้ใช้อื่น กรุณาใช้ `/scan` เพื่อสแกนของคุณเอง", ephemeral=True)
            return
        await interaction.response.defer()
        symbols = storage.get_user_symbols(clicker_id)
        if not symbols:
            await interaction.followup.send(
                "⚠️ **Watchlist ของคุณยังว่างเปล่า**\nกรุณาเพิ่มหุ้นด้วยคำสั่ง `/add <ชื่อหุ้น>` ก่อนนะครับ",
                ephemeral=True
            )
            return

        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_scan_embed, symbols, interaction.user.display_name, clicker_id)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="ตรวจ Macro", style=discord.ButtonStyle.secondary, emoji="🌐", custom_id="scan:macro")
    async def macro_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_macro_embed)
        await interaction.followup.send(embed=embed, ephemeral=True)


class PortfolioAddModal(discord.ui.Modal, title="➕ บันทึก/ซื้อเพิ่มหุ้นในพอร์ต"):
    def __init__(self, user_id: str, default_ticker: str = ""):
        super().__init__()
        self.user_id = str(user_id)
        self.ticker_input = discord.ui.TextInput(
            label="ชื่อย่อหุ้น (Ticker)",
            placeholder="เช่น NVDA, GOOGL, VOO",
            default=default_ticker,
            min_length=1,
            max_length=10,
            required=True
        )
        self.shares_input = discord.ui.TextInput(
            label="จำนวนหุ้น หรือ ยอดซื้อเพิ่ม (+500B / +$15 / +0.05)",
            placeholder="ทับค่าเดิมใส่เลขปกติ | ซื้อถัวเพิ่มใส่ +500B หรือ +$15",
            min_length=1,
            max_length=25,
            required=True
        )
        self.cost_input = discord.ui.TextInput(
            label="ต้นทุนเฉลี่ย หรือ ราคาที่เคาะซื้อ USD (เว้นว่าง=ราคาตลาด)",
            placeholder="เช่น 279.84 (ถ้าซื้อเพิ่มแล้วเว้นว่าง จะใช้ราคาตลาดล่าสุด)",
            min_length=0,
            max_length=20,
            required=False
        )
        self.cat_input = discord.ui.TextInput(
            label="หมวดหมู่ (Category - ไม่บังคับ)",
            placeholder="เช่น Semiconductor, Core ETF, Big Tech",
            required=False,
            max_length=30
        )
        self.add_item(self.ticker_input)
        self.add_item(self.shares_input)
        self.add_item(self.cost_input)
        self.add_item(self.cat_input)

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            await interaction.response.send_message("⛔ คุณไม่มีสิทธิ์แก้ไขพอร์ตของผู้อื่น", ephemeral=True)
            return
        sym = config.clean_ticker(self.ticker_input.value.strip())
        if not sym:
            await interaction.response.send_message("❌ ชื่อหุ้นไม่ถูกต้อง กรุณาระบุเช่น `NVDA`, `VOO`", ephemeral=True)
            return
        raw_sh = self.shares_input.value.strip().replace(",", "").upper()
        raw_cost = (self.cost_input.value or "").strip().replace("$", "").replace(",", "")
        is_buy_more = raw_sh.startswith("+")
        val_str = raw_sh.lstrip("+").strip()

        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()

        try:
            avg_cost = float(raw_cost) if raw_cost else 0.0
            if raw_cost and not config._is_valid_number(avg_cost):
                raise ValueError("invalid_cost")
            if avg_cost <= 0:
                item = await loop.run_in_executor(config._executor, market_data.fetch_ticker_data, sym)
                if item and item.get("tech") and float(item["tech"].get("price", 0)) > 0:
                    avg_cost = float(item["tech"]["price"])
                else:
                    raise ValueError("no_price")

            p_data = portfolio.get_user_portfolio_data(self.user_id) or {}
            fx_r = float((p_data.get("portfolio_summary") or {}).get("fx_rate_thb") or 33.67)
            spend_thb = 0.0

            if val_str.endswith("THB") or val_str.endswith("B") or val_str.endswith("บาท"):
                num_s = re.sub(r"[^0-9.]", "", val_str)
                spend_thb = float(num_s)
                usd_amt = spend_thb / fx_r
                shares = usd_amt / avg_cost
                is_buy_more = True
            elif val_str.startswith("$") or val_str.endswith("USD"):
                num_s = re.sub(r"[^0-9.]", "", val_str)
                usd_amt = float(num_s)
                spend_thb = round(usd_amt * fx_r, 2)
                shares = usd_amt / avg_cost
                is_buy_more = True
            else:
                shares = float(val_str)

            if not config._is_valid_number(shares) or not config._is_valid_number(avg_cost):
                raise ValueError("invalid_num")
        except ValueError as ve:
            err_code = str(ve)
            if err_code == "invalid_cost":
                await interaction.followup.send("❌ ราคาต้นทุน/ราคาเคาะซื้อต้องเป็นตัวเลขที่มากกว่า 0 เช่น `210.50`", ephemeral=True)
            elif err_code == "no_price":
                await interaction.followup.send(f"❌ ไม่สามารถดึงราคาตลาดล่าสุดของ `{sym}` ได้ในขณะนี้ กรุณาระบุราคาต้นทุน (USD) เอง", ephemeral=True)
            else:
                await interaction.followup.send("❌ กรุณาระบุจำนวนหุ้น/ยอดซื้อเพิ่ม (เช่น `0.67`, `+500B`, `+$15`) ให้ถูกต้อง", ephemeral=True)
            return
        except Exception:
            await interaction.followup.send("❌ เกิดข้อผิดพลาดในการคำนวณข้อมูล กรุณาตรวจสอบตัวเลขแล้วลองใหม่", ephemeral=True)
            return

        cat = config._clean_category(self.cat_input.value)
        mode = "buy" if is_buy_more else "set"
        if not portfolio.add_user_portfolio_holding(self.user_id, sym, shares, avg_cost, cat, mode=mode, spend_thb=spend_thb):
            await interaction.followup.send(f"⚠️ ไม่สามารถบันทึก `{sym}` ได้ (อาจครบเพดาน {config._MAX_PORTFOLIO_HOLDINGS} หุ้นในพอร์ตแล้ว)", ephemeral=True)
            return
        embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, self.user_id, interaction.user.display_name, True)
        view = PortfolioView(self.user_id, interaction.user.display_name)
        action_txt = f"ซื้อถัวเพิ่ม `{sym}` (+{shares:.5f} หุ้น @ ${avg_cost:.2f})" if mode == "buy" else f"อัปเดต `{sym}` ({shares:g} หุ้น @ ${avg_cost:.2f})"
        await interaction.followup.send(f"✅ {action_txt} และคำนวณต้นทุนเฉลี่ยใหม่เรียบร้อย!", embed=embed, view=view, ephemeral=True)


class PortfolioRemoveModal(discord.ui.Modal, title="🗑️ ลบหุ้นออกจากพอร์ต"):
    def __init__(self, user_id: str):
        super().__init__()
        self.user_id = str(user_id)
        self.ticker_input = discord.ui.TextInput(
            label="ชื่อย่อหุ้นที่ต้องการลบ (Ticker)",
            placeholder="เช่น NVDA หรือ VOO",
            min_length=1,
            max_length=10,
            required=True
        )
        self.add_item(self.ticker_input)

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            await interaction.response.send_message("⛔ คุณไม่มีสิทธิ์แก้ไขพอร์ตของผู้อื่น", ephemeral=True)
            return
        sym = config.clean_ticker(self.ticker_input.value.strip())
        if not sym:
            await interaction.response.send_message("❌ ชื่อหุ้นไม่ถูกต้อง", ephemeral=True)
            return
        ok = portfolio.remove_user_portfolio_holding(self.user_id, sym)
        if not ok:
            await interaction.response.send_message(f"⚠️ ไม่พบหุ้น `{sym}` ในพอร์ตของคุณ", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, self.user_id, interaction.user.display_name, True)
        view = PortfolioView(self.user_id, interaction.user.display_name)
        await interaction.followup.send(f"🗑️ ลบหุ้น `{sym}` ออกจากพอร์ตแล้ว", embed=embed, view=view, ephemeral=True)


class PortfolioCashModal(discord.ui.Modal, title="💵 ตั้งค่า/เติมเงินสดในพอร์ต (THB)"):
    def __init__(self, user_id: str, current_cash: float = 0.0):
        super().__init__()
        self.user_id = str(user_id)
        self.cash_input = discord.ui.TextInput(
            label="ยอดเงินสด THB (ตั้งใหม่ หรือ +เติม / -ถอน)",
            placeholder="เช่น 5000 (ตั้งยอด), +2000 (เติมเพิ่ม), -500 (ถอน)",
            default=f"{current_cash:.2f}" if current_cash > 0 else "",
            min_length=1,
            max_length=20,
            required=True
        )
        self.add_item(self.cash_input)

    async def on_submit(self, interaction: discord.Interaction):
        if str(interaction.user.id) != self.user_id:
            await interaction.response.send_message("⛔ คุณไม่มีสิทธิ์แก้ไขพอร์ตของผู้อื่น", ephemeral=True)
            return
        raw = self.cash_input.value.strip().replace(",", "").replace("฿", "").upper().replace("THB", "").replace("B", "").strip()
        mode = "set"
        if raw.startswith("+"):
            mode = "add"
            raw = raw[1:].strip()
        elif raw.startswith("-"):
            mode = "sub"
            raw = raw[1:].strip()
        try:
            amt = float(raw)
        except ValueError:
            await interaction.response.send_message("❌ กรุณาระบุตัวเลขที่ถูกต้อง เช่น `5000`, `+2000`, หรือ `-500`", ephemeral=True)
            return
        ok, new_cash = portfolio.set_user_portfolio_cash(self.user_id, amt, mode=mode)
        if not ok:
            await interaction.response.send_message("❌ ยอดเงินสดไม่ถูกต้อง (ต้องเป็นตัวเลขที่ไม่ติดลบ)", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, self.user_id, interaction.user.display_name, False)
        view = PortfolioView(self.user_id, interaction.user.display_name)
        label = {"set": "ตั้งยอดเงินสดใหม่", "add": f"เติมเงินสด +{amt:,.2f} THB", "sub": f"หัก/ถอนเงินสด -{amt:,.2f} THB"}[mode]
        await interaction.followup.send(f"💵 {label} เรียบร้อย! เงินสดคงเหลือ: **{new_cash:,.2f} THB**", embed=embed, view=view, ephemeral=True)


class PortfolioView(discord.ui.View):
    def __init__(self, user_id: str = "", user_name: str = ""):
        super().__init__(timeout=None)
        self.user_id = str(user_id) if user_id else ""
        self.user_name = user_name

    @discord.ui.button(label="รีเฟรชราคา", style=discord.ButtonStyle.primary, emoji="🔄", custom_id="port:refresh")
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ ปุ่มนี้เป็นของพอร์ตผู้ใช้อื่น กรุณาใช้คำสั่ง `/portfolio` เพื่อดูพอร์ตของคุณ", ephemeral=True)
            return
        target_uid = self.user_id or clicker_id
        await interaction.response.defer()
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, portfolio.build_portfolio_embed, target_uid, self.user_name or interaction.user.display_name, True)
        await interaction.edit_original_response(embed=embed, view=PortfolioView(target_uid, interaction.user.display_name))

    @discord.ui.button(label="เพิ่ม/แก้หุ้น", style=discord.ButtonStyle.secondary, emoji="➕", custom_id="port:add")
    async def add_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ กรุณาใช้คำสั่ง `/portfolio` เพื่อจัดการพอร์ตของคุณเอง", ephemeral=True)
            return
        await interaction.response.send_modal(PortfolioAddModal(self.user_id or clicker_id))

    @discord.ui.button(label="ลบหุ้น", style=discord.ButtonStyle.secondary, emoji="🗑️", custom_id="port:remove")
    async def remove_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ กรุณาใช้คำสั่ง `/portfolio` เพื่อจัดการพอร์ตของคุณเอง", ephemeral=True)
            return
        await interaction.response.send_modal(PortfolioRemoveModal(self.user_id or clicker_id))

    @discord.ui.button(label="เงินสด", style=discord.ButtonStyle.secondary, emoji="💵", custom_id="port:cash")
    async def cash_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ กรุณาใช้คำสั่ง `/portfolio` เพื่อจัดการพอร์ตของคุณเอง", ephemeral=True)
            return
        target_uid = self.user_id or clicker_id
        p_data = portfolio.get_user_portfolio_data(target_uid) or {}
        curr_cash = float((p_data.get("portfolio_summary") or {}).get("cash_thb") or 0.0)
        await interaction.response.send_modal(PortfolioCashModal(target_uid, curr_cash))

    @discord.ui.button(label="สแกนหุ้นในพอร์ต", style=discord.ButtonStyle.success, emoji="📊", custom_id="port:scan")
    async def scan_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ กรุณาใช้คำสั่ง `/portfolio` เพื่อสแกนพอร์ตของคุณเอง", ephemeral=True)
            return
        target_uid = self.user_id or clicker_id
        await interaction.response.defer(ephemeral=True)
        try:
            p_data = portfolio.get_user_portfolio_data(target_uid)
            symbols = list(p_data.get("holdings", {}).keys()) if p_data else []
            if not symbols:
                await interaction.followup.send("⚠️ ไม่พบรายชื่อหุ้นในพอร์ตโฟลิโอของคุณ กรุณากดปุ่ม `[➕ เพิ่ม/แก้หุ้น]` ก่อน", ephemeral=True)
                return
            loop = asyncio.get_running_loop()
            embed = await loop.run_in_executor(config._executor, embeds.build_scan_embed, symbols, f"Portfolio ({interaction.user.display_name})", target_uid)
            await interaction.followup.send(embed=embed, ephemeral=True)
        except Exception as e:
            print(f"Error in scan_btn: {type(e).__name__}: {e}", flush=True)
            await interaction.followup.send("❌ เกิดข้อผิดพลาดในการสแกนหุ้น กรุณาลองใหม่อีกครั้ง", ephemeral=True)


class AlertsView(discord.ui.View):
    def __init__(self, user_id: str = "", user_name: str = ""):
        super().__init__(timeout=None)
        self.user_id = str(user_id) if user_id else ""
        self.user_name = user_name

    @discord.ui.button(label="รีเฟรชรายการ", style=discord.ButtonStyle.secondary, emoji="🔄", custom_id="alerts:refresh")
    async def refresh_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ ปุ่มนี้เป็นรายการแจ้งเตือนของผู้ใช้อื่น กรุณาใช้ `/alert_list` เพื่อดูของคุณ", ephemeral=True)
            return
        target_uid = self.user_id or clicker_id
        embed = alerts.build_alerts_embed(self.user_name or interaction.user.display_name, target_uid)
        await interaction.response.edit_message(embed=embed, view=self)

    @discord.ui.button(label="ล้างการแจ้งเตือนทั้งหมด", style=discord.ButtonStyle.danger, emoji="🗑️", custom_id="alerts:clear")
    async def clear_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        clicker_id = str(interaction.user.id)
        if self.user_id and clicker_id != self.user_id:
            await interaction.response.send_message("⛔ คุณไม่สามารถล้างรายการแจ้งเตือนของผู้ใช้อื่นได้ครับ", ephemeral=True)
            return
        target_uid = self.user_id or clicker_id

        async def _do_clear(confirm_interaction: discord.Interaction):
            with config._file_lock:
                all_alerts = alerts.load_user_alerts()
                all_alerts[target_uid] = []
                alerts.save_user_alerts(all_alerts)
            embed = alerts.build_alerts_embed(self.user_name or confirm_interaction.user.display_name, target_uid)
            await confirm_interaction.response.edit_message(
                content="🗑️ ล้างรายการแจ้งเตือนทั้งหมดเรียบร้อยแล้ว",
                embed=embed,
                view=AlertsView(target_uid, self.user_name or confirm_interaction.user.display_name),
            )

        confirm_view = ConfirmActionView(target_uid, _do_clear)
        await interaction.response.send_message(
            "⚠️ **ยืนยันการล้างแจ้งเตือนราคาทั้งหมด?** รายการแจ้งเตือนที่ตั้งไว้ทั้งหมดจะถูกลบ",
            view=confirm_view,
            ephemeral=True,
        )
