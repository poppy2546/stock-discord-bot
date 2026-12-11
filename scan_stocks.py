import scanner  # noqa: F401 - initializes UTF-8 stdout/stderr, certifi CA bundle, and warning filters

import datetime
import logging
import os
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd
import yfinance as yf

import scanner.data_fetcher as _data_fetcher
from scanner.data_fetcher import (
    DATA_DIR,
    DOWNLOAD_TIMEOUT,
    HOLDINGS_FILE,
    MAX_RETRIES,
    PORTFOLIO_CASH_THB,
    PORTFOLIO_HOLDINGS,
    RETRY_BACKOFF,
    USER_PORTFOLIO_FILE,
    _PORTFOLIO_RAW_DATA,
    _atomic_write_json,
    _extract_ticker_df,
    _fetch_batch_history,
    _parse_iso_ts,
    _retry_call,
    _safe_float,
    _shared_session,
    _thread_local,
    get_session,
    load_latest_portfolio,
    logger,
    save_refreshed_portfolio,
)
from scanner.indicators import (
    MACRO_TICKERS,
    _extract_earnings_days_away,
    analyze_fundamentals_and_valuation,
    analyze_macro,
    calculate_technical,
    classify_macro_regime,
)
from scanner.reports import (
    _describe_macro_plain,
    determine_scan_phase,
    format_dca_simulation,
    generate_morning_report,
    generate_prep_report,
    generate_trading_report,
)
from scanner.scoring import (
    SEMI_TICKERS,
    TRUE_SEMI_CAP,
    apply_relative_strength,
    compute_entry_zone,
    compute_position_size,
    decide_action,
)

# Config
WATCHLIST = ['VOO', 'QQQM', 'SCHD', 'XLV', 'NVDA', 'TSM', 'AVGO', 'AMZN', 'GOOGL', 'MSFT']

# Calculate exact Semi Exposure from verified Dime! holdings
if PORTFOLIO_HOLDINGS:
    _tot_v = sum(h.get('current_value_usd', 0) for h in PORTFOLIO_HOLDINGS.values())
    _semi_v = sum(h.get('current_value_usd', 0) for s, h in PORTFOLIO_HOLDINGS.items() if s in SEMI_TICKERS)
    DIRECT_SEMI_EXPOSURE = (_semi_v / _tot_v) if _tot_v > 0 else 0.4394
else:
    DIRECT_SEMI_EXPOSURE = 0.4394


