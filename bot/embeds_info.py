import datetime
import math
import os
import time

import discord
import yfinance as yf

from scan_stocks import compute_entry_zone, get_session
import bot.config as config
import bot.market_data as market_data


# ==================== EMBED BUILDERS (INFO & STATUS) ====================

def build_price_embed(ticker_sym):
    ticker_sym = config.clean_ticker(ticker_sym)
    if not ticker_sym:
        return discord.Embed(
            title="❌ ชื่อหุ้นไม่ถูกต้อง",
            description="กรุณาระบุชื่อย่อหุ้นที่ถูกต้อง เช่น `NVDA`, `AAPL`",
            color=0xE74C3C
        )
    try:
        data_dict = market_data.fetch_ticker_data(ticker_sym)
        hist = None
        if data_dict and hasattr(data_dict.get('hist'), 'tail'):
            full_hist = data_dict['hist']
            if not full_hist.empty:
                hist = full_hist.tail(22)
        if hist is None or hist.empty:
            s = get_session()
            t = yf.Ticker(ticker_sym, session=s) if s else yf.Ticker(ticker_sym)
            hist = t.history(period="1mo")
        if hist is not None and not hist.empty and 'Close' in hist.columns:
            hist = hist.dropna(subset=['Close'])
        if hist is None or hist.empty:
            return discord.Embed(
                title="❌ ไม่พบข้อมูลราคา",
                description=f"ไม่พบข้อมูลการซื้อขายสำหรับ `{ticker_sym}`",
                color=0xE74C3C
            )

        close = hist['Close']
        curr = float(close.iloc[-1])
        prev = float(close.iloc[-2]) if len(close) > 1 else curr
        chg = curr - prev
        pct = (chg / prev) * 100 if prev > 0 else 0.0

        day_high = float(hist['High'].iloc[-1])
        day_low = float(hist['Low'].iloc[-1])
        open_p = float(hist['Open'].iloc[-1])

        m_high = float(hist['High'].max())
        m_low = float(hist['Low'].min())

        vol = float(hist['Volume'].iloc[-1]) if not math.isnan(float(hist['Volume'].iloc[-1])) else 0.0
        avg_vol = float(hist['Volume'].mean())
        if math.isnan(avg_vol):
            avg_vol = 0.0
        rvol = vol / (avg_vol + 1e-9)

        color = 0x2ECC71 if chg >= 0 else 0xE74C3C
        sign = "+" if chg >= 0 else ""

        embed = discord.Embed(
            title=f"📈 ข้อมูลราคาตลาด: {ticker_sym}",
            description=f"**ราคาล่าสุด:** `${curr:.2f}` ({sign}{chg:.2f}, `{sign}{pct:.2f}%`)",
            color=color
        )

        embed.add_field(
            name="📅 กรอบราคาประจำวัน (Day Range)",
            value=f"• ต่ำสุด: `${day_low:.2f}`\n• สูงสุด: `${day_high:.2f}`\n• ราคาเปิด: `${open_p:.2f}`",
            inline=True
        )

        embed.add_field(
            name="📊 กรอบรอบ 1 เดือน (Month Range)",
            value=f"• ต่ำสุด: `${m_low:.2f}`\n• สูงสุด: `${m_high:.2f}`",
            inline=True
        )

        embed.add_field(
            name="🔊 ปริมาณซื้อขาย (Volume)",
            value=f"• Volume วันนี้: `{vol:,.0f}`\n• Relative Volume: `{rvol:.2f}x`",
            inline=True
        )

        # Target Buy Zone
        if data_dict and data_dict.get('tech'):
            ent = compute_entry_zone(data_dict['tech'])
            embed.add_field(
                name="🎯 โซนราคาที่ควรเข้าซื้อ (Target Buy Zone)",
                value=f"• **กรอบราคาเข้าซื้อ:** `{ent['buy_zone_str']}` ({ent['zone_type']})\n• **สถานะราคา:** {ent['entry_status']}",
                inline=False
            )
        elif len(close) >= 20:
            ema20 = float(close.ewm(span=20, adjust=False).mean().iloc[-1])
            buy_low = ema20 * 0.985
            buy_high = ema20 * 1.02
            dist = ((curr - ema20) / ema20) * 100
            status_txt = "🟢 อยู่ในโซนซื้อเหมาะสม" if -2.0 <= dist <= 2.5 else (f"🟡 วิ่งเกินจุดซื้อ (+{dist:.1f}%)" if dist > 2.5 else f"🟠 ย่อตัว ({dist:.1f}%)")
            embed.add_field(
                name="🎯 โซนราคาที่ควรเข้าซื้อ (Target Buy Zone)",
                value=f"• **กรอบราคาเข้าซื้อ:** `${buy_low:.2f} - ${buy_high:.2f}` (ใกล้ EMA20)\n• **สถานะราคา:** {status_txt}",
                inline=False
            )

        embed.set_footer(text=f"Yahoo Finance Realtime • อัปเดต {datetime.datetime.now().strftime('%H:%M:%S')}")
        return embed
    except Exception as e:
        print(f"Error in build_price_embed({ticker_sym}): {type(e).__name__}: {e}", flush=True)
        return discord.Embed(title="❌ เกิดข้อผิดพลาด", description="ไม่สามารถดึงข้อมูลราคาได้ในขณะนี้ กรุณาลองใหม่อีกครั้ง", color=0xE74C3C)


