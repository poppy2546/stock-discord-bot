import datetime
import math

import numpy as np
import pandas as pd
import yfinance as yf

from scanner.data_fetcher import _retry_call, get_session

MACRO_TICKERS = ['^GSPC', '^NDX', '^VIX', '^TNX', 'THB=X']  # SP500, Nasdaq, VIX, 10Y Yield, USD/THB


def calculate_technical(df):
    if df is None or not isinstance(df, pd.DataFrame) or df.empty or 'Close' not in df.columns:
        return {}
    df = df.copy()
    df['Close'] = pd.to_numeric(df['Close'], errors='coerce')
    df = df.dropna(subset=['Close'])
    df = df[df['Close'] > 0]
    if len(df) < 50:
        return {}
    close = df['Close']
    volume = pd.to_numeric(df['Volume'], errors='coerce').fillna(0) if 'Volume' in df.columns else pd.Series(0.0, index=df.index)

    # EMAs
    ema20 = close.ewm(span=20, adjust=False).mean().iloc[-1]
    ema50 = close.ewm(span=50, adjust=False).mean().iloc[-1]
    # EMA200 ต้องมีข้อมูลอย่างน้อย 200 แท่ง ถ้าไม่ถึงให้เป็น 0.0 (= ไม่มีข้อมูล) แทนการยืมค่า EMA50
    ema200 = close.ewm(span=200, adjust=False).mean().iloc[-1] if len(df) >= 200 else 0.0
    curr_price = close.iloc[-1]
    if not (math.isfinite(ema20) and ema20 != 0 and math.isfinite(curr_price)):
        return {}

    # EMA Distance
    ema_dist = ((curr_price - ema20) / ema20) * 100

    # RSI (14) - Wilder's smoothing (ตรงกับ TradingView / Yahoo)
    delta = close.diff()
    gain = (delta.where(delta > 0, 0)).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0)).ewm(alpha=1/14, adjust=False).mean()
    last_gain = float(gain.iloc[-1])
    last_loss = float(loss.iloc[-1])
    if last_gain == 0.0 and last_loss == 0.0:
        rsi = 50.0  # flat price -> neutral RSI
    elif last_loss == 0.0:
        rsi = 100.0
    else:
        rs = last_gain / last_loss
        rsi = 100 - (100 / (1 + rs))

    # MACD
    ema12 = close.ewm(span=12, adjust=False).mean()
    ema26 = close.ewm(span=26, adjust=False).mean()
    macd_line = ema12 - ema26
    signal_line = macd_line.ewm(span=9, adjust=False).mean()
    macd_val = macd_line.iloc[-1]
    sig_val = signal_line.iloc[-1]

    # RVOL (20)
    avg_vol20 = volume.rolling(window=20).mean().iloc[-1]
    rvol = volume.iloc[-1] / (avg_vol20 + 1e-9)

    # Candle geometry & wicks
    candle_range = 0.0
    lower_wick = 0.0
    upper_wick = 0.0
    wick_ratio = 0.0
    upper_wick_ratio = 0.0
    if len(df) >= 6 and 'Low' in df.columns and 'High' in df.columns:
        curr_low = float(df['Low'].iloc[-1])
        curr_high = float(df['High'].iloc[-1])
        candle_range = curr_high - curr_low
        open_col = df['Open'] if 'Open' in df.columns else close
        curr_open = float(open_col.iloc[-1])
        lower_wick = min(curr_open, float(curr_price)) - curr_low
        wick_ratio = lower_wick / (candle_range + 1e-9)
        upper_wick = curr_high - max(curr_open, float(curr_price))
        upper_wick_ratio = upper_wick / (candle_range + 1e-9)

    # ATR (14) - Average True Range สำหรับคำนวณ Volatility, Stop Loss และ Profit Target
    high_col = df['High'] if 'High' in df.columns else close
    low_col = df['Low'] if 'Low' in df.columns else close
    prev_c = close.shift(1)
    tr = pd.concat([
        high_col - low_col,
        (high_col - prev_c).abs(),
        (low_col - prev_c).abs()
    ], axis=1).max(axis=1)
    atr = float(tr.ewm(alpha=1/14, adjust=False).mean().iloc[-1])

    # Bollinger Bands (20, 2)
    rolling_mean20 = close.rolling(window=20).mean()
    rolling_std20 = close.rolling(window=20).std()
    upper_bb = rolling_mean20.iloc[-1] + (2 * rolling_std20.iloc[-1])
    lower_bb = rolling_mean20.iloc[-1] - (2 * rolling_std20.iloc[-1])
    percent_b = (curr_price - lower_bb) / ((upper_bb - lower_bb) + 1e-9)

    # Volume Climax / Absorption Wick (ดักจับแรงซื้อสถาบันเมื่อมีแรงเทขายสะเด็ดน้ำ)
    absorption_climax = bool(rvol >= 1.5 and wick_ratio >= 0.35)

    # 1. Volume Dry-Up (Minervini VDU): วอลุ่มแห้งขณะย่อตัวในโซน Sweetspot สะท้อนแรงขายแห้ง
    volume_dryup = bool(-2.5 <= ema_dist <= 2.5 and rvol <= 0.70)

    # 2. Minervini Stage 2 Uptrend: เรียงตัว EMA20 > EMA50 > EMA200, EMA50 ชันขึ้น, เกาะใกล้ High 52w
    ema50_s = close.ewm(span=50, adjust=False).mean()
    ema50_slope_up = bool(ema50 >= float(ema50_s.iloc[-10])) if len(df) >= 60 else True
    high_52w = float(high_col.rolling(window=min(len(df), 252)).max().iloc[-1])
    near_52w_high = bool((high_52w - curr_price) / (high_52w + 1e-9) <= 0.25)
    stage2_uptrend = bool(curr_price > ema20 > ema50 and (ema200 == 0.0 or ema50 > ema200) and ema50_slope_up and near_52w_high)

    # 3. Bullish / Bearish RSI Divergence: ตรวจเทียบราคา (Low/High + Close) และจุด Peak/Trough ของ RSI รอบ 14 วัน
    bullish_divergence = False
    bearish_divergence = False
    if len(df) >= 20:
        rsi_series = 100 - (100 / (1 + (gain / (loss + 1e-9))))
        prior_close = close.iloc[-14:-3]
        prior_low_s = low_col.iloc[-14:-3]
        prior_high_s = high_col.iloc[-14:-3]
        prior_rsi_s = rsi_series.iloc[-14:-3]
        curr_low_val = float(low_col.iloc[-1])
        curr_high_val = float(high_col.iloc[-1])
        if rsi < 45:
            min_prior_p = float(prior_close.min())
            min_prior_lo = float(prior_low_s.min())
            idx_prior = prior_low_s.idxmin()
            loc_idx = rsi_series.index.get_loc(idx_prior)
            win_lo = max(0, loc_idx - 1)
            win_hi = min(len(rsi_series), loc_idx + 2)
            prior_rsi = float(rsi_series.iloc[win_lo:win_hi].min())
            if (float(curr_price) < min_prior_p or curr_low_val < min_prior_lo) and rsi > prior_rsi + 1.5:
                bullish_divergence = True
        elif rsi > 60:
            max_prior_p = float(prior_close.max())
            max_prior_hi = float(prior_high_s.max())
            idx_prior_hi = prior_high_s.idxmax()
            loc_idx_hi = rsi_series.index.get_loc(idx_prior_hi)
            win_lo_hi = max(0, loc_idx_hi - 1)
            win_hi_hi = min(len(rsi_series), loc_idx_hi + 2)
            prior_hi_rsi = float(rsi_series.iloc[win_lo_hi:win_hi_hi].max())
            if (float(curr_price) > max_prior_p or curr_high_val > max_prior_hi) and rsi < prior_hi_rsi - 2.0:
                bearish_divergence = True

    # 4. Institutional Distribution Penalty: หลุด EMA20 แต่วอลุ่มเทขายมหาศาล ไร้แรงรับ
    distribution_day = bool(ema_dist < -2.0 and rvol >= 1.8 and wick_ratio < 0.25)

    # 5. TTM Volatility Squeeze (Bollinger Bands บีบตัวใน Keltner Channels 1.5 ATR รอระเบิดทิศทาง)
    upper_kc = ema20 + (1.5 * atr)
    lower_kc = ema20 - (1.5 * atr)
    ttm_squeeze = bool(
        candle_range > 0 and upper_bb < upper_kc and lower_bb > lower_kc
        and curr_price >= ema20 and (macd_val > sig_val or rsi >= 50)
    )

    # 6. Bullish Fair Value Gap (FVG / Institutional Imbalance Support ในรอบ 10 แท่งล่าสุด)
    bullish_fvg = False
    fvg_zone = None
    if len(df) >= 10 and 'Low' in df.columns and 'High' in df.columns:
        lows_arr = df['Low'].values
        highs_arr = df['High'].values
        closes_arr = close.values
        n_bars = len(df)
        for idx in range(n_bars - 1, max(n_bars - 9, 1), -1):
            gap_lo = float(highs_arr[idx - 2])
            gap_hi = float(lows_arr[idx])
            if gap_hi > gap_lo * 1.002:
                # ตรวจว่าแท่งถัดมาไม่ปิดหลุดกรอบล่างของ FVG และราคาปัจจุบันกำลังย่อทดสอบหรือเกาะเหนือ FVG
                subsequent_closes = closes_arr[idx:]
                if float(np.min(subsequent_closes)) >= gap_lo * 0.995 and (gap_lo * 0.995 <= float(curr_price) <= gap_hi * 1.03):
                    bullish_fvg = True
                    fvg_zone = (round(gap_lo, 2), round(gap_hi, 2))
                    break

    # 7. Chandelier Trailing Stop (22-day High - 2.5x ATR สำหรับล็อกกำไรขาขึ้น)
    high_22d = float(high_col.rolling(window=min(len(df), 22)).max().iloc[-1])
    chandelier_stop = round(max(0.0, high_22d - (2.5 * atr)), 2)

    # 8. 20-day Return (%) สำหรับคำนวณ Relative Strength (RS Alpha) เทียบตลาด S&P 500
    ret_20d = float(((curr_price / close.iloc[-21]) - 1.0) * 100.0) if len(close) >= 21 else 0.0

    # Score Technical (Max 20, calibrated to avoid score saturation)
    score = 0
    # 1. Core Trend (0 to 6)
    if curr_price > ema20 > ema50:
        score += 6
    elif curr_price > ema50:
        score += 4
    elif ema200 > 0 and curr_price > ema200:
        score += 2
    else:
        # Deep oversold rebound potential
        if rsi < 32:
            score += 2  # Rebound floor candidate
        else:
            score += 0

    # 2. EMA Distance / Pullback Timing (-3 to +3)
    if ema_dist > 9.0:
        score -= 3  # Overextended chase penalty
    elif -2.0 <= ema_dist <= 3.0:
        score += 3  # Good entry zone on pullback
    elif ema_dist < -7.0 and rsi < 32:
        score += 2  # Extreme oversold pullback zone
    else:
        score += 1

    # 3. RSI Momentum / Mean-Reversion (0 to +3)
    if 50 <= rsi <= 68:
        score += 3  # Strong momentum sweetspot
    elif rsi < 30:
        score += 3  # Deep Oversold Panic Discount
    elif rsi < 40:
        score += 2  # Oversold pullback
    elif 40 <= rsi < 50:
        score += 1  # Basing
    elif rsi > 70:
        score += 0  # Overbought (no bonus)
    else:
        score += 1

    # 4. MACD & Volume Confirmation (0 to +2)
    if macd_val > sig_val:
        score += 1
    if rvol >= 1.2:
        score += 1

    # 5. AMD / BSL Liquidity Sweeps
    amd_sweep = False
    if len(df) >= 6 and 'Low' in df.columns and 'High' in df.columns:
        prior_5d_low = float(df['Low'].iloc[-6:-1].min())
        if curr_low < prior_5d_low and float(curr_price) > prior_5d_low:
            amd_sweep = True

    bsl_sweep = False
    if len(df) >= 6 and 'Low' in df.columns and 'High' in df.columns:
        prior_5d_high = float(df['High'].iloc[-6:-1].max())
        if curr_high > prior_5d_high and float(curr_price) < prior_5d_high:
            bsl_sweep = True

    # 6. Pro Setup Bonuses (capped at +5 so stacked signals don't saturate score to 20)
    pro_bonus = 0
    if stage2_uptrend:
        pro_bonus += 2
    if volume_dryup:
        pro_bonus += 1
    if ttm_squeeze:
        pro_bonus += 1
    if bullish_fvg:
        pro_bonus += 1
    if bullish_divergence:
        pro_bonus += 2
    if absorption_climax:
        pro_bonus += 2
    if percent_b < 0:
        pro_bonus += 1
    if amd_sweep:
        pro_bonus += 2
    score += min(5, pro_bonus)

    # 7. Pro Defensive Penalties (uncapped)
    if bearish_divergence:
        score -= 2
    if distribution_day:
        score -= 2
    if bsl_sweep:
        score -= 3

    return {
        'price': float(curr_price),
        'ema20': float(ema20),
        'ema50': float(ema50),
        'ema200': float(ema200),
        'ema_dist': float(ema_dist),
        'rsi': float(rsi),
        'macd_bullish': bool(macd_val > sig_val),
        'rvol': float(rvol),
        'percent_b': float(percent_b),
        'absorption_climax': bool(absorption_climax),
        'amd_sweep': bool(amd_sweep),
        'bsl_sweep': bool(bsl_sweep),
        'atr': round(atr, 2),
        'volume_dryup': bool(volume_dryup),
        'stage2_uptrend': bool(stage2_uptrend),
        'bullish_divergence': bool(bullish_divergence),
        'bearish_divergence': bool(bearish_divergence),
        'distribution_day': bool(distribution_day),
        'ttm_squeeze': bool(ttm_squeeze),
        'bullish_fvg': bool(bullish_fvg),
        'fvg_zone': fvg_zone,
        'chandelier_stop': chandelier_stop,
        'ret_20d': round(ret_20d, 2),
        'raw_tech_score': score,
        'score': max(0, min(20, score))
    }


