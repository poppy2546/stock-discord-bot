import datetime

import discord

import bot.config as config
import bot.market_data as market_data
import bot.portfolio as portfolio


# ==================== EMBED BUILDERS (ANALYSIS) ====================

def build_scan_embed(symbols, user_name="", user_id=None):
    if not symbols:
        embed = discord.Embed(
            title=f"⚠️ Watchlist ว่างเปล่า: {user_name}",
            description=(
                "ขณะนี้คุณยังไม่มีหุ้นใน Watchlist ส่วนตัวครับ (เริ่มต้นว่างเปล่า)\n\n"
                "📌 **วิธีเพิ่มหุ้นเข้า Watchlist:**\n"
                "• ใช้คำสั่ง `/add <ชื่อหุ้น>` เช่น `/add NVDA, AAPL, MSFT`\n"
                "• หรือพิมพ์ `!add TSLA`\n"
                "• หรือกดปุ่ม `[⭐ เพิ่มลง Watchlist]` เมื่อใช้คำสั่ง `/check` หรือ `/price`"
            ),
            color=0xF1C40F
        )
        embed.set_footer(text="Watchlist ถูกแยกเก็บเป็นรายบุคคลตาม Discord User ID")
        return embed

    macro_fut = config._fetch_executor.submit(market_data.get_cached_macro)
    fetched_items = list(config._fetch_executor.map(market_data.fetch_ticker_data, symbols))
    macro = macro_fut.result()
    semi_exp = portfolio._compute_user_semi_exposure(user_id)
    results = []

    for item in fetched_items:
        if item is not None:
            evaluated = market_data.evaluate_stock(item, macro, semi_exposure=semi_exp)
            results.append(evaluated)

    results.sort(key=lambda x: x['score'], reverse=True)

    buys = [r for r in results if r['final_action'] == 'BUY']
    holds = [r for r in results if r['final_action'] == 'HOLD']

    # Theme color: Green if BUY present, Yellow if HOLD, Red if Risk-off
    if buys:
        color = 0x2ECC71  # Emerald Green
    elif holds:
        color = 0xF1C40F  # Golden Yellow
    else:
        color = 0x95A5A6  # Gray

    now_str = datetime.datetime.now().strftime("%d/%m/%Y %H:%M")
    embed = discord.Embed(
        title="📊 รายงานสแกนพอร์ตและแจ้งเตือนหุ้น",
        description=f"วิเคราะห์เฉพาะ Watchlist ของคุณ **{user_name}** • {now_str}",
        color=color
    )

    # Macro Status Field
    regime_emoji = "🟢" if "Bull" in macro['regime'] else ("🟡" if "Neutral" in macro['regime'] else "🔴")
    macro_info = (
        f"{regime_emoji} **Regime:** `{macro['regime']}` | **VIX:** `{macro['vix']:.1f}` | **10Y:** `{macro['10y_yield']:.2f}%`\n"
        f"🎯 **เกณฑ์คะแนนซื้อ (Hurdle):** `{macro['hurdle']} คะแนน` | สภาวะ: `{'ความเสี่ยงต่ำ เข้าซื้อได้มั่นใจ' if 'Bull' in macro['regime'] else ('แกว่งตัวในกรอบ เน้นหุ้นคุณภาพ' if 'Neutral' in macro['regime'] else 'เน้นระมัดระวัง ถือเงินสด')}`"
    )
    embed.add_field(name="🌐 สภาวะตลาดรวม (Macro)", value=macro_info, inline=False)

    # Buys Section (Focus on Top Pick)
    if buys:
        top_b = buys[0]
        ent = top_b['entry_info']
        top_line = (
            f"⭐ **{top_b['ticker']}** (อันดับ 1): คะแนน **{top_b['score']}/100** | ราคา `${top_b['price']:.2f}`\n"
            f"   🎯 **ราคาควรเข้าซื้อ:** `{ent['buy_zone_str']}`\n"
            f"   ⚡ สถานะ: {ent['entry_status']} | 🛑 Stop: `${ent['stop_loss']:.2f}`"
        )
        embed.add_field(name="🟢 หุ้นแนะนำซื้อที่ดีที่สุด (Top Pick)", value=top_line, inline=False)
        if len(buys) > 1:
            other_lines = [f"• **{b['ticker']}**: คะแนน {b['score']}/100 | ราคา `${b['price']:.2f}`" for b in buys[1:]]
            embed.add_field(name="📋 หุ้นอื่นที่ผ่านเกณฑ์ BUY เช่นกัน", value="\n".join(other_lines), inline=False)
    else:
        embed.add_field(
            name="🟢 หุ้นที่ผ่านเกณฑ์ 'BUY' วันนี้",
            value="🟡 *ใน Watchlist ของคุณยังไม่มีหุ้นที่คะแนนถึงเกณฑ์ BUY*",
            inline=False
        )

    # Dynamic Sector Diversity Insight (All-Around US Market)
    if len(results) >= 3:
        from collections import Counter
        sec_counts = Counter([r['sector_display'] for r in results])
        top_sec, top_cnt = sec_counts.most_common(1)[0]
        if (top_cnt / len(results)) > 0.50 and not top_sec.startswith('กองทุนดัชนี'):
            top_pct = int((top_cnt / len(results)) * 100)
            embed.add_field(
                name="💡 ข้อสังเกตการกระจายความเสี่ยง (Sector Diversification)",
                value=(
                    f"• ลิสต์ของคุณเน้นหนักในกลุ่ม **{top_sec}** อยู่ที่ `{top_cnt}/{len(results)}` ตัว ({top_pct}%)\n"
                    "• แนะนำพิจารณากระจายสู่หมวดอื่น (เช่น Healthcare, Financials, Consumer หรือ Core ETF) เพื่อบาลานซ์พอร์ตในทุกสภาวะตลาด"
                ),
                inline=False
            )

    # Market Drawdown / Risk-Off Playbook Guidance
    deep_pullbacks = [r for r in results if r.get('tech', {}).get('ema_dist', 0) < -2.0]
    is_choppy = ("Risk-Off" in macro.get('regime', '')) or (macro.get('vix', 0) >= 19.5) or (len(deep_pullbacks) >= 2)
    if is_choppy:
        embed.add_field(
            name="🛡️ กลยุทธ์รับมือตลาดพักฐาน (Market Drawdown Playbook)",
            value=(
                "• 🧘 **ถือหุ้นต่อ (Hold):** หุ้น Core ETF (VOO, QQQM) และบิ๊กเทคพื้นฐานแกร่ง **ห้าม Panic Sell ที่ก้นหลุม** หากเป็นเงินเย็นให้ถือต่อ (HOLD) รอแรงขายสะเด็ดน้ำ\n"
                "• 🎯 **การลงทุนต่อ (Dip Buy):** **อย่าเพิ่งรีบรับมีด (No Falling Knives)** ในวันแรกที่ดิ่งแรง ให้รอราคาชะลอตัวทดสอบแนวรับ (EMA50/EMA200) และ **แบ่งไม้ซื้อ (DCA 2-3 ไม้)** เสมอ\n"
                "• 🛑 **การพัก / ถือเงินสด (Cash):** สภาวะ Risk-Off และ Yield สูง **การถือเงินสดรอความชัดเจนคือแต้มต่อ** พักการเทรดระยะสั้น รอจนกว่าระบบจะเริ่มกลับมาส่งสัญญาณ BUY ชัดเจน"
            ),
            inline=False
        )

    # Ranking Table with Buy Zones (Chunked to respect Discord 1024-char limit)
    table_rows = []
    for r in results:
        ent = r['entry_info']
        table_rows.append(
            f"{r['ticker']:<7} | {r['final_action']:<5} | ${r['price']:<7.2f}| {ent['buy_zone_str']:<17} | {r['score']:>3}/100"
        )

    header = f"{'Ticker':<7} | {'Action':<5} | {'Price':<8} | {'Buy Zone':<17} | {'Score'}\n" + ("-" * 49)
    row_chunks = []
    curr_rows = []
    curr_len = len(header) + 10
    for row in table_rows:
        if curr_len + len(row) + 1 > 950 and curr_rows:
            row_chunks.append(curr_rows)
            curr_rows = [row]
            curr_len = len(header) + 10 + len(row) + 1
        else:
            curr_rows.append(row)
            curr_len += len(row) + 1
    if curr_rows:
        row_chunks.append(curr_rows)

    for idx, c_rows in enumerate(row_chunks):
        t_title = f"📋 ตารางจัดอันดับ & โซนราคาเข้าซื้อ ({len(results)} ตัว)" if idx == 0 else f"📋 ตารางจัดอันดับ (หน้า {idx + 1})"
        t_body = "```text\n" + header + "\n" + "\n".join(c_rows) + "\n```"
        embed.add_field(name=t_title, value=t_body, inline=False)

    embed.set_footer(text="ประเมินตามเกณฑ์ปัจจัยพื้นฐานและเทคนิค • แนะนำราคาเข้าซื้อตามแนวรับย่อตัว (EMA20/50/200)")
    return embed