_PERIOD_ROW_MAP = {'5d': 5, '1mo': 22, '3mo': 63, '6mo': 126, '1y': 252}


def build_history_embed(ticker_sym, period="1mo"):
    ticker_sym = config.clean_ticker(ticker_sym)
    if not ticker_sym:
        return discord.Embed(
            title="❌ ชื่อหุ้นไม่ถูกต้อง",
            description="กรุณาระบุชื่อย่อหุ้นที่ถูกต้อง เช่น `NVDA`, `AAPL`",
            color=0xE74C3C
        )
    period = period.lower().strip()
    if period not in _PERIOD_ROW_MAP:
        period = '1mo'

    try:
        data_dict = market_data.fetch_ticker_data(ticker_sym)
        hist = None
        needed_rows = _PERIOD_ROW_MAP[period]
        if data_dict and hasattr(data_dict.get('hist'), 'tail'):
            full_hist = data_dict['hist']
            if not full_hist.empty and (len(full_hist) >= min(needed_rows, 35) or period in ('5d', '1mo')):
                hist = full_hist.tail(needed_rows)
        if hist is None or hist.empty:
            s = get_session()
            t = yf.Ticker(ticker_sym, session=s) if s else yf.Ticker(ticker_sym)
            hist = t.history(period=period)
        if hist is not None and not hist.empty and 'Close' in hist.columns:
            hist = hist.dropna(subset=['Close'])
        if hist is None or hist.empty:
            return discord.Embed(
                title="❌ ไม่พบข้อมูลย้อนหลัง",
                description=f"ไม่สามารถดึงประวัติราคาของ `{ticker_sym}` ได้",
                color=0xE74C3C
            )

        recent_hist = hist.tail(8)
        first_close = float(hist['Close'].iloc[0])
        last_close = float(hist['Close'].iloc[-1])
        period_return = ((last_close - first_close) / first_close) * 100 if first_close > 0 else 0.0
        sign = "+" if period_return >= 0 else ""
        color = 0x2ECC71 if period_return >= 0 else 0xE74C3C

        embed = discord.Embed(
            title=f"📅 ตารางราคาย้อนหลัง: {ticker_sym} ({period.upper()})",
            description=f"ผลตอบแทนรอบช่วงเวลานี้: **{sign}{period_return:.2f}%** (จาก ${first_close:.2f} สู่ ${last_close:.2f})",
            color=color
        )

        lines = ["```text"]
        lines.append(f"{'วันที่':<10} | {'เปิด':<7} | {'สูงสุด':<7} | {'ต่ำสุด':<7} | {'ปิด':<7} | {'เปลี่ยน'}")
        lines.append("-" * 52)

        for i in range(len(recent_hist)):
            row = recent_hist.iloc[i]
            d_str = recent_hist.index[i].strftime('%Y-%m-%d')
            op = float(row['Open'])
            hi = float(row['High'])
            lo = float(row['Low'])
            cl = float(row['Close'])

            if i > 0:
                prev_cl = float(recent_hist.iloc[i - 1]['Close'])
                diff_pct = ((cl - prev_cl) / prev_cl) * 100 if prev_cl > 0 else 0.0
                diff_str = f"{diff_pct:+.2f}%"
            else:
                diff_str = "N/A"

            lines.append(f"{d_str:<10} | ${op:<6.2f}| ${hi:<6.2f}| ${lo:<6.2f}| ${cl:<6.2f}| {diff_str}")
        lines.append("```")

        embed.add_field(name="ข้อมูลการซื้อขาย 8 วันล่าสุด", value="\n".join(lines), inline=False)
        embed.set_footer(text="คลิกปุ่มด้านล่างเพื่อเปลี่ยนช่วงเวลาได้อย่างรวดเร็ว")
        return embed
    except Exception as e:
        print(f"Error in build_history_embed({ticker_sym}): {type(e).__name__}: {e}", flush=True)
        return discord.Embed(title="❌ เกิดข้อผิดพลาด", description="ไม่สามารถดึงข้อมูลย้อนหลังได้ในขณะนี้ กรุณาลองใหม่อีกครั้ง", color=0xE74C3C)