def classify_macro_regime(spx_curr: float, spx_ema50: float, vix: float, tnx: float, ndx_curr: float = None, ndx_ema50: float = None) -> dict:
    """4-tier Adaptive Macro Regime classifier using SPX, Nasdaq 100 (breadth), VIX, and 10Y Yield."""
    spx_above = bool(spx_curr > spx_ema50)
    ndx_above = bool(ndx_curr > ndx_ema50) if (ndx_curr is not None and ndx_ema50 is not None and ndx_ema50 > 0) else spx_above

    # 1. Base Regime (4 Tiers: Crisis / Risk-Off / Neutral / Bull)
    if vix >= 35.0 or (spx_ema50 > 0 and spx_curr < spx_ema50 * 0.95 and vix >= 28.0):
        regime = "Risk-Off (Crisis / High Volatility)"
        hurdle = 91
        macro_score = 4
    elif not spx_above or vix > 25.0:
        regime = "Risk-Off (Correction / Caution)"
        hurdle = 85
        macro_score = 8
    elif vix >= 20.0:
        regime = "Neutral / Consolidation"
        hurdle = 84
        macro_score = 11
    else:
        regime = "Risk-On (Bull)"
        hurdle = 82
        macro_score = 15 if (vix < 16.0 and ndx_above) else 14

    # 2. Interest Rate Pressure (10Y Treasury Yield ^TNX)
    # In Risk-Off/Neutral, cap hurdle increase at +1 to avoid double-penalty locking out max achievable score
    is_correction_or_neutral = regime in ("Risk-Off (Correction / Caution)", "Neutral / Consolidation")
    rate_pressure = "Normal"
    if tnx >= 5.0:
        macro_score -= 2
        hurdle += 1 if is_correction_or_neutral else 2
        rate_pressure = "High (>=5.0%)"
    elif tnx >= 4.5:
        macro_score -= 1
        hurdle += 1
        rate_pressure = "Elevated (4.5-5.0%)"

    # 3. Tech/Growth Breadth Divergence (SPX above EMA50 while NDX below EMA50)
    if spx_above and not ndx_above:
        macro_score -= 1

    return {
        'regime': regime,
        'hurdle': max(75, min(94, hurdle)),
        'macro_score': max(0, min(15, macro_score)),
        'spx_above_ema50': spx_above,
        'ndx_above_ema50': ndx_above,
        'rate_pressure': rate_pressure,
    }


