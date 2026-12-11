import datetime
import os
import sys

from scanner.scoring import SEMI_TICKERS, compute_entry_zone, compute_position_size


def determine_scan_phase() -> str:
    """
    คืนค่า 'morning' (07:00), 'prep' (20:00), หรือ 'trading' (23:00)
    1. ตรวจจาก CLI flag: --phase=morning|prep|trading หรือ --phase morning|prep|trading
    2. ตรวจจาก Environment variable: SCAN_PHASE=morning|prep|trading
    3. ตรวจจับอัตโนมัติตามเวลาประเทศไทย (UTC+7):
       - 05:00 - 11:59 -> morning (รอบเช้า 07:00 น.)
       - 17:00 - 21:59 -> prep (รอบเตรียมการ 20:00 น.)
       - อื่นๆ (22:00 - 04:59) -> trading (รอบตลาดเทรด 23:00 น.)
    """
    for arg in sys.argv[1:]:
        if arg.startswith("--phase="):
            v = arg.split("=", 1)[1].lower().strip()
            if any(x in v for x in ("07", "morn", "sum")): return "morning"
            if any(x in v for x in ("20", "prep", "plan")): return "prep"
            if any(x in v for x in ("23", "trad", "exec")): return "trading"
    for i, arg in enumerate(sys.argv):
        if arg == "--phase" and i + 1 < len(sys.argv):
            v = sys.argv[i + 1].lower().strip()
            if any(x in v for x in ("07", "morn", "sum")): return "morning"
            if any(x in v for x in ("20", "prep", "plan")): return "prep"
            if any(x in v for x in ("23", "trad", "exec")): return "trading"

    env_v = os.getenv("SCAN_PHASE", "").lower().strip()
    if env_v:
        if any(x in env_v for x in ("07", "morn", "sum")): return "morning"
        if any(x in env_v for x in ("20", "prep", "plan")): return "prep"
        if any(x in env_v for x in ("23", "trad", "exec")): return "trading"

    now_th = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    hour = now_th.hour

    if 5 <= hour < 12:
        return "morning"
    elif 17 <= hour < 22:
        return "prep"
    else:
        return "trading"


def _calc_dca_impact(h, buy_usd, total_port_usd):
    """คำนวณผลลัพธ์หลังเติมเงิน buy_usd เข้าหุ้น 1 ตัว"""
    sh = float(h.get('shares', 0))
    avg_c = float(h.get('avg_cost_usd', 0))
    old_cost = float(h.get('total_cost_usd', round(sh * avg_c, 2)))
    curr_p = float(h.get('current_price_usd', avg_c))
    old_pct = float(h.get('pnl_pct', 0))
    cur_val = float(h.get('current_value_usd') or (sh * curr_p))
    old_weight = float(h.get('weight_pct') or ((cur_val / total_port_usd * 100) if total_port_usd > 0 else 0.0))

    add_sh = buy_usd / curr_p
    new_sh = sh + add_sh
    new_cost = old_cost + buy_usd
    new_avg = new_cost / new_sh if new_sh > 0 else avg_c
    new_val = new_sh * curr_p
    new_pct = ((new_val - new_cost) / new_cost * 100) if new_cost > 0 else 0.0
    new_weight = ((cur_val + buy_usd) / (total_port_usd + buy_usd) * 100) if (total_port_usd + buy_usd) > 0 else old_weight
    return {
        'curr_p': curr_p,
        'avg_c': avg_c,
        'old_pct': old_pct,
        'old_weight': old_weight,
        'add_sh': add_sh,
        'new_avg': new_avg,
        'new_pct': new_pct,
        'new_weight': new_weight,
        'loss_reduction': new_pct - old_pct,
    }