def build_macro_embed():
    macro = market_data.get_cached_macro()
    regime = macro['regime']
    vix = macro['vix']
    tnx = macro['10y_yield']
    spx_bull = macro['spx_above_ema50']
    hurdle = macro['hurdle']

    if "Bull" in regime:
        color = 0x2ECC71
        regime_badge = "🟢 Risk-On (Bull Market)"
        advice = "ตลาดอยู่ในภาวะขาขึ้นชัดเจน อารมณ์ตลาดปลอดภัย สามารถเข้าซื้อหุ้นชั้นยอดที่ Pullback ใกล้ EMA20 ได้อย่างมั่นใจ"
    elif "Neutral" in regime:
        color = 0xF1C40F
        regime_badge = "🟡 Neutral (Consolidation)"
        advice = "ตลาดพักฐาน แกว่งตัวในกรอบ ให้เน้นหุ้นคุณภาพสูงที่งบแข็งแกร่ง และรอจังหวะย่อตัวลงมาใกล้แนวรับ"
    else:
        color = 0xE74C3C
        regime_badge = "🔴 Risk-Off (Correction / High Volatility)"
        advice = "ตลาดมีความเสี่ยงสูง VIX สูงหรือหลุด EMA50 แนะนำ WAIT ชะลอการซื้อ ถือเงินสดรอจนกว่าความผันผวนจะลดลง"

    embed = discord.Embed(
        title="🌐 สภาวะตลาดมหภาค (Macro Regime Monitor)",
        description=f"สถานะปัจจุบัน: **{regime_badge}**",
        color=color
    )

    embed.add_field(
        name="⚡ VIX Volatility Index",
        value=f"• ระดับปัจจุบัน: `{vix:.1f}`\n• สถานะ: {'🟢 สงบ (<20)' if vix < 20 else ('🟡 ปานกลาง (20-25)' if vix <= 25 else '🔴 วิตกกังวล (>25)')}",
        inline=True
    )

    embed.add_field(
        name="💵 US 10-Year Yield",
        value=f"• ผลตอบแทน: `{tnx:.2f}%`\n• ผลกระทบ: {'บวกต่อ Valuation หุ้น Tech' if tnx < 4.2 else 'จับตาแรงกดดันจากดอกเบี้ย'}",
        inline=True
    )

    embed.add_field(
        name="📈 S&P 500 vs EMA50",
        value=f"• สถานะ: {'✅ อยู่เหนือ EMA50 (Bullish)' if spx_bull else '❌ หลุดต่ำกว่า EMA50 (Bearish)'}",
        inline=True
    )

    embed.add_field(
        name="🎯 เกณฑ์คะแนนซื้อขั้นต่ำ (Hurdle Score)",
        value=f"**{hurdle} คะแนน** (หุ้นต้องได้คะแนนรวม 5 มิติถึงเกณฑ์นี้จึงจะออกคำแนะนำ BUY)",
        inline=False
    )

    embed.add_field(
        name="💡 คำแนะนำเชิงกลยุทธ์",
        value=advice,
        inline=False
    )

    embed.set_footer(text="ดึงข้อมูลสดจากดัชนี ^GSPC, ^NDX, ^VIX, ^TNX")
    return embed