def analyze_macro():
    session = get_session()
    try:
        kwargs = {'session': session} if session else {}
        macro_data = _retry_call(
            lambda: yf.download(MACRO_TICKERS, period="3mo", interval="1d", progress=False, **kwargs),
            label="macro",
        )
        if macro_data is None or macro_data.empty or 'Close' not in macro_data:
            raise ValueError("Empty macro data received from Yahoo Finance")

        close = macro_data['Close']
        spx = close['^GSPC'].dropna()
        vix = float(close['^VIX'].dropna().iloc[-1])
        tnx = float(close['^TNX'].dropna().iloc[-1])
        spx_curr = float(spx.iloc[-1])
        spx_ema50 = float(spx.ewm(span=50, adjust=False).mean().iloc[-1])
        spx_ret_20d = float(((spx_curr / float(spx.iloc[-21])) - 1.0) * 100.0) if len(spx) >= 21 else 0.0

        ndx_curr, ndx_ema50 = None, None
        if '^NDX' in close and not close['^NDX'].dropna().empty:
            ndx = close['^NDX'].dropna()
            ndx_curr = float(ndx.iloc[-1])
            ndx_ema50 = float(ndx.ewm(span=50, adjust=False).mean().iloc[-1])

        fx_thb = 33.67
        if 'THB=X' in close and not close['THB=X'].dropna().empty:
            fx_cand = float(close['THB=X'].dropna().iloc[-1])
            if 25.0 <= fx_cand <= 45.0:
                fx_thb = round(fx_cand, 2)

        reg = classify_macro_regime(spx_curr, spx_ema50, vix, tnx, ndx_curr, ndx_ema50)

        return {
            'regime': reg['regime'],
            'hurdle': reg['hurdle'],
            'vix': vix,
            '10y_yield': tnx,
            'spx_above_ema50': reg['spx_above_ema50'],
            'ndx_above_ema50': reg['ndx_above_ema50'],
            'rate_pressure': reg['rate_pressure'],
            'spx_ret_20d': round(spx_ret_20d, 2),
            'macro_score': reg['macro_score'],
            'fx_thb': fx_thb
        }
    except Exception as e:
        print(f"Warning in analyze_macro: {e}, using safe default regime")
        return {
            'regime': "Neutral / Consolidation",
            'hurdle': 83,
            'vix': 19.5,
            '10y_yield': 4.15,
            'spx_above_ema50': True,
            'ndx_above_ema50': True,
            'rate_pressure': "Normal",
            'spx_ret_20d': 0.0,
            'macro_score': 11,
            'fx_thb': 33.67
        }


