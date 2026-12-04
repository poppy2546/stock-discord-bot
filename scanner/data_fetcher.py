import datetime
import json
import logging
import math
import os
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import yfinance as yf

logger = logging.getLogger("stock_notifier")
DOWNLOAD_TIMEOUT = 15.0
MAX_RETRIES = 3
RETRY_BACKOFF = 1.0

# Portfolio Constraints & Holdings
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(ROOT_DIR, "data")
HOLDINGS_FILE = (
    os.path.join(DATA_DIR, "portfolio_holdings.json")
    if os.path.exists(os.path.join(DATA_DIR, "portfolio_holdings.json"))
    else os.path.join(ROOT_DIR, "portfolio_holdings.json")
)
USER_PORTFOLIO_FILE = os.path.join(DATA_DIR, "user_portfolios.json")
PORTFOLIO_HOLDINGS = {}
PORTFOLIO_CASH_THB = 1800.28  # งบเงินสดคงเหลือ 1,800.28 THB (หักซื้อ QQQM 1,999.99 + GOOGL 1,199.73 THB)
_PORTFOLIO_RAW_DATA = {}


def _retry_call(fn, *, retries=MAX_RETRIES, backoff=RETRY_BACKOFF, timeout=DOWNLOAD_TIMEOUT, label=""):
    """Run fn() in a daemon thread with hard timeout and retry. Never hangs interpreter exit."""
    last_exc = None
    for attempt in range(max(1, retries)):
        done = threading.Event()
        box = {}

        def _worker():
            try:
                box["val"] = fn()
            except Exception as exc:
                box["err"] = exc
            finally:
                done.set()

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        if done.wait(timeout=timeout):
            if "err" not in box:
                return box.get("val")
            last_exc = box["err"]
        else:
            last_exc = TimeoutError(f"timeout after {timeout}s")
        logger.warning("%s attempt %d/%d failed: %r", label or "call", attempt + 1, retries, last_exc)
        if attempt < retries - 1:
            time.sleep(backoff * (2 ** attempt))
    raise last_exc


def _safe_float(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _extract_ticker_df(batch_df, ticker_sym, all_tickers):
    empty = pd.DataFrame()
    if batch_df is None or not isinstance(batch_df, pd.DataFrame) or batch_df.empty:
        return empty
    cols = batch_df.columns
    try:
        if isinstance(cols, pd.MultiIndex):
            if ticker_sym in cols.get_level_values(0):
                sub = batch_df[ticker_sym]
            elif ticker_sym in cols.get_level_values(1):
                sub = batch_df.xs(ticker_sym, axis=1, level=1)
            else:
                return empty
        elif len(all_tickers) == 1:
            sub = batch_df
        else:
            return empty
    except Exception:
        return empty
    return sub.dropna(how="all")


def _fetch_batch_history(tickers, period="1y", session=None):
    out = {sym: pd.DataFrame() for sym in tickers}
    kwargs = {'session': session} if session else {}
    try:
        batch = _retry_call(
            lambda: yf.download(list(tickers), period=period, interval="1d", group_by="ticker",
                                auto_adjust=True, progress=False, threads=True, **kwargs),
            label="batch_history",
        )
        for sym in tickers:
            out[sym] = _extract_ticker_df(batch, sym, tickers)
    except Exception as exc:
        logger.warning("batch history fallback to per-ticker: %r", exc)

    missing = [sym for sym in tickers if out[sym] is None or out[sym].empty]
    if missing:
        def _one(sym):
            try:
                t = yf.Ticker(sym, session=session) if session else yf.Ticker(sym)
                df = _retry_call(lambda: t.history(period=period), label=f"history:{sym}")
                return sym, (df if df is not None else pd.DataFrame())
            except Exception as exc:
                logger.warning("%s history failed: %r", sym, exc)
                return sym, pd.DataFrame()

        with ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
            for sym, df in pool.map(_one, missing):
                out[sym] = df
    return out


def _parse_iso_ts(ts_str):
    if not ts_str:
        return 0.0
    try:
        dt = datetime.datetime.fromisoformat(str(ts_str).strip())
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=datetime.timezone(datetime.timedelta(hours=7)))
        return dt.timestamp()
    except Exception:
        return 0.0


def _atomic_write_json(filepath, data):
    tmp = None
    try:
        target_dir = os.path.dirname(os.path.abspath(filepath))
        os.makedirs(target_dir, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target_dir, prefix=".tmp_", suffix=".json", delete=False
        ) as f:
            tmp = f.name
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.replace(tmp, filepath)
    except Exception:
        if tmp and os.path.exists(tmp):
            try:
                os.remove(tmp)
            except Exception:
                pass


