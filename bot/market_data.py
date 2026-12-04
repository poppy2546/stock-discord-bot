import threading
import time
import yfinance as yf

from scan_stocks import (
    SEMI_TICKERS,
    TRUE_SEMI_CAP,
    analyze_fundamentals_and_valuation,
    analyze_macro,
    apply_relative_strength,
    calculate_technical,
    compute_entry_zone,
    decide_action,
    get_session,
)
import bot.config as config

# In-memory Macro Cache (3 minutes TTL)
_macro_cache = {
    'data': None,
    'timestamp': 0
}
_macro_lock = threading.Lock()


def get_cached_macro(ttl_seconds=180):
    now = time.time()
    if _macro_cache['data'] and (now - _macro_cache['timestamp'] < ttl_seconds):
        return _macro_cache['data']
    with _macro_lock:
        now = time.time()
        if _macro_cache['data'] and (now - _macro_cache['timestamp'] < ttl_seconds):
            return _macro_cache['data']
        try:
            data = analyze_macro()
            _macro_cache['data'] = data
            _macro_cache['timestamp'] = now
            return data
        except Exception as e:
            print(f"Error fetching macro: {e}", flush=True)
            if _macro_cache['data']:
                return _macro_cache['data']
            fallback = {
                'regime': 'Neutral (Safe Fallback)',
                'vix': 18.0,
                '10y_yield': 4.25,
                'spx': 5500.0,
                'spx_ema50': 5400.0,
                'spx_above_ema50': True,
                'spx_ret_20d': 0.0,
                'hurdle': 80,
                'macro_score': 10
            }
            _macro_cache['data'] = fallback
            _macro_cache['timestamp'] = now
            return fallback


# In-memory Ticker Cache (180s TTL, bounded to 20 items) & Fundamental Cache (1800s TTL, bounded to 30 items)
_ticker_cache = {}
_ticker_cache_lock = threading.Lock()
_fund_cache = {}
_MAX_TICKER_CACHE = 20
_MAX_FUND_CACHE = 30


def _evict_oldest(cache_dict: dict, max_items: int):
    while len(cache_dict) > max_items:
        oldest_key = min(cache_dict, key=lambda k: cache_dict[k].get('timestamp', 0))
        cache_dict.pop(oldest_key, None)


# Ticker validation via Yahoo Finance (with fast-path lookup)
def is_valid_ticker(ticker_sym):
    ticker_sym = config.clean_ticker(ticker_sym)
    if not ticker_sym:
        return False
    if ticker_sym in config.POPULAR_TICKERS_SET or ticker_sym in config.ETF_SYMBOLS:
        return True
    with _ticker_cache_lock:
        if ticker_sym in _ticker_cache:
            return True
    try:
        s = get_session()
        t = yf.Ticker(ticker_sym, session=s) if s else yf.Ticker(ticker_sym)
        hist = t.history(period="5d")
        return not hist.empty
    except Exception:
        return False


# Sector-Adaptive Fundamental & Valuation Evaluator (delegates to scan_stocks single source of truth)
def analyze_all_around_fundamentals(ticker_obj, is_etf=False, info=None):
    res = analyze_fundamentals_and_valuation(ticker_obj, is_etf=is_etf, info=info)
    if res.get('is_etf'):
        category = res.get('industry', 'Index')
        res['sector_display'] = f"กองทุนดัชนี (ETF: {category})"
    else:
        sec_raw = res.get('sector_raw', 'US Equities')
        res['sector_display'] = config.SECTOR_MAP.get(sec_raw, sec_raw if sec_raw else "หุ้นสหรัฐฯ (US Equities)")
    return res


def trim_memory():
    """Forces garbage collection and releases glibc heap memory to OS kernel."""
    import gc
    gc.collect()
    try:
        import ctypes
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim(0)
    except Exception:
        pass


def get_cached_price(ticker_sym: str) -> float:
    """Fast 0ms non-blocking lookup of last known price in memory"""
    ticker_sym = config.clean_ticker(ticker_sym)
    with _ticker_cache_lock:
        cached = _ticker_cache.get(ticker_sym)
        if cached and cached.get('data') and cached['data'].get('tech'):
            return float(cached['data']['tech'].get('price', 0.0))
    return 0.0


