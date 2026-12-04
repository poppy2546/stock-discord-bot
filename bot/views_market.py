import asyncio

import discord

import bot.alerts as alerts
import bot.config as config
import bot.embeds as embeds
import bot.market_data as market_data
import bot.portfolio as portfolio
import bot.storage_supabase as storage


# ==================== INTERACTIVE DISCORD UI VIEWS (MARKET & STATUS) ====================

def _resolve_ticker_from_interaction(self_ticker: str, interaction: discord.Interaction) -> str:
    """ดึงชื่อหุ้นจาก View หรือจากหัวข้อ Embed (กรณีปุ่มถูกกดหลังจากบอทเพิ่งรีสตาร์ต/อัปเดต)"""
    if self_ticker:
        return config.clean_ticker(self_ticker)
    try:
        if interaction.message and interaction.message.embeds:
            title = interaction.message.embeds[0].title or ""
            if ":" in title:
                raw = title.split(":")[-1].split("(")[0].strip()
                return config.clean_ticker(raw)
    except Exception:
        pass
    return ""


class QuickAlertModal(discord.ui.Modal, title="🔔 ตั้งแจ้งเตือนราคาหุ้น"):
    def __init__(self, ticker: str, default_target: float = 0.0):
        super().__init__()
        self.ticker = config.clean_ticker(ticker)
        self.target_input = discord.ui.TextInput(
            label=f"ราคาเป้าหมายสำหรับ {self.ticker} ($USD)",
            placeholder=f"เช่น {default_target:.2f}" if default_target > 0 else "เช่น 250.00",
            default=f"{default_target:.2f}" if default_target > 0 else "",
            required=True
        )
        self.add_item(self.target_input)

    async def on_submit(self, interaction: discord.Interaction):
        if not self.ticker:
            await interaction.response.send_message("❌ ชื่อหุ้นไม่ถูกต้อง", ephemeral=True)
            return
        val_str = self.target_input.value.strip().replace("$", "").replace(",", "")
        try:
            target_val = float(val_str)
            if not config._is_valid_number(target_val):
                raise ValueError("invalid")
        except ValueError:
            await interaction.response.send_message("❌ กรุณาระบุราคาเป้าหมายเป็นตัวเลขที่มากกว่า 0 เช่น `250.50`", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        ok, msg = await loop.run_in_executor(
            config._executor, alerts.add_user_alert, str(interaction.user.id), interaction.channel_id, self.ticker, target_val
        )
        await interaction.followup.send(msg, ephemeral=True)


class CheckView(discord.ui.View):
    def __init__(self, ticker: str = "", user_id: str = ""):
        super().__init__(timeout=None)
        self.ticker = config.clean_ticker(ticker) if ticker else ""
        self.user_id = str(user_id) if user_id else ""

        if self.ticker and self.user_id:
            symbols = storage.get_user_symbols(self.user_id)
            in_wl = self.ticker in symbols
            self.wl_btn.label = "ลบจาก Watchlist" if in_wl else "เพิ่มลง Watchlist"
            self.wl_btn.style = discord.ButtonStyle.danger if in_wl else discord.ButtonStyle.success

    @discord.ui.button(label="ดูราคาละเอียด", style=discord.ButtonStyle.primary, emoji="📈", custom_id="check:price")
    async def price_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_price_embed, sym)
        view = PriceView(sym, str(interaction.user.id))
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="ประวัติราคา", style=discord.ButtonStyle.secondary, emoji="📅", custom_id="check:hist")
    async def hist_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_history_embed, sym, "1mo")
        view = HistoryView(sym, "1mo")
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="ตั้งเตือนราคา", style=discord.ButtonStyle.secondary, emoji="🔔", custom_id="check:alert")
    async def alert_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        curr_p = market_data.get_cached_price(sym)
        modal = QuickAlertModal(sym, curr_p)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Watchlist", style=discord.ButtonStyle.secondary, emoji="⭐", custom_id="check:wl")
    async def wl_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        clicker_id = str(interaction.user.id)
        ok, msg, added_now = storage._toggle_watchlist_ticker(clicker_id, sym)
        if ok:
            button.label = "ลบจาก Watchlist" if added_now else "เพิ่มลง Watchlist"
            button.style = discord.ButtonStyle.danger if added_now else discord.ButtonStyle.success
            if self.user_id and clicker_id == self.user_id:
                try:
                    await interaction.edit_original_response(view=self)
                except Exception:
                    pass
        await interaction.followup.send(msg, ephemeral=True)