def format_dca_simulation(portfolio_holdings, cash_thb, fx_thb=33.67, skip_symbols=(), results=None):
    """จำลองผลหลังถัวเฉลี่ย (Value-Ranked DCA Simulator) เชื่อมข้อมูลเทคนิควันนั้นกับน้ำหนักพอร์ต
    skip_symbols: หุ้นที่ติดกฎห้ามซื้อเพิ่ม (เช่น กลุ่มชิปเกินเพดาน) จะไม่ถูกแนะนำให้ถัว"""
    if not portfolio_holdings or cash_thb < 50:
        return []
    fx = float(fx_thb or 33.67)
    tranche_thb = cash_thb if cash_thb <= 1500 else round(cash_thb * 0.40, -1)
    buy_usd = round(tranche_thb / fx, 2)
    if buy_usd <= 0:
        return []

    total_port_usd = sum(
        float(h.get('current_value_usd') or (float(h.get('shares', 0)) * float(h.get('current_price_usd', 0))))
        for h in portfolio_holdings.values()
    )
    red_items = [
        (sym, h) for sym, h in portfolio_holdings.items()
        if sym not in skip_symbols
        and float(h.get('pnl_pct', 0)) < -1.0 and float(h.get('current_price_usd', 0)) > 0
    ]
    if not red_items:
        return []

    tech_by_sym = {r['ticker']: r for r in (results or []) if 'ticker' in r}
    impacts = [(sym, h, _calc_dca_impact(h, buy_usd, total_port_usd)) for sym, h in red_items]
    max_loss_red = max((imp['loss_reduction'] for _, _, imp in impacts), default=0.0)

    ranked = []
    for sym, h, imp in impacts:
        eff_score = (imp['loss_reduction'] / max_loss_red * 40.0) if max_loss_red > 0 else 0.0
        headroom_score = max(0.0, 30.0 * (1.0 - imp['old_weight'] / 20.0))
        if imp['new_weight'] > 20.0:
            headroom_score -= (imp['new_weight'] - 20.0) * 2.0

        r = tech_by_sym.get(sym)
        tech_score = 0.0
        if r:
            tech_score = (float(r.get('score', 50)) / 100.0) * 18.0
            rsi_val = float(r.get('rsi', 50))
            if rsi_val < 35:
                tech_score += 6.0
            elif rsi_val < 45:
                tech_score += 3.0
            if r.get('amd_sweep'):
                tech_score += 3.0
            if r.get('bullish_divergence'):
                tech_score += 3.0
            if r.get('bullish_fvg'):
                tech_score += 2.0
            tech_score = min(30.0, tech_score)
            if r.get('override'):
                tech_score -= 25.0

        value_score = eff_score + headroom_score + tech_score
        ranked.append((value_score, sym, h, imp, r))

    ranked.sort(key=lambda x: (-x[0], x[3]['old_pct']))

    sim_lines = [f"\n🧮 จำลองผลหลังถัวเฉลี่ยคุ้มสุดวันนี้ ({tranche_thb:,.0f} THB ≈ ${buy_usd:.2f} @ {fx:.2f} THB/USD):"]
    for idx, (_, sym, _, imp, r) in enumerate(ranked[:4], 1):
        ctx_parts = []
        if r:
            ctx_parts.append(f"คะแนน {r.get('score', 0)}")
            rsi_val = float(r.get('rsi', 0))
            rsi_tag = " Oversold" if rsi_val < 35 else (" Overbought" if rsi_val > 70 else "")
            ctx_parts.append(f"RSI {rsi_val:.1f}{rsi_tag}")
            if r.get('override'):
                ctx_parts.append("⚠️ติดล็อก")
            elif r.get('amd_sweep'):
                ctx_parts.append("🔥AMD")
            elif r.get('bullish_divergence'):
                ctx_parts.append("⚡Div")
        ctx_str = f" | {' | '.join(ctx_parts)}" if ctx_parts else ""
        sim_lines.append(
            f"  {idx}. ถัว {sym:<5} (@ ${imp['curr_p']:.2f}{ctx_str}): ได้เพิ่ม +{imp['add_sh']:.5f} หุ้น | "
            f"ทุนเฉลี่ยลด ${imp['avg_c']:.2f} -> ${imp['new_avg']:.2f} | "
            f"ขาดทุนลดจาก {imp['old_pct']:.2f}% เหลือ {imp['new_pct']:.2f}% | "
            f"พอร์ต {imp['old_weight']:.1f}% -> {imp['new_weight']:.1f}%"
        )

    _, top_sym, _, top_imp, top_r = ranked[0]
    zone_str = (top_r.get('entry_info') or {}).get('buy_zone_str') if top_r else None
    zone_note = f" | โซนตั้งรับวันนี้: {zone_str}" if zone_str else ""
    sim_lines.append(
        f"  💡 โฟกัส 100% ({top_sym}): เติม ${buy_usd:.2f} ({tranche_thb:,.0f} THB) -> "
        f"ขาดทุนเหลือ {top_imp['new_pct']:.2f}% | พอร์ต {top_imp['old_weight']:.1f}% -> {top_imp['new_weight']:.1f}%{zone_note}"
    )

    if len(ranked) >= 2:
        half_usd = round(buy_usd / 2, 2)
        if half_usd > 0:
            _, s1, h1, _, _ = ranked[0]
            _, s2, h2, _, _ = ranked[1]
            i1 = _calc_dca_impact(h1, half_usd, total_port_usd)
            i2 = _calc_dca_impact(h2, half_usd, total_port_usd)
            sim_lines.append(
                f"  ⚖️ แบ่ง 2 ไม้ (50/50): {s1} ขาดทุนเหลือ {i1['new_pct']:.2f}% (พอร์ต {i1['new_weight']:.1f}%) + "
                f"{s2} ขาดทุนเหลือ {i2['new_pct']:.2f}% (พอร์ต {i2['new_weight']:.1f}%)"
            )
    return sim_lines


