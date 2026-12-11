from scanner.sectors import SECTOR_CAPS, _to_finite

SEMI_TICKERS = set(SECTOR_CAPS["Semi"]["tickers"])
TRUE_SEMI_CAP = float(SECTOR_CAPS["Semi"]["cap"])


def apply_relative_strength(tech, macro):
    """คำนวณ Relative Strength (RS Alpha 20d) เทียบดัชนี S&P 500 และปรับคะแนนเทคนิค (รุก/รับ)"""
    if not isinstance(tech, dict) or not isinstance(macro, dict):
        return tech
    if 'ret_20d' not in tech or 'spx_ret_20d' not in macro:
        return tech
    ret_20d = float(tech.get('ret_20d', 0.0))
    spx_ret = float(macro.get('spx_ret_20d', 0.0))
    rs_alpha = round(ret_20d - spx_ret, 2)
    rs_leader = bool(rs_alpha >= 2.5 and (ret_20d > 0 or spx_ret < -1.0))
    rs_laggard = bool(rs_alpha <= -5.0 and float(tech.get('rsi', 50)) > 35)
    tech['rs_alpha'] = rs_alpha
    tech['rs_leader'] = rs_leader
    tech['rs_laggard'] = rs_laggard
    raw_sc = int(tech.get('raw_tech_score', tech.get('score', 10)))
    if rs_leader:
        raw_sc += 2
    elif rs_laggard:
        raw_sc -= 2
    tech['score'] = max(0, min(20, raw_sc))
    return tech


def compute_position_size(price, stop_loss, cash_thb, portfolio_value_usd=0.0, fx_thb=33.67, regime="Neutral"):
    """คำนวณขนาดไม้ลงทุนตามกฎ 1%-2% Portfolio Risk Rule & ATR Volatility Scaling (เกมรับมืออาชีพ)"""
    fx = float(fx_thb or 33.67)
    cash = max(0.0, float(cash_thb or 0.0))
    base_tranche = cash if cash <= 1500 else round(cash * 0.40, -1)
    if price <= 0 or cash <= 0:
        return {
            'recommended_thb': base_tranche,
            'recommended_usd': round(base_tranche / fx, 2),
            'shares': 0.0,
            'stop_pct': 0.0,
            'est_loss_thb': 0.0,
            'est_loss_usd': 0.0,
            'sizing_note': f"จัดสรรไม้แรก {base_tranche:,.0f} THB"
        }
    stop_pct = max((price - stop_loss) / price, 0.01) if (stop_loss > 0 and price > stop_loss) else 0.03
    # Volatility Scaling: หากระยะ Stop กว้างเกิน 5% ให้ลดขนาดไม้ลงตามสัดส่วนความผันผวน
    vol_scale = min(1.0, 0.05 / stop_pct)
    scaled_thb = base_tranche * vol_scale

    # 1%-2% Portfolio Equity Risk Cap (ถ้ารู้มูลค่าพอร์ตรวม)
    port_thb = max(0.0, float(portfolio_value_usd or 0.0) * fx) + cash
    if "Crisis" in str(regime):
        risk_pct = 0.0075  # ตลาดวิกฤต (VIX >= 35) คุมความเสี่ยงเข้มสุด 0.75% ต่อไม้
    elif "Risk-Off" in str(regime):
        risk_pct = 0.01    # ตลาด Risk-Off คุมความเสี่ยงต่อไม้ไม่เกิน 1.0% ของพอร์ต
    elif "Bull" in str(regime):
        risk_pct = 0.02    # ตลาด Bull อนุญาตความเสี่ยงต่อไม้ 2.0%
    else:
        risk_pct = 0.015   # ตลาด Neutral คุมความเสี่ยง 1.5%

    if port_thb > cash and port_thb > 5000:
        risk_budget_thb = max(port_thb * risk_pct, cash * 0.15 * stop_pct)
        risk_capped_thb = risk_budget_thb / stop_pct
        target_thb = min(base_tranche, scaled_thb, risk_capped_thb)
    else:
        target_thb = min(base_tranche, scaled_thb)

    rec_thb = round(target_thb, -1) if target_thb >= 100 else round(target_thb, 0)
    rec_thb = max(min(cash, 50.0), min(base_tranche, rec_thb))
    rec_usd = round(rec_thb / fx, 2)
    shares = round(rec_usd / price, 5)
    est_loss_thb = round(rec_thb * stop_pct, 0)
    est_loss_usd = round(rec_usd * stop_pct, 2)
    stop_pct_val = round(stop_pct * 100, 1)

    if rec_thb < base_tranche * 0.95:
        sizing_note = f"ปรับลดตาม Volatility/1% Risk: {rec_thb:,.0f} THB (≈ ${rec_usd:.2f} | ความเสี่ยงถ้าโดน Stop -฿{est_loss_thb:,.0f} / -{stop_pct_val}%)"
    else:
        sizing_note = f"จัดสรรตามเกณฑ์ความเสี่ยง: {rec_thb:,.0f} THB (≈ ${rec_usd:.2f} | ความเสี่ยงถ้าโดน Stop -฿{est_loss_thb:,.0f} / -{stop_pct_val}%)"

    return {
        'recommended_thb': rec_thb,
        'recommended_usd': rec_usd,
        'shares': shares,
        'stop_pct': stop_pct_val,
        'est_loss_thb': est_loss_thb,
        'est_loss_usd': est_loss_usd,
        'sizing_note': sizing_note
    }