def build_check_embed(ticker_sym, user_id=None):
    ticker_sym = config.clean_ticker(ticker_sym)
    if not ticker_sym:
        embed = discord.Embed(
            title="❌ ชื่อหุ้นไม่ถูกต้อง",
            description="กรุณาระบุชื่อย่อหุ้นที่ถูกต้อง เช่น `NVDA`, `AAPL`, `VOO`",
            color=0xE74C3C
        )
        return embed, None
    data_fut = config._fetch_executor.submit(market_data.fetch_ticker_data, ticker_sym)
    macro_fut = config._fetch_executor.submit(market_data.get_cached_macro)
    data_dict = data_fut.result()
    if not data_dict:
        embed = discord.Embed(
            title="❌ ไม่พบข้อมูลหุ้น",
            description=f"ไม่สามารถดึงข้อมูลสำหรับสัญลักษณ์ `{ticker_sym}` ได้ กรุณาตรวจสอบชื่อย่อหุ้น",
            color=0xE74C3C
        )
        return embed, None

    macro = macro_fut.result()
    semi_exp = portfolio._compute_user_semi_exposure(user_id)
    ev = market_data.evaluate_stock(data_dict, macro, semi_exposure=semi_exp)

    fund_val = ev['fund_val']
    tech = ev['tech']
    total_score = ev['score']
    hurdle = ev.get('hurdle', macro['hurdle'])
    action = ev['final_action']
    override_note = f"\n⚠️ **กฎคุมความเสี่ยง:** `{ev['override_reason']}` (ลดจาก {ev['raw_action']} ➔ {action})" if ev.get('override') and ev.get('override_reason') else ""
    earnings_note = (
        f"\n📅 **แจ้งเตือนงบการเงิน:** ใกล้ประกาศงบใน `{fund_val['earnings_days']}` วัน (ระวังความผันผวน/Gap ข้ามคืน)"
        if fund_val.get('earnings_soon') and fund_val.get('earnings_days') is not None
        else ""
    )

    if action == "BUY":
        color = 0x2ECC71
        action_emoji = "🟢"
    elif action == "HOLD":
        color = 0xF1C40F
        action_emoji = "🟡"
    else:
        color = 0x95A5A6
        action_emoji = "⚪"

    progress_bar = config.make_progress_bar(total_score, 100, 12)

    ent = ev['entry_info']
    embed = discord.Embed(
        title=f"📊 ผลการประเมินหุ้น: {ticker_sym}",
        description=(
            f"คำแนะนำ: {action_emoji} **{action}**{override_note}{earnings_note}\n"
            f"`[{progress_bar}]` **{total_score}/100** (เกณฑ์ซื้อ: {hurdle} คะแนน)\n"
            f"🎯 **ราคาควรเข้าซื้อ:** `{ent['buy_zone_str']}`"
        ),
        color=color
    )

    # Highlight Target Buy Zone & Stop Loss
    rr_txt = f" (R:R `{ent['rr_ratio']:.1f}:1`)" if ent.get('rr_ratio') else ""
    atr_note = f" (1.5x ATR ${ent['atr']:.2f})" if ent.get('atr') else ""
    target_line = f"\n• **เป้าหมายกำไร (Target):** `${ent['target_price']:.2f}`{rr_txt}" if ent.get('target_price') else ""
    trail_line = f"\n• 🛡️ **Trailing Stop (ล็อกกำไร 2.5x ATR):** `${ent['chandelier_stop']:.2f}`" if ent.get('chandelier_stop', 0) > 0 and tech.get('price', 0) > ent.get('chandelier_stop', 0) else ""
    fvg_z = ent.get('fvg_zone')
    fvg_line = f"\n• 🧲 **โซน FVG สถาบันรับของ:** `${fvg_z[0]:.2f} - ${fvg_z[1]:.2f}`" if fvg_z else ""
    embed.add_field(
        name="🎯 โซนราคาที่ควรเข้าซื้อ & จุดตัดขาดทุน (Target Buy Zone)",
        value=(
            f"• **กรอบราคาเข้าซื้อ:** `{ent['buy_zone_str']}` ({ent.get('zone_type', 'ใกล้เส้น EMA20')}){fvg_line}\n"
            f"• **สถานะปัจจุบัน:** {ent['entry_status']}\n"
            f"• **คำแนะนำจังหวะ:** {ent['entry_advice']}\n"
            f"• **จุดตัดขาดทุนแนะนำ (Stop Loss):** `${ent['stop_loss']:.2f}`{atr_note}{target_line}{trail_line}\n"
            f"• **กลยุทธ์ตามสภาวะ:** {ent.get('playbook_note', '-')}"
        ),
        inline=False
    )

    # 1. Fundamental
    f_bar = config.make_progress_bar(fund_val['fund_score'], 30, 6)
    embed.add_field(
        name=f"🏢 ปัจจัยพื้นฐาน ({fund_val['fund_score']}/30)",
        value=(
            f"`[{f_bar}]`\n"
            f"• Revenue Growth: `{fund_val['rev_growth']}`\n"
            "• OCF / ROIC: ผ่านเกณฑ์คุณภาพ"
        ),
        inline=True
    )

    # 2. Valuation
    v_bar = config.make_progress_bar(fund_val['val_score'], 20, 6)
    embed.add_field(
        name=f"🏷️ การประเมินมูลค่า ({fund_val['val_score']}/20)",
        value=(
            f"`[{v_bar}]`\n"
            f"• Forward P/E: `{fund_val['fwd_pe']}`\n"
            f"• Dynamic PEG: `{fund_val['peg']}`"
        ),
        inline=True
    )

    # 3. Technical
    t_bar = config.make_progress_bar(tech.get('score', 0), 20, 6)
    trend_txt = "EMA20 > EMA50" if tech.get('price', 0) > tech.get('ema20', 0) > tech.get('ema50', 0) else "Consolidation"
    amd_note = "\n• 🔥 AMD Sweep: `+3 โบนัสสับขาหลอก`" if tech.get('amd_sweep') else ""
    bsl_note = "\n• ⚠️ BSL Sweep: `-3 ระวังติดดอย ห้ามไล่ราคา`" if tech.get('bsl_sweep') else ""
    vdu_note = "\n• 💧 Vol Dry-Up: `+2 วอลุ่มแห้ง ไร้แรงขาย`" if tech.get('volume_dryup') else ""
    s2_note = "\n• 🚀 Minervini S2: `+2 ขาขึ้นแกร่ง Stage 2`" if tech.get('stage2_uptrend') else ""
    div_note = "\n• ⚡ Bull Div: `+2 สัญญาณกลับตัว RSI ยกฐาน`" if tech.get('bullish_divergence') else ""
    bdiv_note = "\n• ⚠️ Bear Div: `-2 ราคาทำ High แต่แรงซื้อแผ่ว`" if tech.get('bearish_divergence') else ""
    dist_note = "\n• ⚠️ Heavy Selling: `-2 วอลุ่มเทขายสถาบัน`" if tech.get('distribution_day') else ""
    rs_note = f"\n• 👑 RS Leader: `+2 ชนะตลาด {tech.get('rs_alpha', 0):+.1f}%`" if tech.get('rs_leader') else (f"\n• 🐌 RS Laggard: `-2 แพ้ตลาด {tech.get('rs_alpha', 0):+.1f}%`" if tech.get('rs_laggard') else "")
    sqz_note = "\n• 🔋 TTM Squeeze: `+2 บีบตัวสะสมพลังรอพุ่ง`" if tech.get('ttm_squeeze') else ""
    fvg_note = "\n• 🧲 Bullish FVG: `+2 แนวรับสถาบันรับของ`" if tech.get('bullish_fvg') else ""
    atr_val = tech.get('atr', 0)
    atr_txt = f"• ATR (14): `${atr_val:.2f}`\n" if atr_val > 0 else ""
    embed.add_field(
        name=f"📈 สัญญาณเทคนิค ({tech.get('score', 0)}/20)",
        value=(
            f"`[{t_bar}]`\n"
            f"• ราคา: `${tech.get('price', 0):.2f}`\n"
            f"• RSI (14): `{tech.get('rsi', 0):.1f}`\n"
            f"{atr_txt}"
            f"• EMA Dist: `{tech.get('ema_dist', 0):+.1f}%`\n"
            f"• Trend: `{trend_txt}`{rs_note}{sqz_note}{fvg_note}{amd_note}{bsl_note}{vdu_note}{s2_note}{div_note}{bdiv_note}{dist_note}"
        ),
        inline=True
    )

    # 4. Macro & Risk
    risk_score = macro['macro_score'] + fund_val['risk_score']
    m_bar = config.make_progress_bar(risk_score, 25, 6)
    embed.add_field(
        name=f"🛡️ ตลาด & ความเสี่ยง ({risk_score}/25)",
        value=(
            f"`[{m_bar}]`\n"
            f"• Macro: `{macro['regime']}`\n"
            f"• VIX: `{macro['vix']:.1f}` | 10Y: `{macro['10y_yield']:.2f}%`"
        ),
        inline=True
    )

    # 5. Portfolio Fit & Sector Allocation
    fit_score = ev['portfolio_fit']
    sector_display = ev.get('sector_display', 'US Equities')
    embed.add_field(
        name=f"⚖️ บทบาทในพอร์ต & หมวดหมู่ ({fit_score}/5)",
        value=(
            f"• กลุ่มอุตสาหกรรม: `{sector_display}`\n"
            "• ข้อแนะนำ: สัดส่วนรายกลุ่มอุตสาหกรรมไม่ควรเกิน 20-30% ของพอร์ต"
        ),
        inline=True
    )

    embed.set_footer(text=f"Stock Advisor • อัปเดตล่าสุด {datetime.datetime.now().strftime('%H:%M:%S')}")
    return embed, ev