def load_latest_portfolio():
    """โหลดพอร์ตล่าสุดโดยเปรียบเทียบระหว่าง portfolio_holdings.json และ user_portfolios.json เพื่อป้องกันข้อมูลเหลื่อมกัน"""
    global PORTFOLIO_CASH_THB, _PORTFOLIO_RAW_DATA
    h_data = {}
    if os.path.exists(HOLDINGS_FILE):
        try:
            with open(HOLDINGS_FILE, "r", encoding="utf-8") as f:
                h_data = json.load(f) or {}
        except Exception:
            h_data = {}

    owner_id = str(h_data.get("owner_id") or os.getenv("DISCORD_OWNER_ID") or "").strip()
    if os.path.exists(USER_PORTFOLIO_FILE):
        try:
            with open(USER_PORTFOLIO_FILE, "r", encoding="utf-8") as f:
                u_ports = json.load(f) or {}
            cand = u_ports.get(owner_id) if owner_id else None
            if not cand and len(u_ports) == 1:
                cand = next(iter(u_ports.values()))
            if isinstance(cand, dict) and cand.get("holdings"):
                h_ts = _parse_iso_ts(h_data.get("updated_at"))
                c_ts = _parse_iso_ts(cand.get("updated_at"))
                if not h_data.get("holdings") or c_ts > h_ts:
                    h_data = cand
        except Exception:
            pass

    if h_data:
        _PORTFOLIO_RAW_DATA = h_data
        PORTFOLIO_HOLDINGS.clear()
        PORTFOLIO_HOLDINGS.update(h_data.get("holdings", {}) or {})
        _sum_cash = h_data.get("portfolio_summary", {}).get("cash_thb")
        if _sum_cash is not None:
            PORTFOLIO_CASH_THB = float(_sum_cash)
    return PORTFOLIO_HOLDINGS


def save_refreshed_portfolio(holdings, total_cost_usd, total_value_usd, total_pnl_usd, total_pnl_pct, fx_rate_thb=None):
    """บันทึกมูลค่าตลาดและกำไรขาดทุนล่าสุดลงทั้ง portfolio_holdings.json และ user_portfolios.json โดยคงต้นทุนเดิมไว้เสมอ"""
    global _PORTFOLIO_RAW_DATA
    if not holdings:
        return
    now_iso = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)).isoformat(timespec="seconds")
    summary = dict(_PORTFOLIO_RAW_DATA.get("portfolio_summary") or {})
    fx_rate = float(fx_rate_thb if fx_rate_thb and fx_rate_thb > 0 else (summary.get("fx_rate_thb") or 33.67))
    summary.update({
        "cash_thb": PORTFOLIO_CASH_THB,
        "currency": "USD",
        "fx_rate_thb": fx_rate,
        "total_assets": len(holdings),
        "total_pnl_pct": round(total_pnl_pct, 2),
        "total_pnl_usd": round(total_pnl_usd, 2),
        "total_cost_usd": round(total_cost_usd, 2),
        "total_value_thb": round(total_value_usd * fx_rate, 2),
        "total_value_usd": round(total_value_usd, 2),
    })
    owner_id = str(_PORTFOLIO_RAW_DATA.get("owner_id") or os.getenv("DISCORD_OWNER_ID") or "").strip()
    updated_doc = {
        "source": _PORTFOLIO_RAW_DATA.get("source", "Dime! App Portfolio"),
        "holdings": holdings,
        **({"owner_id": owner_id} if owner_id else {}),
        "updated_at": _PORTFOLIO_RAW_DATA.get("updated_at") or now_iso,
        "price_updated_at": now_iso,
        "portfolio_summary": summary,
    }
    _PORTFOLIO_RAW_DATA = updated_doc
    _atomic_write_json(HOLDINGS_FILE, updated_doc)
    if os.path.exists(USER_PORTFOLIO_FILE) or owner_id:
        try:
            u_ports = {}
            if os.path.exists(USER_PORTFOLIO_FILE):
                with open(USER_PORTFOLIO_FILE, "r", encoding="utf-8") as f:
                    u_ports = json.load(f) or {}
            if owner_id:
                u_ports[owner_id] = updated_doc
                _atomic_write_json(USER_PORTFOLIO_FILE, u_ports)
        except Exception:
            pass


load_latest_portfolio()

# สามารถ Override ผ่าน Environment Variable ได้
if os.getenv("PORTFOLIO_CASH_THB"):
    try:
        PORTFOLIO_CASH_THB = float(os.getenv("PORTFOLIO_CASH_THB"))
    except ValueError:
        pass

_shared_session = None
_thread_local = threading.local()


def get_session():
    global _shared_session
    is_main = (threading.current_thread() is threading.main_thread())
    if is_main and _shared_session is not None:
        return _shared_session
    if not is_main and getattr(_thread_local, "session", None) is not None:
        return _thread_local.session
    try:
        from curl_cffi import requests
        sess = requests.Session(impersonate="chrome")
        if is_main:
            _shared_session = sess
        else:
            _thread_local.session = sess
        return sess
    except Exception:
        return None