def compute_entry_zone(tech):
    """Quantitative Entry Zone & Risk/Reward Calculator (ATR-based dynamic volatility buffers)"""
    price = tech.get('price', 0)
    ema20 = tech.get('ema20', price)
    ema50 = tech.get('ema50', price)
    ema200 = tech.get('ema200', price)
    ema_dist = tech.get('ema_dist', 0)
    atr = float(tech.get('atr') or max(price * 0.02, 0.5))
    fvg_zone = tech.get('fvg_zone')
    chandelier_stop = float(tech.get('chandelier_stop') or max(0.0, price - (2.5 * atr)))

    if -2.0 <= ema_dist <= 2.5:
        # Tier 1: In Sweetspot (near EMA20) - 2.2x ATR stop gives breathing room against normal US equity noise
        buy_low = ema20 * 0.985
        buy_high = ema20 * 1.02
        stop_loss = min(ema50 * 0.97, price - (2.2 * atr)) if ema50 < price else (price - (2.2 * atr))
        target_price = price + (3.5 * atr)
        zone_type = "ใกล้เส้น EMA20 + 🧲FVG" if tech.get('bullish_fvg') else "ใกล้เส้น EMA20"
        entry_status = "🟢 อยู่ในโซนซื้อเหมาะสม (In Sweetspot)"
        entry_advice = "ราคาอยู่ในโซนย่อตัวที่ได้เปรียบต้นทุน เข้าซื้อสะสมได้ทันที"
        playbook_note = "จังหวะย่อตัวปกติในแนวโน้มขาขึ้น ทยอยสะสมตามแผนได้"
        buy_zone_str = f"${buy_low:.2f} - ${buy_high:.2f}"
    elif ema_dist > 2.5:
        # Tier 1: Extended
        buy_low = ema20 * 0.985
        buy_high = ema20 * 1.02
        stop_loss = min(ema50 * 0.97, ema20 - (2.0 * atr)) if ema50 < ema20 else (ema20 - (2.0 * atr))
        target_price = price + (3.0 * atr)
        zone_type = "เป้าหมายย่อตัว EMA20"
        entry_status = f"🟡 วิ่งเกินจุดซื้อ (+{ema_dist:.1f}%) รอจังหวะย่อ"
        entry_advice = f"ราคาไล่ขึ้นสูง แนะนำรอราคาย่อตัวกลับมาที่ ${buy_low:.2f} - ${buy_high:.2f}"
        playbook_note = "ราคาขึ้นมาไกล ไม่ควรไล่ราคา รอให้ย่อตัวกลับเข้าหากรอบ EMA20"
        buy_zone_str = f"${buy_low:.2f} - ${buy_high:.2f}"
    else:
        # Deep Pullback / Breakdown (ema_dist < -2.0%)
        if price >= ema50 * 0.97:
            # Tier 2: Testing EMA50 Intermediate Support
            buy_low = ema50 * 0.985
            buy_high = ema50 * 1.015
            stop_loss = min(ema50 * 0.94, price - (2.2 * atr))
            target_price = max(ema20 + (2.0 * atr), price + (3.2 * atr))
            zone_type = "แนวรับ EMA50"
            entry_status = f"🟠 พักฐานลึก ({ema_dist:.1f}%) รอตั้งรับ EMA50"
            entry_advice = f"ราคาหลุด EMA20 กลายเป็นแนวต้าน แนะนำชะลอซื้อและรอดูแรงรับที่โซน EMA50 (${buy_low:.2f} - ${buy_high:.2f})"
            playbook_note = "[ถือต่อ] มีของห้ามตกใจขาย | [ช้อนซื้อ] รอราคายืน EMA50 ได้แล้วแบ่งไม้ซื้อ | [พัก] ถือเงินสดรอความนิ่ง"
            buy_zone_str = f"${buy_low:.2f} - ${buy_high:.2f}"
        elif ema200 and ema200 > 0 and price >= ema200 * 0.97:
            # Tier 3: Testing EMA200 Long-term Support
            buy_low = ema200 * 0.985
            buy_high = ema200 * 1.015
            stop_loss = min(ema200 * 0.94, price - (2.2 * atr))
            target_price = max(ema50 + (2.0 * atr), price + (3.2 * atr))
            zone_type = "แนวรับใหญ่ EMA200"
            entry_status = f"🔴 หลุดแนวรับ EMA50 ({ema_dist:.1f}%) รอรับ EMA200"
            entry_advice = f"ราคาหลุดทั้ง EMA20 และ EMA50 แนวโน้มระยะกลางเสียทรง แนะนำชะลอซื้อ รอดูแรงรับที่แนวรับใหญ่ EMA200 (${buy_low:.2f} - ${buy_high:.2f})"
            playbook_note = "[ถือต่อ] หุ้น Core ระยะยาวถือได้ | [ช้อนซื้อ] ชะลอรับมีด รอสร้างฐานที่ EMA200 | [พัก] ถือเงินสดปลอดภัยสุด"
            buy_zone_str = f"${buy_low:.2f} - ${buy_high:.2f}"
        else:
            # Tier 4: Major breakdown below EMA200
            buy_low = price * 0.92
            buy_high = price * 0.96
            stop_loss = price - (2.5 * atr)
            # หากมีสัญญาณ Capitulation / Bullish Divergence เป้าหมายรีบาวด์คือดึงกลับหา EMA20 (3.5x ATR)
            if tech.get('absorption_climax') or tech.get('bullish_divergence') or tech.get('rsi', 50) < 32:
                target_price = price + (3.5 * atr)
            else:
                target_price = price + (3.0 * atr)
            zone_type = "ชะลอซื้อ รอสร้างฐาน"
            entry_status = "🔴 เสียทรงขาลง (Breakdown)"
            entry_advice = "ราคาหลุดแนวรับสำคัญทุกเส้น แนะนำพักการลงทุน (Wait) รอราคาหยุดลงและสร้างฐานใหม่"
            playbook_note = "พักการเข้าซื้อทันที ห้ามรับมีด ถือเงินสดรอดูสถานการณ์"
            buy_zone_str = "ชะลอซื้อ (รอฐาน)"

    # BSL Sweep Trap Warning Override
    if tech.get('bsl_sweep'):
        entry_status = "⚠️ ระวังติดดอย (เกิด BSL Sweep ชนยอดดอย ห้ามไล่ราคา)"
        entry_advice = "ตรวจพบแรงเทขายกดทับหลังแทงทะลุ High 5 วัน (Liquidity Sweep) เสี่ยงพักฐานทันที ห้ามไล่ราคาเด็ดขาด"

    # Guarantee stop_loss is strictly below price and capped within realistic swing bounds (-15% floor)
    if price > 0:
        max_valid_stop = max(0.01, price - max(1.2 * atr, price * 0.02))
        min_valid_stop = max(0.01, price * 0.85)
        stop_loss = max(min_valid_stop, min(stop_loss, max_valid_stop))

    risk = max(price - stop_loss, 0.01)
    reward = max(target_price - price, 0.01)
    rr_ratio = round(reward / risk, 2)

    return {
        'buy_low': buy_low,
        'buy_high': buy_high,
        'stop_loss': stop_loss,
        'target_price': target_price,
        'rr_ratio': rr_ratio,
        'atr': atr,
        'chandelier_stop': round(chandelier_stop, 2),
        'fvg_zone': fvg_zone,
        'zone_type': zone_type,
        'entry_status': entry_status,
        'entry_advice': entry_advice,
        'playbook_note': playbook_note,
        'buy_zone_str': buy_zone_str
    }