class PriceView(discord.ui.View):
    def __init__(self, ticker: str = "", user_id: str = ""):
        super().__init__(timeout=None)
        self.ticker = config.clean_ticker(ticker) if ticker else ""
        self.user_id = str(user_id) if user_id else ""

        if self.ticker and self.user_id:
            symbols = storage.get_user_symbols(self.user_id)
            in_wl = self.ticker in symbols
            self.wl_btn.label = "ลบจาก Watchlist" if in_wl else "เพิ่มลง Watchlist"
            self.wl_btn.style = discord.ButtonStyle.danger if in_wl else discord.ButtonStyle.success

    @discord.ui.button(label="วิเคราะห์ 5 มิติ", style=discord.ButtonStyle.primary, emoji="🎯", custom_id="price:check")
    async def check_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed, _ = await loop.run_in_executor(config._executor, embeds.build_check_embed, sym, str(interaction.user.id))
        view = CheckView(sym, str(interaction.user.id))
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="ประวัติราคา", style=discord.ButtonStyle.secondary, emoji="📅", custom_id="price:hist")
    async def hist_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_history_embed, sym, "1mo")
        view = HistoryView(sym, "1mo")
        await interaction.followup.send(embed=embed, view=view, ephemeral=True)

    @discord.ui.button(label="ตั้งเตือนราคา", style=discord.ButtonStyle.secondary, emoji="🔔", custom_id="price:alert")
    async def alert_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        curr_p = market_data.get_cached_price(sym)
        modal = QuickAlertModal(sym, curr_p)
        await interaction.response.send_modal(modal)

    @discord.ui.button(label="Watchlist", style=discord.ButtonStyle.secondary, emoji="⭐", custom_id="price:wl")
    async def wl_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        clicker_id = str(interaction.user.id)
        ok, msg, added_now = storage._toggle_watchlist_ticker(clicker_id, sym)
        if ok:
            button.label = "ลบจาก Watchlist" if added_now else "เพิ่มลง Watchlist"
            button.style = discord.ButtonStyle.danger if added_now else discord.ButtonStyle.success
            if self.user_id and clicker_id == self.user_id:
                try:
                    await interaction.edit_original_response(view=self)
                except Exception:
                    pass
        await interaction.followup.send(msg, ephemeral=True)


class HistoryView(discord.ui.View):
    def __init__(self, ticker: str = "", current_period: str = "1mo"):
        super().__init__(timeout=None)
        self.ticker = config.clean_ticker(ticker) if ticker else ""
        self.current_period = current_period

        # Highlight active timeframe
        for child in self.children:
            if isinstance(child, discord.ui.Button) and child.custom_id:
                if child.custom_id == f"p_{current_period}":
                    child.style = discord.ButtonStyle.primary
                else:
                    child.style = discord.ButtonStyle.secondary

    async def change_period(self, interaction: discord.Interaction, period: str):
        sym = _resolve_ticker_from_interaction(self.ticker, interaction)
        if not sym:
            await interaction.response.send_message("❌ ไม่พบชื่อหุ้นสำหรับคำสั่งนี้", ephemeral=True)
            return
        await interaction.response.defer()
        loop = asyncio.get_running_loop()
        embed = await loop.run_in_executor(config._executor, embeds.build_history_embed, sym, period)
        new_view = HistoryView(sym, period)
        await interaction.edit_original_response(embed=embed, view=new_view)

    @discord.ui.button(label="5d", custom_id="p_5d")
    async def btn_5d(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.change_period(interaction, "5d")

    @discord.ui.button(label="1mo", custom_id="p_1mo")
    async def btn_1mo(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.change_period(interaction, "1mo")

    @discord.ui.button(label="3mo", custom_id="p_3mo")
    async def btn_3mo(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.change_period(interaction, "3mo")

    @discord.ui.button(label="6mo", custom_id="p_6mo")
    async def btn_6mo(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.change_period(interaction, "6mo")

    @discord.ui.button(label="1y", custom_id="p_1y")
    async def btn_1y(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.change_period(interaction, "1y")


class StatusView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label="รีสตาร์ตบอททันที", style=discord.ButtonStyle.danger, emoji="🔄", custom_id="status:restart")
    async def restart_btn(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not await portfolio._is_admin_or_owner(interaction.user, interaction.guild, interaction.channel):
            await interaction.response.send_message("⛔ เฉพาะเจ้าของบอทหรือผู้ดูแลระบบ (Admin) เท่านั้นที่สามารถสั่งรีสตาร์ตบอทได้ครับ", ephemeral=True)
            return
        await interaction.response.send_message("🔄 กำลังรีสตาร์ตบอททันที กรุณารอสักครู่ (ประมาณ 3-5 วินาที)...", ephemeral=True)
        await config.request_restart(f"สั่งรีสตาร์ตผ่านปุ่ม StatusView โดย {interaction.user.display_name}")