def _describe_macro_plain(macro):
    """สรุปบรรยากาศตลาดและดอกเบี้ยพันธบัตรเป็นภาษาคนอ่านง่าย"""
    regime = macro['regime']
    vix = macro['vix']
    y10 = macro['10y_yield']

    if regime == 'Risk-On (Bull)':
        m_desc = f"🟢 ขาขึ้นสดใส (Risk-On) — ตลาดคึกคัก ไม่ค่อยผันผวน (VIX {vix:.1f}) บรรยากาศเอื้อต่อการลงทุน"
    elif 'Neutral' in regime:
        m_desc = f"🟡 ทรงตัว/แกว่งออกข้าง (Neutral/Sideway) — ตลาดยังรอดูทิศทาง ผันผวนปานกลาง (VIX {vix:.1f})"
    else:
        m_desc = f"🔴 ตลาดผันผวน/ระวังตัว (Risk-Off) — คนกลัวความเสี่ยง (VIX {vix:.1f}) ช่วงนี้เน้นปลอดภัย อย่าเพิ่งรีบไล่ซื้อ"

    if y10 < 4.5:
        y_status = f"ปกติ ({y10:.2f}%)"
    elif y10 < 5.0:
        y_status = f"เริ่มสูง ({y10:.2f}%) กดดันหุ้นเทคนิดหน่อย"
    else:
        y_status = f"สูงมาก ({y10:.2f}%) ระวังหุ้นแพงโดนเทขาย"

    return m_desc, y_status