def decide_action(ticker_sym, total_score, tech, fund_val, macro, is_etf, semi_exposure=None, sector_exposures=None):
    """กฎตัดสิน BUY/HOLD/WAIT ชุดเดียว ใช้ร่วมกันทั้ง scan_stocks และ discord_bot
    คืนค่า (hurdle, raw_action, final_action, override_applied, override_reason)"""
    hurdle = macro['hurdle']
    is_panic_regime = "Risk-Off" in str(macro.get('regime', ''))
    rsi = tech.get('rsi', 50)

    # 1. Core ETF Relief (ETF ดัชนีกว้างมีความปลอดภัยสูง)
    if is_etf:
        if is_panic_regime:
            # ในสภาวะ Panic ถ้า ETF Oversold (RSI < 40) ให้ปรับลด Hurdle เหลือ 74
            hurdle = 74 if rsi < 40 else 78
        else:
            hurdle = min(hurdle, 80)
    # 2. Blue Chip Quality Relief (หุ้นพื้นฐานเกรด A งบแกร่ง หนี้ต่ำ)
    elif is_panic_regime:
        if fund_val['fund_score'] >= 22 and fund_val['risk_score'] >= 8 and rsi < 38:
            hurdle = 80  # ผ่อนปรน Hurdle สำหรับของดีลดราคาจัด

    if total_score >= hurdle:
        raw_action = "BUY"
    elif total_score >= 65:
        raw_action = "HOLD"
    else:
        raw_action = "WAIT"

    final_action = raw_action
    override_applied = False
    override_reason = ""
    if raw_action != "BUY":
        return hurdle, raw_action, final_action, override_applied, override_reason

    price = tech.get('price', 0)
    ema50 = tech.get('ema50', 0)
    ema200 = tech.get('ema200', 0)
    is_momentum_leader = bool(tech.get('stage2_uptrend') and tech.get('rs_leader'))
    max_ema_dist = 10.0 if is_momentum_leader else 8.0
    max_rsi = 80.0 if is_momentum_leader else 75.0

    # PORTFOLIO OVERRIDE RULE (เพดานสัดส่วนรายกลุ่มจาก SECTOR_CAPS)
    exposures = sector_exposures if isinstance(sector_exposures, dict) else {}
    for cap_name, cfg in SECTOR_CAPS.items():
        raw_exp = semi_exposure if (cap_name == "Semi" and semi_exposure is not None) else exposures.get(cap_name)
        exp = _to_finite(raw_exp)
        if exp is None:
            continue
        cap_val = float(TRUE_SEMI_CAP if cap_name == "Semi" else cfg["cap"])
        tickers = SEMI_TICKERS if cap_name == "Semi" else cfg.get("tickers", ())
        sectors = cfg.get("sectors", ())
        in_group = (ticker_sym in tickers) or (not is_etf and (fund_val or {}).get("sector_raw") in sectors)
        if in_group and exp >= cap_val:
            label = cfg.get("label", cap_name)
            final_action, override_reason = "HOLD", f"{label}เกินเพดาน {cap_val * 100:.0f}%"
            break

    if not override_reason:
        # EARNINGS BLACKOUT GUARD (เกมรับ: เลี่ยงเปิดไม้เต็มก่อนประกาศงบ <= 5 วัน ป้องกันความเสี่ยง Gap ข้ามคืน)
        if (not is_etf and fund_val.get('earnings_days') is not None
              and 0 <= int(fund_val['earnings_days']) <= 5):
            final_action, override_reason = "HOLD", f"ใกล้ประกาศงบใน {int(fund_val['earnings_days'])} วัน (เลี่ยงความเสี่ยง Gap ข้ามคืน)"
        # BSL FAKEOUT OVERRIDE (ห้ามซื้อหุ้นที่กำลังติดกับดัก BSL Sweep ในโซนราคาสูง)
        elif tech.get('bsl_sweep', False) and rsi >= 65:
            final_action, override_reason = "WAIT", "เกิด BSL Sweep (ติดกับดักราคายอดดอย ห้ามไล่ราคา)"
        # BEARISH RSI DIVERGENCE OVERRIDE (เกมรับ: ราคาทำ High ใหม่แต่ RSI แผ่วลง ห้ามไล่ซื้อ)
        elif tech.get('bearish_divergence', False) and rsi >= 60:
            final_action, override_reason = "HOLD", "เกิด Bearish RSI Divergence (ราคาทำ High ใหม่แต่โมเมนตัมแผ่ว)"
        # OVEREXTENSION FILTER (ผ่อนผันถึง 10% เฉพาะ Stage 2 + RS Leader)
        elif tech.get('ema_dist', 0) > max_ema_dist:
            final_action, override_reason = "WAIT", f"ราคา Overextended ห่าง EMA20 +{tech.get('ema_dist', 0):.1f}% (เกินเกณฑ์ {max_ema_dist:.0f}%)"
        # RSI OVERBOUGHT FILTER (ผ่อนผันถึง 75 เฉพาะ Stage 2 + RS Leader)
        elif rsi >= max_rsi:
            final_action, override_reason = "HOLD", f"RSI Overbought ({rsi:.1f} >= {max_rsi:.0f} เสี่ยงย่อพักฐาน)"
        # DOWNTREND DEFENSE FILTER (ห้ามรับมีดเมื่อราคาอยู่ต่ำกว่าทั้ง EMA50 และ EMA200)
        # ข้ามเมื่อไม่มีข้อมูล EMA200 (ema200 <= 0), Core ETF, Absorption Climax หรือ RSI < 28
        elif (ema200 > 0 and price < ema50 and price < ema200
              and not is_etf and not tech.get('absorption_climax', False) and rsi >= 28):
            final_action, override_reason = "WAIT", "แนวโน้มขาลง (ราคาหลุดต่ำกว่าทั้ง EMA50 และ EMA200)"
        # ASYMMETRIC R:R GATEKEEPER (เกมรับ: ไม่เข้าเทรดหุ้นรายตัวถ้า R:R ต่ำกว่า 1.2:1)
        elif not is_etf and tech.get('atr', 0) > 0:
            ent_check = compute_entry_zone(tech)
            if ent_check.get('rr_ratio', 2.0) < 1.2:
                final_action, override_reason = "HOLD", f"R:R ต่ำกว่าเกณฑ์คุ้มเสี่ยง ({ent_check['rr_ratio']:.1f}:1 < 1.2:1)"

    override_applied = final_action != raw_action
    return hurdle, raw_action, final_action, override_applied, override_reason