def _extract_earnings_days_away(info: dict):
    """คืนจำนวนวันจนถึงวันประกาศงบถัดไป (int >= 0) หรือ None ถ้าไม่มีข้อมูล"""
    if not info:
        return None
    now_ts = datetime.datetime.now(datetime.timezone.utc).timestamp()
    for key in ("earningsTimestampStart", "earningsTimestamp"):
        ts = info.get(key)
        if isinstance(ts, (int, float)) and ts > now_ts - 86400:
            days = int((ts - now_ts) // 86400)
            if 0 <= days <= 120:
                return days
    return None


def analyze_fundamentals_and_valuation(ticker_obj, is_etf=False, info=None):
    """Single source of truth for Fundamental (30), Valuation (20), Risk (10), Portfolio Fit (5), and Earnings Risk."""
    if is_etf:
        category = (info or {}).get('category', 'Index') if info else 'Index'
        return {
            'is_etf': True,
            'sector_raw': 'ETF',
            'industry': category,
            'fund_score': 25,
            'val_score': 16,
            'risk_score': 9,
            'portfolio_fit': 5,
            'fwd_pe': 'N/A',
            'peg': 'N/A',
            'rev_growth': 'N/A',
            'market_cap': 0,
            'earnings_days': None,
            'earnings_soon': False,
        }

    if info is None:
        try:
            info = ticker_obj.info or {}
        except Exception:
            info = {}

    q_type = str(info.get('quoteType', '')).upper()
    if q_type == 'ETF':
        category = info.get('category', 'Index')
        return {
            'is_etf': True,
            'sector_raw': 'ETF',
            'industry': category,
            'fund_score': 25,
            'val_score': 16,
            'risk_score': 9,
            'portfolio_fit': 5,
            'fwd_pe': 'N/A',
            'peg': 'N/A',
            'rev_growth': 'N/A',
            'market_cap': 0,
            'earnings_days': None,
            'earnings_soon': False,
        }

    sec_raw = info.get('sector', 'US Equities')
    industry = info.get('industry', 'Equities')
    rev_growth = info.get('revenueGrowth', None)
    earnings_growth = info.get('earningsGrowth', None)
    fwd_pe = info.get('forwardPE', None)
    peg = info.get('pegRatio', None)
    total_debt = info.get('totalDebt', 0) or 0
    fcf = info.get('freeCashflow', None)
    pm = info.get('profitMargins', None)
    roe = info.get('returnOnEquity', None)
    mcap = info.get('marketCap', 0) or 0

    rev_g = float(rev_growth) if rev_growth is not None else 0.0
    earn_g = float(earnings_growth) if earnings_growth is not None else 0.0
    pm_v = float(pm) if pm is not None else 0.0
    roe_v = float(roe) if roe is not None else 0.0
    missing_all_fund = (rev_growth is None and earnings_growth is None and pm is None and roe is None)

    # 1. Fundamental Score (Max 30) - Sector Adaptive + Profitability & Negative-Growth Penalties
    fund_score = 12  # calibrated base (prevents weak/missing data from scoring 15+ free)
    if sec_raw == 'Financial Services':
        if roe_v > 0.15: fund_score += 8
        elif roe_v > 0.10: fund_score += 4
        elif roe is not None and roe_v < 0.05: fund_score -= 3
        if pm_v > 0.20: fund_score += 7
        elif pm_v > 0.10: fund_score += 4
        elif pm is not None and pm_v < 0: fund_score -= 4
        if rev_g > 0.05: fund_score += 3
        elif rev_g < -0.05: fund_score -= 2
    elif sec_raw in ['Consumer Defensive', 'Utilities', 'Healthcare']:
        if rev_g > 0.10: fund_score += 6
        elif rev_g > 0.04: fund_score += 4
        elif rev_g < -0.03: fund_score -= 3
        if earn_g > 0.10: fund_score += 6
        elif earn_g > 0.05: fund_score += 3
        elif earn_g < -0.05: fund_score -= 3
        if roe_v > 0.15: fund_score += 3
        if pm_v > 0.12: fund_score += 3
        elif pm is not None and pm_v < 0: fund_score -= 4
    else:
        # Tech, Consumer Cyclical, Industrials, Energy, Materials
        if rev_g > 0.20: fund_score += 7
        elif rev_g > 0.10: fund_score += 4
        elif rev_g > 0: fund_score += 2
        elif rev_g < -0.05: fund_score -= 4
        elif rev_g < 0: fund_score -= 2

        if earn_g > 0.20: fund_score += 7
        elif earn_g > 0.10: fund_score += 4
        elif earn_g > 0: fund_score += 1
        elif earn_g < -0.10: fund_score -= 4
        elif earn_g < 0: fund_score -= 2

        # Profitability & capital efficiency check
        if pm_v > 0.20: fund_score += 4
        elif pm_v > 0.10: fund_score += 2
        elif pm is not None and pm_v < 0: fund_score -= 4
        if roe_v > 0.20 and pm_v > 0: fund_score += 2

    if missing_all_fund:
        fund_score = min(fund_score, 12)
    fund_score = max(0, min(30, fund_score))

    # 2. Valuation Score (Max 20) - Sector Adaptive Benchmarks + Extreme P/E Sanity Check
    val_score = 9  # calibrated base
    pe_bench = 18 if sec_raw in ['Financial Services', 'Energy'] else (28 if sec_raw in ['Consumer Defensive', 'Utilities'] else 35)
    if peg is not None and 0 < peg < 100:
        if peg < 1.2: val_score += 9
        elif peg < 1.6: val_score += 7
        elif peg <= 2.2: val_score += 4
        elif peg > 3.5: val_score -= 4
        elif peg > 2.8: val_score -= 2
        # Cross-check extreme Forward P/E even if PEG looks low
        if fwd_pe is not None and fwd_pe > pe_bench * 1.8:
            val_score -= 2
    elif fwd_pe is not None and fwd_pe > 0:
        if fwd_pe < pe_bench * 0.75: val_score += 8
        elif fwd_pe < pe_bench * 0.95: val_score += 5
        elif fwd_pe <= pe_bench * 1.15: val_score += 2
        elif fwd_pe > pe_bench * 1.6: val_score -= 4
        elif fwd_pe > pe_bench * 1.35: val_score -= 2
    elif fwd_pe is not None and fwd_pe < 0:
        val_score -= 4  # Negative forward earnings
    val_score = max(0, min(20, val_score))

    # 3. Debt & Balance Sheet Risk Score (Max 10) - Penalizes Negative FCF (Cash Burn)
    risk_score = 6
    if sec_raw == 'Financial Services':
        if roe_v > 0.12: risk_score = 9
        elif roe_v > 0.06: risk_score = 7
        elif roe is not None and roe_v <= 0: risk_score = 3
    elif fcf is not None:
        if fcf > 0:
            debt_fcf = total_debt / (fcf + 1e-9)
            if debt_fcf < 2.0: risk_score += 4
            elif debt_fcf < 3.5: risk_score += 2
            elif debt_fcf > 6.0: risk_score -= 3
            elif debt_fcf > 4.5: risk_score -= 1
        elif fcf < 0:
            # Cash-burning company
            risk_score = 2 if total_debt > 0 else 3
    risk_score = max(0, min(10, risk_score))

    # 4. Portfolio Fit (Max 5) - Scale & Moat Stability
    if mcap > 200e9:
        fit = 5
    elif mcap > 50e9:
        fit = 4
    else:
        fit = 3

    earnings_days = _extract_earnings_days_away(info)
    earnings_soon = bool(earnings_days is not None and earnings_days <= 7)

    return {
        'is_etf': False,
        'sector_raw': sec_raw,
        'industry': industry,
        'fund_score': fund_score,
        'val_score': val_score,
        'risk_score': risk_score,
        'portfolio_fit': fit,
        'fwd_pe': round(fwd_pe, 1) if fwd_pe else 'N/A',
        'peg': round(peg, 2) if peg else 'N/A',
        'rev_growth': f"{round(rev_g*100, 1)}%" if rev_growth is not None else 'N/A',
        'market_cap': mcap,
        'earnings_days': earnings_days,
        'earnings_soon': earnings_soon,
    }