def build_watchlist_embed(user_name, symbols):
    if not symbols:
        embed = discord.Embed(
            title=f"📋 Watchlist ของคุณ: {user_name}",
            description=(
                "📂 **ขณะนี้ยังไม่มีหุ้นใน Watchlist ของคุณ (เริ่มต้นว่างเปล่า)**\n\n"
                "ระบบแยกพื้นที่จัดเก็บสำหรับสมาชิกแต่ละคน คุณสามารถเพิ่มหุ้นที่ต้องการติดตามและวิเคราะห์ได้เองอย่างอิสระครับ"
            ),
            color=0x3498DB
        )
        embed.add_field(
            name="💡 วิธีเพิ่มหุ้นเข้า Watchlist",
            value=(
                "• พิมพ์ `/add <ชื่อหุ้น>` เช่น `/add NVDA, AAPL, VOO`\n"
                "• หรือพิมพ์ `!add TSLA, AMD`\n"
                "• หรือกดปุ่ม `[⭐ เพิ่มลง Watchlist]` จากหน้าจอ `/check` หรือ `/price`"
            ),
            inline=False
        )
        embed.set_footer(text="ระบบแยก Watchlist ตาม Discord User ID 100%")
        return embed

    etf_count = sum(1 for s in symbols if s in config.ETF_SYMBOLS)
    stock_count = len(symbols) - etf_count

    embed = discord.Embed(
        title=f"📋 Watchlist ของคุณ: {user_name}",
        description=f"มีหุ้นทั้งหมด **{len(symbols)}** ตัวในลิสต์การติดตามของคุณ",
        color=0x3498DB
    )

    formatted_tags = [f"`{s}`" for s in symbols]
    embed.add_field(
        name="📌 รายชื่อหุ้นที่คุณติดตาม",
        value="  ".join(formatted_tags),
        inline=False
    )

    embed.add_field(
        name="📊 สรุปโครงสร้างลิสต์",
        value=f"• หุ้นรายตัว: `{stock_count}` ตัว | กองทุน ETF: `{etf_count}` ตัว",
        inline=False
    )

    embed.set_footer(text="คลิกปุ่ม '🚀 สแกนทันที' ด้านล่างเพื่อประเมินหุ้นทั้งหมดในลิสต์ของคุณ")
    return embed


def build_help_embed():
    embed = discord.Embed(
        title="📖 คู่มือการใช้งานบอทวิเคราะห์หุ้น",
        description="สรุปคำสั่งและวิธีการใช้งานระบบวิเคราะห์ พอร์ต และแจ้งเตือนราคา",
        color=0x3498DB
    )

    embed.add_field(
        name="📁 จัดการ Watchlist ส่วนตัว (Private - เห็นเฉพาะคุณ)",
        value=(
            "• `/watchlist` - ดูรายการหุ้นในลิสต์ (เฉพาะคุณ) พร้อมปุ่มสแกนหรือล้างลิสต์\n"
            "• `/add <tickers>` - เพิ่มหุ้นเข้าลิสต์ (ใส่หลายตัวคั่นด้วย `,` ได้ เช่น `NVDA, AAPL, VOO`)\n"
            "• `/remove <ticker>` - ลบหุ้นออกจากลิสต์\n"
            "• `/clear_watchlist` - ล้างหุ้นทั้งหมดในลิสต์ส่วนตัว"
        ),
        inline=False
    )

    embed.add_field(
        name="💼 พอร์ตการลงทุน (Per-User Portfolio)",
        value=(
            "• `/portfolio` - ดูภาพรวมพอร์ตของคุณ (PnL, มูลค่า, สัดส่วน - เป็นส่วนตัว)\n"
            "• `/port_add <ticker> <shares> <avg_cost> [cat]` - เพิ่ม/อัปเดตหุ้น หรือซื้อถัวเฉลี่ยในพอร์ต\n"
            "• `/port_cash <amount> [mode]` - ตั้งค่า เติม หรือถอนยอดเงินสด (THB)\n"
            "• `/port_remove <ticker>` - ลบหุ้นออกจากพอร์ต\n"
            "• `/port_clear` - ล้างข้อมูลพอร์ตทั้งหมด (มีปุ่มยืนยัน)\n"
            "• *(หรือกดปุ่ม `[➕ เพิ่ม/แก้หุ้น]` / `[💵 เงินสด]` จากเมนูพอร์ต)*"
        ),
        inline=False
    )

    embed.add_field(
        name="🔔 แจ้งเตือนราคาเป้าหมาย (Price Alerts)",
        value=(
            "• `/alert_set <ticker> <target_price>` - ตั้งเตือนเมื่อราคาแตะเป้าหมาย\n"
            "• `/alert_list` - ดูรายการที่ตั้งเตือนไว้ทั้งหมด พร้อมปุ่มรีเฟรชหรือล้าง\n"
            "• `/alert_remove <ticker>` - ยกเลิกการแจ้งเตือนราคาหุ้น"
        ),
        inline=False
    )

    embed.add_field(
        name="📊 สแกนและวิเคราะห์ราคา",
        value=(
            "• `/scan` - สแกนและประเมินหุ้นใน Watchlist ของคุณ (รวดเร็วด้วย Parallel Cache)\n"
            "• `/check <ticker>` - ตรวจสอบคะแนนอย่างละเอียด 5 มิติ พร้อมกรอบราคาเข้าซื้อ\n"
            "• `/playbook` - คู่มือกลยุทธ์รับมือตลาดปรับฐานแรง (ถือต่อ vs ช้อนซื้อ vs พัก)\n"
            "• `/price <ticker>` - ดูราคาล่าสุด กรอบราคาประจำวัน และปริมาณซื้อขาย\n"
            "• `/history <ticker> [period]` - ดูประวัติราคา พร้อมปุ่มเลือกช่วงเวลา\n"
            "• `/compare <t1> <t2>` - เปรียบเทียบคะแนนและตัวเลขสำคัญของหุ้น 2 ตัว\n"
            "• `/macro` - ตรวจสอบสภาวะตลาดรวมและดัชนี VIX\n"
            "• `/bot_status` - ดูสถานะความเร็ว RAM และรอบรีสตาร์ตอัตโนมัติ\n"
            "• `/restart` - สั่งรีสตาร์ตบอททันที"
        ),
        inline=False
    )

    embed.add_field(
        name="💡 ข้อมูลเพิ่มเติม",
        value=(
            "• **แยกรายบุคคล:** ข้อมูล Watchlist และ Alert ถูกแยกตาม Discord User ID อย่างปลอดภัย\n"
            "• **ปุ่มลัด (Quick Actions):** กดปุ่ม `[🔔 ตั้งเตือนราคา]` หรือ `[⭐ Watchlist]` ได้ทันทีจากผลลัพธ์\n"
            "• **รองรับ Prefix:** ใช้งานผ่าน `!wl`, `!port`, `!alert list`, `!scan`, `!check`, `!playbook`, `!status`, `!restart` ได้เช่นกัน"
        ),
        inline=False
    )

    embed.set_footer(text="Stock Advisor • ข้อมูลเพื่อประกอบการวิเคราะห์ทางสถิติเท่านั้น")
    return embed