def main():
    global DIRECT_SEMI_EXPOSURE, PORTFOLIO_CASH_THB
    load_latest_portfolio()
    if load_latest_portfolio is _data_fetcher.load_latest_portfolio:
        PORTFOLIO_CASH_THB = _data_fetcher.PORTFOLIO_CASH_THB
    print("Fetching market data...")
    session = get_session()
    scan_tickers = list(dict.fromkeys(WATCHLIST + list(PORTFOLIO_HOLDINGS.keys())))

    with ThreadPoolExecutor(max_workers=2) as fetch_pool:
        f_macro = fetch_pool.submit(analyze_macro)
        f_hists = fetch_pool.submit(_fetch_batch_history, scan_tickers, "1y", session)
        macro = f_macro.result()
        hists = f_hists.result()

    def _eval_one(ticker_sym):
        try:
            is_etf = ticker_sym in ['VOO', 'QQQM', 'SCHD', 'XLV']
            hist = hists.get(ticker_sym)
            if hist is None or hist.empty:
                return ticker_sym, None, "ดึงข้อมูลราคาไม่ได้ / ข้อมูลว่าง"

            tech = calculate_technical(hist)
            if not tech:
                return ticker_sym, None, "ข้อมูลราคาไม่ครบหรือไม่ถูกต้อง (<50 วัน หรือมี NaN)"

            apply_relative_strength(tech, macro)
            info = None
            if not is_etf:
                t = yf.Ticker(ticker_sym, session=session) if session else yf.Ticker(ticker_sym)
                info = _retry_call(lambda: t.info, label=f"info:{ticker_sym}")
                if not isinstance(info, dict):
                    return ticker_sym, None, "ดึงข้อมูลพื้นฐานไม่ได้"
            fund_val = analyze_fundamentals_and_valuation(None, is_etf=is_etf, info=info)
        except Exception as exc:
            logger.warning("%s skipped due to error: %r", ticker_sym, exc)
            return ticker_sym, None, f"error: {exc}"

        # Portfolio fit score (Max 5) - unified with discord_bot (Market Cap + dynamic Semi cap penalty)
        portfolio_fit = fund_val.get('portfolio_fit', 3)
        if ticker_sym in SEMI_TICKERS and DIRECT_SEMI_EXPOSURE >= TRUE_SEMI_CAP:
            portfolio_fit = 1  # penalized only when semi exposure actually hits cap

        total_score = (
            fund_val['fund_score'] +
            fund_val['val_score'] +
            tech.get('score', 10) +
            macro['macro_score'] +
            fund_val['risk_score'] +
            portfolio_fit
        )

        hurdle, raw_action, final_action, override_applied, override_reason = decide_action(
            ticker_sym, total_score, tech, fund_val, macro, is_etf, semi_exposure=DIRECT_SEMI_EXPOSURE
        )

        entry_info = compute_entry_zone(tech)

        return ticker_sym, {
            'ticker': ticker_sym,
            'price': tech.get('price', 0),
            'ema20': tech.get('ema20', 0),
            'ema50': tech.get('ema50', 0),
            'ema200': tech.get('ema200', 0),
            'rsi': tech.get('rsi', 0),
            'ema_dist': tech.get('ema_dist', 0),
            'percent_b': tech.get('percent_b', 0.5),
            'absorption_climax': tech.get('absorption_climax', False),
            'amd_sweep': tech.get('amd_sweep', False),
            'bsl_sweep': tech.get('bsl_sweep', False),
            'atr': tech.get('atr', 0.0),
            'stage2_uptrend': tech.get('stage2_uptrend', False),
            'volume_dryup': tech.get('volume_dryup', False),
            'bullish_divergence': tech.get('bullish_divergence', False),
            'bearish_divergence': tech.get('bearish_divergence', False),
            'distribution_day': tech.get('distribution_day', False),
            'ttm_squeeze': tech.get('ttm_squeeze', False),
            'bullish_fvg': tech.get('bullish_fvg', False),
            'fvg_zone': tech.get('fvg_zone'),
            'chandelier_stop': tech.get('chandelier_stop', 0.0),
            'ret_20d': tech.get('ret_20d', 0.0),
            'rs_alpha': tech.get('rs_alpha', 0.0),
            'rs_leader': tech.get('rs_leader', False),
            'rs_laggard': tech.get('rs_laggard', False),
            'entry_info': entry_info,
            'score': total_score,
            'hurdle': hurdle,
            'raw_action': raw_action,
            'final_action': final_action,
            'override': override_applied,
            'override_reason': override_reason,
            'peg': fund_val['peg'],
            'fwd_pe': fund_val['fwd_pe']
        }, None

    with ThreadPoolExecutor(max_workers=min(len(scan_tickers), 4)) as ex:
        evaluated = list(ex.map(_eval_one, scan_tickers))
    all_results = [res for _, res, _ in evaluated if res is not None]
    skipped = [(sym, reason) for sym, res, reason in evaluated if res is None and reason]

    watchlist_set = set(WATCHLIST)
    results = [r for r in all_results if r['ticker'] in watchlist_set]
    results.sort(key=lambda x: x['score'], reverse=True)

    # Refresh portfolio holdings with live prices from scan results
    live_price_map = {
        r['ticker']: float(r['price'])
        for r in all_results
        if r.get('price') is not None and not np.isnan(float(r['price'])) and float(r['price']) > 0
    }
    if PORTFOLIO_HOLDINGS and live_price_map:
        tot_live_val = 0.0
        exact_c = 0.0
        for sym, h in PORTFOLIO_HOLDINGS.items():
            sh = float(h.get('shares', 0))
            avg_c = float(h.get('avg_cost_usd', 0))
            cost_u = float(h.get('total_cost_usd', round(sh * avg_c, 2)))
            fallback_p = float(h.get('current_price_usd') or avg_c)
            lp = live_price_map.get(sym, fallback_p if not np.isnan(fallback_p) else avg_c)
            val_u = round(sh * lp, 2)
            pnl_u = round(val_u - cost_u, 2)
            pnl_p = round((pnl_u / cost_u) * 100, 2) if cost_u > 0 else 0.0
            h['current_price_usd'] = round(lp, 2)
            h['current_value_usd'] = val_u
            h['pnl_usd'] = pnl_u
            h['pnl_pct'] = pnl_p
            tot_live_val += val_u
            exact_c += sh * avg_c
        if tot_live_val > 0:
            for sym, h in PORTFOLIO_HOLDINGS.items():
                h['weight_pct'] = round((float(h.get('current_value_usd', 0)) / tot_live_val) * 100, 2)
            semi_live_val = sum(float(h.get('current_value_usd', 0)) for s, h in PORTFOLIO_HOLDINGS.items() if s in SEMI_TICKERS)
            DIRECT_SEMI_EXPOSURE = semi_live_val / tot_live_val
            total_c = round(exact_c, 2) if exact_c > 0 else round(sum(float(h.get('total_cost_usd', 0)) for h in PORTFOLIO_HOLDINGS.values()), 2)
            tot_pnl = round(tot_live_val - total_c, 2)
            tot_pnl_pct = round((tot_pnl / total_c * 100), 2) if total_c > 0 else 0.0
            if save_refreshed_portfolio is _data_fetcher.save_refreshed_portfolio:
                _data_fetcher.PORTFOLIO_CASH_THB = PORTFOLIO_CASH_THB
            save_refreshed_portfolio(PORTFOLIO_HOLDINGS, total_c, tot_live_val, tot_pnl, tot_pnl_pct, fx_rate_thb=macro.get('fx_thb'))

    phase = determine_scan_phase()
    now_dt = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    now_str = now_dt.strftime("%d/%m/%Y %H:%M")
    print(f"\n[INFO] Scan Phase: {phase.upper()} (Thailand Time: {now_dt.strftime('%H:%M น.')})")

    # Generate Report according to Phase
    if phase == "morning":
        full_report = generate_morning_report(
            results=results,
            macro=macro,
            portfolio_holdings=PORTFOLIO_HOLDINGS,
            cash_thb=PORTFOLIO_CASH_THB,
            semi_exposure=DIRECT_SEMI_EXPOSURE,
            semi_cap=TRUE_SEMI_CAP,
            now_str=now_str
        )
        toast_buys = []  # รอบเช้าไม่มีคำแนะนำซื้อ
    elif phase == "prep":
        full_report = generate_prep_report(
            results=results,
            macro=macro,
            portfolio_holdings=PORTFOLIO_HOLDINGS,
            cash_thb=PORTFOLIO_CASH_THB,
            semi_exposure=DIRECT_SEMI_EXPOSURE,
            semi_cap=TRUE_SEMI_CAP,
            now_str=now_str
        )
        prep_candidates = [r for r in results if r['score'] >= r.get('hurdle', macro['hurdle']) and not r['override']]
        toast_buys = prep_candidates[:1]
    else:  # trading (23:00 น. - เหมือนเดิม)
        full_report = generate_trading_report(
            results=results,
            macro=macro,
            portfolio_holdings=PORTFOLIO_HOLDINGS,
            cash_thb=PORTFOLIO_CASH_THB,
            semi_exposure=DIRECT_SEMI_EXPOSURE,
            semi_cap=TRUE_SEMI_CAP,
            now_str=now_str
        )
        buys = [r for r in results if r['final_action'] == 'BUY']
        toast_buys = [buys[0]] if buys else []

    if skipped:
        full_report += f"\n\n⚠️ Ticker ที่ข้าม/ดึงข้อมูลไม่ได้ ({len(skipped)} ตัว):\n" + "\n".join(
            f"  • {sym}: {reason}" for sym, reason in skipped
        )
    else:
        full_report += "\n\nℹ️ Ticker ที่ข้าม/ดึงข้อมูลไม่ได้: ไม่มี"

    print("\n" + full_report)

    # Save output to latest_report.txt
    report_path = os.path.join(os.path.dirname(__file__), "latest_report.txt")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(full_report)

    # Windows Desktop Notification (Toast / Notification)
    try:
        from win_toast import send_windows_notification
        send_windows_notification(toast_buys, macro['regime'], phase=phase)
    except Exception as e:
        print(f"⚠️ Windows toast notification failed: {type(e).__name__}: {e}", file=sys.stderr)

    # Discord Notification
    try:
        from discord_notifier import send_discord_notification
        send_discord_notification(full_report, buys=toast_buys, macro=macro)
    except Exception as e:
        print(f"⚠️ Discord notification failed: {type(e).__name__}: {e}", file=sys.stderr)


if __name__ == '__main__':
    main()