def build_compare_embed(sym1, sym2):
    sym1 = config.clean_ticker(sym1)
    sym2 = config.clean_ticker(sym2)
    if not sym1 or not sym2:
        return discord.Embed(
            title="❌ ชื่อหุ้นไม่ถูกต้อง",
            description="กรุณาระบุชื่อย่อหุ้นทั้ง 2 ตัวให้ถูกต้อง เช่น `/compare NVDA AMD`",
            color=0xE74C3C
        )

    f_macro = config._fetch_executor.submit(market_data.get_cached_macro)
    f_d1 = config._fetch_executor.submit(market_data.fetch_ticker_data, sym1)
    f_d2 = config._fetch_executor.submit(market_data.fetch_ticker_data, sym2)
    macro = f_macro.result()
    d1 = f_d1.result()
    d2 = f_d2.result()

    if not d1 or not d2:
        missing = [s for s, d in ((sym1, d1), (sym2, d2)) if not d]
        return discord.Embed(
            title="❌ ข้อมูลไม่ครบถ้วน",
            description=f"ไม่สามารถเปรียบเทียบได้เนื่องจากไม่พบข้อมูลของ {', '.join(f'`{m}`' for m in missing)}",
            color=0xE74C3C
        )

    ev1 = market_data.evaluate_stock(d1, macro)
    ev2 = market_data.evaluate_stock(d2, macro)

    if ev1['score'] > ev2['score']:
        desc = f"ผลคะแนนรวม: **{sym1}** ได้คะแนนสูงกว่า ({ev1['score']} เทียบกับ {ev2['score']})"
    elif ev2['score'] > ev1['score']:
        desc = f"ผลคะแนนรวม: **{sym2}** ได้คะแนนสูงกว่า ({ev2['score']} เทียบกับ {ev1['score']})"
    else:
        desc = f"ผลคะแนนรวม: ทั้งสองตัวมีคะแนนเท่ากัน ({ev1['score']} คะแนน)"

    embed = discord.Embed(
        title=f"📊 เปรียบเทียบหุ้น: {sym1} กับ {sym2}",
        description=desc,
        color=0x9B59B6
    )

    table = ["```text"]
    table.append(f"{'หัวข้อ (Metrics)':<18} | {sym1:<10} | {sym2:<10}")
    table.append("-" * 44)
    table.append(f"{'คะแนนรวม (Score)':<18} | {ev1['score']:>4}/100    | {ev2['score']:>4}/100")
    table.append(f"{'คำแนะนำ (Verdict)':<18} | {ev1['final_action']:<10} | {ev2['final_action']:<10}")
    table.append(f"{'ราคา (Price)':<18} | ${ev1['price']:<9.2f}| ${ev2['price']:<9.2f}")
    table.append(f"{'RSI (14)':<18} | {ev1['rsi']:<10.1f}| {ev2['rsi']:<10.1f}")
    table.append(f"{'EMA Distance':<18} | {ev1['ema_dist']:<+9.1f}%| {ev2['ema_dist']:<+9.1f}%")
    table.append(f"{'Forward P/E':<18} | {str(ev1['fwd_pe']):<10} | {str(ev2['fwd_pe']):<10}")
    table.append(f"{'Dynamic PEG':<18} | {str(ev1['peg']):<10} | {str(ev2['peg']):<10}")
    table.append(f"{'Revenue Growth':<18} | {str(ev1['fund_val']['rev_growth']):<10} | {str(ev2['fund_val']['rev_growth']):<10}")
    table.append("```")

    embed.add_field(name="ตารางประเมินเปรียบเทียบ", value="\n".join(table), inline=False)
    embed.set_footer(text="เกณฑ์ซื้อปัจจุบัน: " + str(macro['hurdle']) + " คะแนน")
    return embed