def build_playbook_embed():
    macro = market_data.get_cached_macro()
    embed = discord.Embed(
        title="🛡️ คู่มือและกลยุทธ์รับมือตลาดปรับฐานแรง (Market Drawdown Playbook)",
        description=(
            f"**สภาวะตลาดปัจจุบัน:** `{macro.get('regime', 'N/A')}` | **VIX:** `{macro.get('vix', 0):.1f}` | **10Y Yield:** `{macro.get('10y_yield', 0):.2f}%`\n"
            "เมื่อเกิดเหตุการณ์หุ้นร่วงทั้งกระดาน หรือพอร์ตลดลงพร้อมกัน ให้ปฏิบัติตามแนวทาง 3 เสาหลักนี้:"
        ),
        color=0xE67E22
    )
    embed.add_field(
        name="1. 🧘 มีหุ้นในพอร์ตอยู่แล้ว (ถือต่อ vs ขาย?)",
        value=(
            "• **หุ้น Core Index (VOO, QQQM) & Big Tech คุณภาพสูง (NVDA, TSM, MSFT, GOOGL, AMZN, AVGO):**\n"
            "  - **ห้าม Panic Sell ที่ก้นหลุมเด็ดขาด:** การขายตามอารมณ์ตอนตลาดดิ่งแรงมักเป็นการขายที่จุดต่ำสุด\n"
            "  - ตรวจสอบพื้นฐาน: ถ้าปัจจัยพื้นฐานและกระแสเงินสดของบริษัทยังโตตามปกติ การย่อตัวเกิดจากแรงเทขาย Macro/Liquidity ให้ **HOLD (ถือต่อ)**\n"
            "  - ปิดจอ ไม่เช็คราคารายนาที ปล่อยให้ระบบชะล้างความร้อนแรง (De-leveraging)"
        ),
        inline=False
    )
    embed.add_field(
        name="2. 🎯 อยากลงทุนต่อ / ช้อนซื้อ (Dip Buying & DCA)",
        value=(
            "• **อย่าเพิ่งรีบรับมีด (No Falling Knives):** อย่าซื้อในวันแรกที่ตลาดเทขายแท่งยาวสีแดง\n"
            "• **ดูแนวรับตามระบบ Quant:**\n"
            "  - หากราคาหลุด **EMA20** -> แนวรับแรกกลายเป็นแนวต้าน\n"
            "  - รอสังเกตแรงรับที่ **EMA50** หรือแนวรับใหญ่ **EMA200**\n"
            "  - รอให้เกิดแท่งเทียนหยุดลง หรือ RSI Oversold เริ่มยกตัว\n"
            "• **กฎการแบ่งไม้:** แบ่งเงินเป็น 2-3 ไม้เสมอ (เช่น 30% / 30% / 40%) ห้ามทุ่มไม้เดียวเด็ดขาด"
        ),
        inline=False
    )
    embed.add_field(
        name="3. 🛑 การพัก / ถือเงินสด (Cash Preservation)",
        value=(
            "• **ถือเงินสด = ได้เปรียบ (Cash is King):** ในช่วง Risk-Off และ Bond Yield สูง เงินสดคือสินทรัพย์ที่ปลอดภัยที่สุด\n"
            "• **พักการเทรดระยะสั้น:** ตลาดผันผวนสูงมักจะเหวี่ยงหลอก (Whipsaw) รอให้ VIX ต่ำกว่า 20 และดัชนียืนเหนือเส้น EMA50 ได้ก่อน\n"
            "• **ความอดทนคือแต้มต่อ:** รอให้บอทคำนวณคะแนนรวมผ่านเกณฑ์ซื้อ (Hurdle Score 85 คะแนน) แล้วค่อยเข้าซื้อตามสัญญาณอย่างปลอดภัย"
        ),
        inline=False
    )
    embed.set_footer(text="Stock Quant System • กลยุทธ์การบริหารความเสี่ยงระยะยาว")
    return embed