# Parallel data fetcher for single ticker with Two-Tier TTL caching
def fetch_ticker_data(ticker_sym, force_refresh=False, ttl_seconds=180):
    ticker_sym = config.clean_ticker(ticker_sym)
    if not ticker_sym:
        return None
    now = time.time()
    if not force_refresh:
        with _ticker_cache_lock:
            cached = _ticker_cache.get(ticker_sym)
            if cached and (now - cached['timestamp'] < ttl_seconds):
                return cached['data']

    is_etf_static = ticker_sym in config.ETF_SYMBOLS
    try:
        s = get_session()
        t = yf.Ticker(ticker_sym, session=s) if s else yf.Ticker(ticker_sym)
        hist = t.history(period="1y")
        if hist.empty:
            return None
        tech = calculate_technical(hist)

        # Keep compact 1-year OHLCV float32 slice (252 rows, ~5 KB) for accurate /history 3mo/6mo/1y returns
        cols = [c for c in ('Open', 'High', 'Low', 'Close', 'Volume') if c in hist.columns]
        compact_hist = hist[cols].tail(252).astype('float32')

        fund_val = None
        with _ticker_cache_lock:
            f_cached = _fund_cache.get(ticker_sym)
            if f_cached and (now - f_cached['timestamp'] < 3600):
                fund_val = f_cached['data']

        if fund_val is None:
            if is_etf_static:
                fund_val = analyze_all_around_fundamentals(t, is_etf=True, info={})
            else:
                info = {}
                try:
                    info = t.info or {}
                except Exception:
                    pass
                fund_val = analyze_all_around_fundamentals(t, is_etf=False, info=info)
            with _ticker_cache_lock:
                _fund_cache[ticker_sym] = {'data': fund_val, 'timestamp': now}
                if len(_fund_cache) > _MAX_FUND_CACHE:
                    _evict_oldest(_fund_cache, _MAX_FUND_CACHE)

        res = {
            'ticker': ticker_sym,
            'is_etf': fund_val['is_etf'],
            'tech': tech,
            'fund_val': fund_val,
            'hist': compact_hist
        }
        with _ticker_cache_lock:
            _ticker_cache[ticker_sym] = {
                'data': res,
                'timestamp': now
            }
            if len(_ticker_cache) > _MAX_TICKER_CACHE:
                _evict_oldest(_ticker_cache, _MAX_TICKER_CACHE)
        return res
    except Exception as e:
        print(f"Error fetching {ticker_sym}: {e}")
        return None


# Core Quant Evaluator (All-Around US Equities)
def evaluate_stock(data_dict, macro, user_symbols=None, semi_exposure=None):
    ticker_sym = data_dict['ticker']
    tech = apply_relative_strength(dict(data_dict['tech']), macro)
    fund_val = data_dict['fund_val']

    portfolio_fit = fund_val['portfolio_fit']
    if semi_exposure is not None and semi_exposure >= TRUE_SEMI_CAP and ticker_sym in SEMI_TICKERS:
        portfolio_fit = 1
    sector_display = fund_val['sector_display']
    entry_info = compute_entry_zone(tech)

    total_score = (
        fund_val['fund_score'] +
        fund_val['val_score'] +
        tech.get('score', 10) +
        macro['macro_score'] +
        fund_val['risk_score'] +
        portfolio_fit
    )

    hurdle, raw_action, final_action, override_applied, override_reason = decide_action(
        ticker_sym, total_score, tech, fund_val, macro, bool(fund_val.get('is_etf')), semi_exposure=semi_exposure
    )

    return {
        'ticker': ticker_sym,
        'price': tech.get('price', 0),
        'rsi': tech.get('rsi', 0),
        'ema_dist': tech.get('ema_dist', 0),
        'score': total_score,
        'hurdle': hurdle,
        'raw_action': raw_action,
        'final_action': final_action,
        'override': override_applied,
        'override_reason': override_reason,
        'sector_display': sector_display,
        'sector_raw': fund_val['sector_raw'],
        'peg': fund_val['peg'],
        'fwd_pe': fund_val['fwd_pe'],
        'fund_val': fund_val,
        'tech': tech,
        'portfolio_fit': portfolio_fit,
        'entry_info': entry_info
    }