def generate_morning_report(results, macro, portfolio_holdings, cash_thb, semi_exposure, semi_cap, now_str):
    """07:00 น. - สรุปภาพรวมตลาดและพอร์ตแบบอ่านง่าย (ไม่ใช่คำแนะนำซื้อ)"""
    m_desc, y_status = _describe_macro_plain(macro)
    semi_status = "🔒 เต็มเพดานแล้ว ห้ามซื้อเพิ่ม" if semi_exposure >= semi_cap else "✅ ยังปกติ"

    lines = []
    lines.append(f"🌅 เช็กตลาดเมื่อคืน ({now_str} - ตลาดสหรัฐฯ ปิดแล้ว)")
    lines.append(f"• ภาพรวมตลาด: {m_desc}")
    lines.append(f"• ดอกเบี้ยพันธบัตร 10 ปี: {y_status}")
    lines.append(f"• เงินสดในพอร์ต: {cash_thb:,.1f} THB")
    lines.append(f"• หุ้นกลุ่มชิป (Semi): {semi_exposure * 100:.1f}% / เพดาน {semi_cap * 100:.0f}% ({semi_status})\n")
    lines.append("────────────────────────────────────────")

    # 1. Watchlist Trend Health (No Buy signals!)
    lines.append("👀 ภาพรวมหุ้นที่ตามดู (ดูทรงกราฟเฉย ๆ ยังไม่ใช่สัญญาณซื้อ):")
    for r in results:
        sym = r['ticker']
        p = r['price']
        rsi = r['rsi']
        ema_dist = r['ema_dist']
        ema20 = r.get('ema20', 0)
        ema50 = r.get('ema50', 0)

        if p > ema20 > ema50:
            trend_str = "📈 ขาขึ้นสวย"
        elif p > ema50:
            trend_str = "🔄 ย่อตัวใกล้แนวรับ"
        else:
            trend_str = "📉 ยังอ่อนแรง รอตั้งฐาน"

        notes = []
        if r.get('amd_sweep'):
            notes.append("🔥มีแรงซื้อสวนจากข้างล่าง")
        if r.get('bsl_sweep'):
            notes.append("⚠️ติดต้านด้านบน")
        if rsi < 35:
            notes.append("ลงลึกมาก (Oversold)")
        elif rsi > 70:
            notes.append("ขึ้นแรงเกินไป (Overbought)")

        note_str = f" | {', '.join(notes)}" if notes else ""
        lines.append(f"  • {sym:<5}: {trend_str} | ${p:.2f} (ห่างเส้น 20 วัน {ema_dist:+.1f}%) | RSI {rsi:.1f}{note_str}")

    # 2. Personal Portfolio Status
    if portfolio_holdings:
        exact_c = sum(float(h.get('shares', 0)) * float(h.get('avg_cost_usd', 0)) for h in portfolio_holdings.values())
        total_c = round(exact_c, 2) if exact_c > 0 else sum(h.get('total_cost_usd', 0) for h in portfolio_holdings.values())
        total_v = round(sum(h.get('current_value_usd', 0) for h in portfolio_holdings.values()), 2)
        tot_pnl = round(total_v - total_c, 2)
        tot_pnl_pct = (tot_pnl / total_c * 100) if total_c > 0 else 0
        pnl_sign = "+" if tot_pnl >= 0 else ""
        lines.append("\n💼 สรุปภาพรวมพอร์ตโฟลิโอของคุณ (Dime! Portfolio):")
        lines.append(f"  • ลงเงินไป: ${total_c:,.2f} | มูลค่าตอนนี้: ${total_v:,.2f} | กำไร/ขาดทุน: {pnl_sign}${tot_pnl:.2f} ({pnl_sign}{tot_pnl_pct:.2f}%)")
        for sym, h in portfolio_holdings.items():
            s_pnl = h.get('pnl_usd', 0)
            s_pct = h.get('pnl_pct', 0)
            s_sign = "+" if s_pnl >= 0 else ""
            avg_c = float(h.get('avg_cost_usd', 0))
            avg_c_str = f"{avg_c:.4f}".rstrip('0').rstrip('.')
            if '.' not in avg_c_str or len(avg_c_str.split('.')[1]) < 2:
                avg_c_str = f"{avg_c:.2f}"
            tot_c_item = float(h.get('total_cost_usd', round(float(h.get('shares', 0)) * avg_c, 2)))
            sh_str = f"{float(h.get('shares', 0)):.7f}".rstrip('0').rstrip('.')
            cur_v = float(h.get('current_value_usd', 0))
            lines.append(
                f"    {sym:<5}: ทุน ${tot_c_item:.2f} (${avg_c_str} x {sh_str} หุ้น) | ตอนนี้ ${cur_v:.2f} ({h.get('weight_pct', 0):.1f}% ของพอร์ต) | {s_sign}${s_pnl:.2f} ({s_sign}{s_pct:.2f}%)"
            )
        lines.extend(format_dca_simulation(portfolio_holdings, cash_thb, macro.get('fx_thb', 33.67), skip_symbols=SEMI_TICKERS if semi_exposure >= semi_cap else (), results=results))

    lines.append("\n📌 สรุปสั้น ๆ รอบเช้า (07:00 น.):")
    lines.append("  • ตลาดปิดแล้ว รอบนี้แค่ดูภาพรวมเฉย ๆ ยังไม่ได้สั่งซื้ออะไร")
    lines.append("  • เดี๋ยวรอบค่ำก่อนตลาดเปิด (20:00 น.) ค่อยมาดูแผนตั้งรับอีกที")
    return "\n".join(lines)