def build_status_embed():
    now = time.time()
    uptime_sec = int(now - config.BOT_START_TIME)
    hrs = uptime_sec // 3600
    mins = (uptime_sec % 3600) // 60
    secs = uptime_sec % 60

    mem_mb = config.get_process_memory_mb()
    bot = config.get_bot()
    bot_lat = bot.latency if bot is not None else None
    latency_ms = int(bot_lat * 1000) if (bot_lat is not None and not math.isnan(bot_lat)) else 0
    next_restart_sec = max(0, int((6 * 3600) - uptime_sec))
    next_hrs = next_restart_sec // 3600
    next_mins = (next_restart_sec % 3600) // 60

    is_container = os.name != 'nt' or os.path.exists("/proc/self/status")
    mem_limit = 205.0 if is_container else 320.0
    mem_ceil_display = 256 if is_container else 350
    is_laggy = mem_mb > mem_limit or latency_ms > 2000
    status_text = "🟡 เริ่มหน่วง (ใกล้รอบรีสตาร์ต)" if is_laggy else "🟢 เสถียรและตอบสนองเร็ว"
    color = 0xF1C40F if is_laggy else 0x2ECC71

    embed = discord.Embed(
        title="⚙️ สถานะระบบและการทำงานของบอท (System Status)",
        description=f"ความสมบูรณ์ของระบบ: **{status_text}**",
        color=color
    )
    embed.add_field(
        name="⏱️ ระยะเวลาเปิดทำงาน (Uptime)",
        value=f"`{hrs} ชม. {mins} นาที {secs} วินาที`\n*(รอบรีสตาร์ตอัตโนมัติ: ทุก 6 ชม.)*",
        inline=True
    )
    embed.add_field(
        name="⏳ รอบรีสตาร์ตอัตโนมัติถัดไป",
        value=f"`อีก {next_hrs} ชม. {next_mins} นาที`\n*(หรือเมื่อแตะ >{mem_limit:.0f}MB / Ping สูง)*",
        inline=True
    )
    embed.add_field(
        name="📊 หน่วยความจำ (RAM Usage)",
        value=f"`{mem_mb:.1f} MB` / เพดาน {mem_ceil_display} MB",
        inline=True
    )
    embed.add_field(
        name="⚡ ความเร็วการตอบสนอง (Ping)",
        value=f"`{latency_ms} ms`",
        inline=True
    )
    embed.set_footer(text="Watchdog Active • ระบบเฝ้าระวังความหน่วงและรีสตาร์ตอัตโนมัติ")
    return embed