def generate_prep_report(results, macro, portfolio_holdings, cash_thb, semi_exposure, semi_cap, now_str):
    """20:00-21:00 น. - เตรียมตัวก่อนตลาดสหรัฐฯ เปิดแบบอ่านง่าย"""
    m_desc, y_status = _describe_macro_plain(macro)
    first_tranche = cash_thb if cash_thb <= 1500 else round(cash_thb * 0.40, -1)
    tranche_desc = f"ลงได้เต็มก้อน {first_tranche:,.0f} THB" if cash_thb <= 1500 else f"แบ่งไม้แรก 40%: {first_tranche:,.0f} THB"
    semi_status = "🔒 เต็มเพดานแล้ว ห้ามซื้อเพิ่ม" if semi_exposure >= semi_cap else "✅ ยังปกติ"

    lines = []
    lines.append(f"🎯 เตรียมตัวก่อนตลาดสหรัฐฯ เปิด ({now_str})")
    lines.append(f"• ตลาดสหรัฐฯ กำลังจะเปิด (เวลา 20:30 / 21:30 น.)")
    lines.append(f"• ภาพรวมตลาด: {m_desc}")
    lines.append(f"• ดอกเบี้ยพันธบัตร 10 ปี: {y_status} | เกณฑ์คะแนนซื้อคืนนี้: {macro['hurdle']} คะแนน")
    lines.append(f"• เงินสดพร้อมใช้: {cash_thb:,.1f} THB ({tranche_desc})")
    lines.append(f"• หุ้นกลุ่มชิป (Semi): {semi_exposure * 100:.1f}% / เพดาน {semi_cap * 100:.0f}% ({semi_status})\n")
    lines.append("────────────────────────────────────────")

    # Candidates ready for BUY
    tot_port_usd = sum(float(h.get('current_value_usd', 0)) for h in (portfolio_holdings or {}).values())
    fx_val = float(macro.get('fx_thb', 33.67))
    candidates = [r for r in results if r['score'] >= r.get('hurdle', macro['hurdle']) and not r['override']]
    lines.append("🎯 ตัวน่าสนใจคืนนี้ (ผ่านเกณฑ์พร้อมเข้าซื้อ):")
    if candidates:
        lines.append("  (ตัวที่คะแนนถึงเกณฑ์แล้ว ลองดูกรอบราคาตั้งรับไว้ล่วงหน้า)")
        for c in candidates:
            tags = []
            if c.get('rs_leader'): tags.append(f"👑RS+{c.get('rs_alpha', 0):+.1f}%")
            if c.get('stage2_uptrend'): tags.append("🚀Stage2")
            if c.get('volume_dryup'): tags.append("💧VDU")
            if c.get('ttm_squeeze'): tags.append("🔋Squeeze")
            if c.get('bullish_fvg'): tags.append("🧲FVG")
            if c.get('bullish_divergence'): tags.append("⚡BullDiv")
            if c.get('amd_sweep'): tags.append("🔥AMD")
            tag_str = f" [{' | '.join(tags)}]" if tags else ""
            ent = c.get('entry_info') or compute_entry_zone(c)
            pos = compute_position_size(c['price'], ent['stop_loss'], cash_thb, tot_port_usd, fx_val, macro.get('regime', 'Neutral'))
            fvg_note = f" | โซน FVG: ${ent['fvg_zone'][0]:.2f}-${ent['fvg_zone'][1]:.2f}" if ent.get('fvg_zone') else ""
            lines.append(f"  ▶ {c['ticker']}: คะแนน {c['score']}/100{tag_str}")
            lines.append(f"    - ราคาตอนนี้ ${c['price']:.2f} | RSI {c['rsi']:.1f} | แกว่งเฉลี่ยวันละ ${c.get('atr', 0):.2f}{fvg_note}")
            if c.get('ema20', 0) > 0:
                lines.append(f"    - แนวรับสำคัญ (เส้น 20 วัน): ${c['ema20']:.2f} (ห่าง {c['ema_dist']:+.1f}%)")
            lines.append(f"    - โซนตั้งรับ: {ent['buy_zone_str']} ({pos['sizing_note']})")
            lines.append(f"    - จุดยอมแพ้ (Cut Loss): ${ent['stop_loss']:.2f} | เป้าขาย: ${ent['target_price']:.2f} (คุ้มค่า {ent['rr_ratio']:.1f} เท่า) | 🛡️จุดตามล็อกกำไร: ${ent.get('chandelier_stop', 0):.2f}")
    else:
        lines.append("  🟡 คืนนี้ยังไม่มีตัวไหนเข้าเกณฑ์น่าซื้อ")
        lines.append(f"     แนะนำถือเงินสด {cash_thb:,.1f} THB รอดูตลาดเปิดก่อน อย่าเพิ่งรีบ")

    # Overrides / Warnings
    overrides = [r for r in results if r['override']]
    if overrides or semi_exposure >= semi_cap:
        lines.append("\n⚠️ ตัวที่ติดล็อก/ข้อควรระวังคืนนี้:")
        for o in overrides:
            reason = o.get('override_reason', 'เงื่อนไขคุมความเสี่ยง')
            lines.append(f"  • {o['ticker']}: ติดล็อก ({reason}) — ห้ามไล่ซื้อตอนตลาดเปิด")
        if semi_exposure >= semi_cap:
            lines.append(f"  • กลุ่มชิป (Semi) เต็มเพดานแล้ว ({semi_exposure*100:.1f}%) — คืนนี้ห้ามซื้อกลุ่มชิปเพิ่ม")

    # Scoreboard
    lines.append("\n📋 คะแนนหุ้นทั้งหมดที่ตามดู:")
    for r in results:
        status_tag = "พร้อมซื้อ" if r['score'] >= r.get('hurdle', macro['hurdle']) and not r['override'] else ("ติดล็อก" if r['override'] else ("รอดู" if r['score'] >= 65 else "ข้ามก่อน"))
        status_emoji = "🟢" if status_tag == "พร้อมซื้อ" else ("⚠️" if status_tag == "ติดล็อก" else ("🟡" if status_tag == "รอดู" else "⚪"))
        badges = []
        if r.get('rs_leader'): badges.append("👑RS+")
        elif r.get('rs_laggard'): badges.append("🐌Lag")
        if r.get('stage2_uptrend'): badges.append("🚀S2")
        if r.get('volume_dryup'): badges.append("💧VDU")
        if r.get('ttm_squeeze'): badges.append("🔋Sqz")
        if r.get('bullish_fvg'): badges.append("🧲FVG")
        if r.get('bullish_divergence'): badges.append("⚡Div")
        if r.get('bearish_divergence'): badges.append("⚠️BearDiv")
        if r.get('amd_sweep'): badges.append("🔥AMD")
        if r.get('bsl_sweep'): badges.append("⚠️BSL")
        badge_str = f" {' '.join(badges)}" if badges else ""
        lines.append(
            f"  {status_emoji} {r['ticker']:<5} : {status_tag:<8} (คะแนน {r['score']:>2}/100, RSI {r['rsi']:>4.1f}{badge_str})"
        )

    if portfolio_holdings:
        lines.extend(format_dca_simulation(portfolio_holdings, cash_thb, macro.get('fx_thb', 33.67), skip_symbols=SEMI_TICKERS if semi_exposure >= semi_cap else (), results=results))

    lines.append("\n📌 สรุปสั้น ๆ รอบค่ำ:")
    lines.append("  • เช็กราคาก่อนตลาดเปิด ถ้าตัวไหนเข้าโซนค่อยตั้ง Limit Order รอไว้")
    lines.append("  • เดี๋ยว 23:00 น. บอทจะสแกนหาสัญญาณซื้อจริงให้อีกที")
    return "\n".join(lines)


def generate_trading_report(results, macro, portfolio_holdings, cash_thb, semi_exposure, semi_cap, now_str):
    """23:00 น. - เหมือนเดิม (Active Trading & Execution Scan)"""
    report_lines = []
    report_lines.append(f"📊 รายงานวิเคราะห์หุ้นและแจ้งเตือนประจำวัน ({now_str})")
    report_lines.append(f"• Macro Regime: {macro['regime']} (VIX: {macro['vix']:.1f}, 10Y: {macro['10y_yield']:.2f}%)")
    report_lines.append(f"• เกณฑ์คะแนนซื้อ (Hurdle): {macro['hurdle']} คะแนน")
    semi_status = f"🔒 ล็อกห้ามเพิ่ม Semi" if semi_exposure >= semi_cap else "✅ ปกติ"
    report_lines.append(f"• สถานะ Semi Concentration: {semi_exposure * 100:.1f}% (เพดาน {semi_cap * 100:.0f}% -> {semi_status})")
    first_tranche = cash_thb if cash_thb <= 1500 else round(cash_thb * 0.40, -1)
    tranche_desc = f"จัดสรรเต็มจำนวน (ยอดน้อย): {first_tranche:,.0f} THB" if cash_thb <= 1500 else f"ขนาดไม้แรก 40%: {first_tranche:,.0f} THB"
    report_lines.append(f"• เงินสดรอจัดสรร: {cash_thb:,} THB ({tranche_desc})\n")
    report_lines.append("────────────────────────────────────────")

    buys = [r for r in results if r['final_action'] == 'BUY']
    top_buys = [buys[0]] if buys else []
    tot_port_usd = sum(float(h.get('current_value_usd', 0)) for h in (portfolio_holdings or {}).values())
    fx_val = float(macro.get('fx_thb', 33.67))
    if top_buys:
        top_b = top_buys[0]
        report_lines.append("🟢 หุ้น/ETF แนะนำซื้อที่ดีที่สุด (Top Pick) วันนี้:")
        tags = []
        if top_b.get('rs_leader'): tags.append(f"👑RS+{top_b.get('rs_alpha', 0):+.1f}%")
        if top_b.get('stage2_uptrend'): tags.append("🚀Stage2")
        if top_b.get('volume_dryup'): tags.append("💧VDU")
        if top_b.get('ttm_squeeze'): tags.append("🔋Squeeze")
        if top_b.get('bullish_fvg'): tags.append("🧲FVG")
        if top_b.get('bullish_divergence'): tags.append("⚡BullDiv")
        if top_b.get('amd_sweep'): tags.append("🔥AMD")
        tag_str = f" [{' | '.join(tags)}]" if tags else ""
        ent = top_b.get('entry_info') or compute_entry_zone(top_b)
        pos = compute_position_size(top_b['price'], ent['stop_loss'], cash_thb, tot_port_usd, fx_val, macro.get('regime', 'Neutral'))
        report_lines.append(
            f"  ▶ {top_b['ticker']}: คะแนน {top_b['score']}/100{tag_str} | ราคา ${top_b['price']:.2f} "
            f"| RSI: {top_b['rsi']:.1f} | EMA Distance: {top_b['ema_dist']:+.1f}%\n"
            f"    - ขนาดไม้แนะนำ (Risk Sizing): {pos['sizing_note']}\n"
            f"    - กรอบราคาเข้าซื้อ: {ent['buy_zone_str']} | Cut-Loss: ${ent['stop_loss']:.2f} | เป้าหมาย: ${ent['target_price']:.2f} (R:R {ent['rr_ratio']:.1f}:1) | 🛡️Trailing Stop: ${ent.get('chandelier_stop', 0):.2f}"
        )
    else:
        report_lines.append("🟡 วันนี้ยังไม่มีตัวที่เข้าเงื่อนไข BUY (แนะนำ WAIT หรือถือเงินสดรอ)")

    # Show overrides if any
    overrides = [r for r in results if r['override']]
    if overrides:
        report_lines.append("\n⚠️ โดนล็อกด้วยกฎ Portfolio Override (คะแนนถึงแต่ห้ามซื้อเพิ่ม):")
        for o in overrides:
            reason = o.get('override_reason', 'เงื่อนไขคุมความเสี่ยง')
            report_lines.append(f"  • {o['ticker']}: คะแนน {o['score']}/100 (ผล: {o['final_action']} เพราะ {reason})")

    report_lines.append("\n📋 สรุปคะแนนทุกตัวใน Watchlist:")
    for r in results:
        status_emoji = "🟢" if r['final_action'] == 'BUY' else ("🟡" if r['final_action'] == 'HOLD' else "⚪")
        badges = []
        if r.get('rs_leader'): badges.append("👑RS+")
        elif r.get('rs_laggard'): badges.append("🐌Lag")
        if r.get('stage2_uptrend'): badges.append("🚀S2")
        if r.get('volume_dryup'): badges.append("💧VDU")
        if r.get('ttm_squeeze'): badges.append("🔋Sqz")
        if r.get('bullish_fvg'): badges.append("🧲FVG")
        if r.get('bullish_divergence'): badges.append("⚡Div")
        if r.get('bearish_divergence'): badges.append("⚠️BearDiv")
        if r.get('amd_sweep'): badges.append("🔥AMD")
        if r.get('bsl_sweep'): badges.append("⚠️BSL")
        badge_str = f" {' '.join(badges)}" if badges else ""
        report_lines.append(
            f"  {status_emoji} {r['ticker']:<5} : {r['final_action']:<4} (คะแนน {r['score']:>2}/100, RSI {r['rsi']:>4.1f}{badge_str})"
        )

    # Show personal portfolio holdings if available
    if portfolio_holdings:
        exact_c = sum(float(h.get('shares', 0)) * float(h.get('avg_cost_usd', 0)) for h in portfolio_holdings.values())
        total_c = round(exact_c, 2) if exact_c > 0 else sum(h.get('total_cost_usd', 0) for h in portfolio_holdings.values())
        total_v = round(sum(h.get('current_value_usd', 0) for h in portfolio_holdings.values()), 2)
        tot_pnl = round(total_v - total_c, 2)
        tot_pnl_pct = (tot_pnl / total_c * 100) if total_c > 0 else 0
        pnl_sign = "+" if tot_pnl >= 0 else ""
        report_lines.append("\n💼 ข้อมูลต้นทุนและพอร์ตของคุณ (Dime! Portfolio):")
        report_lines.append(f"  • ต้นทุนรวม: ${total_c:,.2f} | มูลค่า: ${total_v:,.2f} | รวม: {pnl_sign}${tot_pnl:.2f} ({pnl_sign}{tot_pnl_pct:.2f}%)")
        for sym, h in portfolio_holdings.items():
            s_pnl = h.get('pnl_usd', 0)
            s_pct = h.get('pnl_pct', 0)
            s_sign = "+" if s_pnl >= 0 else ""
            avg_c = float(h.get('avg_cost_usd', 0))
            avg_c_str = f"{avg_c:.4f}".rstrip('0').rstrip('.')
            if '.' not in avg_c_str or len(avg_c_str.split('.')[1]) < 2:
                avg_c_str = f"{avg_c:.2f}"
            tot_c_item = float(h.get('total_cost_usd', round(float(h.get('shares', 0)) * avg_c, 2)))
            sh_str = f"{float(h.get('shares', 0)):.7f}".rstrip('0').rstrip('.')
            cur_v = float(h.get('current_value_usd', 0))
            report_lines.append(
                f"    {sym:<5}: ทุนรวม ${tot_c_item:.2f} (ทุน/หุ้น ${avg_c_str} x {sh_str} หุ้น) | มูลค่า ${cur_v:.2f} (พอร์ต {h.get('weight_pct', 0):.1f}%) | P/L {s_sign}${s_pnl:.2f} ({s_sign}{s_pct:.2f}%)"
            )
        report_lines.extend(format_dca_simulation(portfolio_holdings, cash_thb, macro.get('fx_thb', 33.67), skip_symbols=SEMI_TICKERS if semi_exposure >= semi_cap else (), results=results))

    return "\n".join(report_lines)
