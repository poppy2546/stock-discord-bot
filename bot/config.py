import os
import urllib.request
import urllib.error
import urllib.parse

# Aggressive memory & storage trim for Linux/Docker (bot-hosting.net)
os.environ["MALLOC_TRIM_THRESHOLD_"] = "65536"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"

import sys
import shutil
import tempfile
import time
import math
import re
import threading
from concurrent.futures import ThreadPoolExecutor

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Safe standard output configuration (supports pythonw with rotating file log + UTF-8 on Windows)
_WAS_STARTED_AS_PYTHONW = (sys.stdout is None)
if sys.stdout is None or sys.stderr is None:
    try:
        import logging
        from logging.handlers import RotatingFileHandler
        _log_dir = os.path.join(ROOT_DIR, "logs")
        os.makedirs(_log_dir, exist_ok=True)
        _rot_handler = RotatingFileHandler(
            os.path.join(_log_dir, "bot.log"),
            maxBytes=1_000_000,
            backupCount=2,
            encoding="utf-8",
        )
        _rot_handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        _file_logger = logging.getLogger("stock_bot_stdio")
        _file_logger.setLevel(logging.INFO)
        _file_logger.propagate = False
        _file_logger.addHandler(_rot_handler)

        class _LoggerStream:
            def __init__(self, logger):
                self._logger = logger
                self._buf = ""
                self.encoding = "utf-8"

            def write(self, msg):
                if not msg:
                    return 0
                self._buf += str(msg)
                while "\n" in self._buf:
                    line, self._buf = self._buf.split("\n", 1)
                    if line.strip():
                        self._logger.info(line)
                return len(msg)

            def flush(self):
                if self._buf.strip():
                    self._logger.info(self._buf.strip())
                    self._buf = ""

        _log_stream = _LoggerStream(_file_logger)
        if sys.stdout is None:
            sys.stdout = _log_stream
        if sys.stderr is None:
            sys.stderr = _log_stream
    except Exception:
        if sys.stdout is None:
            sys.stdout = open(os.devnull, "w", encoding="utf-8")
        if sys.stderr is None:
            sys.stderr = open(os.devnull, "w", encoding="utf-8")
if sys.stdout.encoding and sys.stdout.encoding.lower() != 'utf-8':
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass
if sys.stderr and sys.stderr.encoding and sys.stderr.encoding.lower() != 'utf-8':
    try:
        sys.stderr.reconfigure(encoding='utf-8')
    except Exception:
        pass

# Fix curl_cffi / certifi bug with non-ASCII paths on Windows
try:
    import certifi
    ca_path = certifi.where()
    temp_ca = os.path.join(tempfile.gettempdir(), "cacert.pem")
    if not os.path.exists(temp_ca) or os.path.getsize(temp_ca) != os.path.getsize(ca_path):
        shutil.copyfile(ca_path, temp_ca)
    os.environ["CURL_CA_BUNDLE"] = temp_ca
    os.environ["SSL_CERT_FILE"] = temp_ca
except Exception:
    pass


# Built-in .env parser (Dependency-free fallback)
def _load_env():
    env_path = os.path.join(ROOT_DIR, ".env")
    if os.path.exists(env_path):
        try:
            with open(env_path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith("#"):
                        continue
                    if "=" in line:
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip().strip("'\"")
                        if k and k not in os.environ:
                            os.environ[k] = v
        except Exception:
            pass


_load_env()

import discord
from discord.ext import commands, tasks
from discord import app_commands
import warnings
warnings.filterwarnings("ignore", message=".*inplace.*")
import yfinance as yf
try:
    yf.set_tz_cache_location(os.path.join(tempfile.gettempdir(), "yf_tz_cache"))
except Exception:
    pass

from scan_stocks import (
    MACRO_TICKERS, SEMI_TICKERS, TRUE_SEMI_CAP,
    calculate_technical, analyze_macro, classify_macro_regime,
    analyze_fundamentals_and_valuation,
    get_session, decide_action, compute_entry_zone,
    apply_relative_strength, compute_position_size,
    _parse_iso_ts
)

# Comprehensive US Market Sector Mapping (11 Official GICS Sectors + ETF)
SECTOR_MAP = {
    'Technology': 'เทคโนโลยี (Technology)',
    'Healthcare': 'สุขภาพ & การแพทย์ (Healthcare)',
    'Financial Services': 'การเงิน & การธนาคาร (Financials)',
    'Consumer Cyclical': 'สินค้าฟุ่มเฟือย (Consumer Cyclical)',
    'Consumer Defensive': 'สินค้าจำเป็น (Consumer Defensive)',
    'Communication Services': 'สื่อสาร & บริการ (Communication)',
    'Industrials': 'อุตสาหกรรม (Industrials)',
    'Energy': 'พลังงาน (Energy)',
    'Utilities': 'สาธารณูปโภค (Utilities)',
    'Real Estate': 'อสังหาริมทรัพย์ (Real Estate)',
    'Basic Materials': 'วัสดุพื้นฐาน (Basic Materials)'
}

BOT_TOKEN = os.getenv("DISCORD_BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("CRITICAL ERROR: 'DISCORD_BOT_TOKEN' is not set! Please define it in your .env file.")

_guild_id_env = os.getenv("DISCORD_GUILD_ID")
MY_GUILD_ID = int(_guild_id_env) if _guild_id_env and _guild_id_env.isdigit() else None
_owner_id_env = os.getenv("DISCORD_OWNER_ID")
DISCORD_OWNER_ID = int(_owner_id_env) if _owner_id_env and _owner_id_env.isdigit() else None
DATA_DIR = os.path.join(ROOT_DIR, "data")
os.makedirs(DATA_DIR, exist_ok=True)


def _resolve_data_path(filename: str) -> str:
    subpath = os.path.join(DATA_DIR, filename)
    rootpath = os.path.join(ROOT_DIR, filename)
    if os.path.exists(subpath) or not os.path.exists(rootpath):
        return subpath
    return rootpath


USER_WATCHLIST_FILE = _resolve_data_path("user_watchlists.json")
USER_ALERT_FILE = _resolve_data_path("user_alerts.json")
USER_PORTFOLIO_FILE = _resolve_data_path("user_portfolios.json")
PORTFOLIO_FILE = _resolve_data_path("portfolio_holdings.json")
_file_lock = threading.RLock()
_supabase_sync_lock = threading.Lock()
_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="stock_worker")
# แยก pool สำหรับงานย่อย (fetch รายตัว) ที่ถูกเรียกจากงานใน _executor เพื่อกัน Thread Deadlock
_fetch_executor = ThreadPoolExecutor(max_workers=6, thread_name_prefix="stock_fetch")

# Multi-sector popular US Tickers for smart autocomplete
POPULAR_TICKERS = [
    # Core & Broad ETFs
    "VOO", "QQQM", "SPY", "QQQ", "SCHD", "VTI", "SMH", "XLK", "XLF", "XLV",
    # Technology & AI Leaders
    "NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA", "TSM", "AVGO", "AMD", "PLTR",
    # Healthcare & Pharma
    "LLY", "UNH", "JNJ", "ABBV",
    # Financials & Payments
    "JPM", "V", "MA", "BRK-B",
    # Consumer & Retail
    "COST", "WMT", "KO", "PG",
    # Industrials & Energy
    "CAT", "GE", "XOM"
]
POPULAR_TICKERS_SET = set(POPULAR_TICKERS)
ETF_SYMBOLS = {'VOO', 'QQQM', 'SPY', 'QQQ', 'IVV', 'VTI', 'SCHD', 'SMH', 'XLK', 'XLF', 'XLV', 'XLE', 'IWM', 'DIA', 'GLD', 'SLV', 'USO'}

# Common ticker aliases & index mappings for user-friendly input resolution
TICKER_ALIASES = {
    'S&P500': 'SPY',
    'S&P 500': 'SPY',
    'SP500': 'SPY',
    'S&P': 'SPY',
    'SPX': 'SPY',
    'NASDAQ': 'QQQ',
    'NASDAQ100': 'QQQ',
    'NDX': 'QQQ',
    'DOW': 'DIA',
    'DJI': 'DIA',
    'DOWJONES': 'DIA',
    'RUSSELL': 'IWM',
    'RUSSELL2000': 'IWM',
    'GOLD': 'GLD',
    'SILVER': 'SLV',
    'OIL': 'USO',
}

_RE_LEADING_SIGNS = re.compile(r'^[$#]+')
_RE_PREFIX_TYPO = re.compile(r'^(ticker|ticket|sym|symbol|stock)\s*[:=]?\s*', re.IGNORECASE)
_RE_CLASS_SHARE = re.compile(r'^[A-Za-z]{1,5}\.[A-Za-z]$')
_RE_VALID_TICKER = re.compile(r'^(?!.*\.\.)(?=.*[A-Z0-9])[A-Z0-9^][A-Z0-9._\-=]{0,14}$')
_MAX_PORTFOLIO_HOLDINGS = 50
_MAX_WATCHLIST_SIZE = 50


def clean_ticker(ticker_str: str) -> str:
    if not ticker_str:
        return ""
    s = str(ticker_str).strip().strip('"\'`')
    s = _RE_LEADING_SIGNS.sub('', s).strip()
    s = _RE_PREFIX_TYPO.sub('', s).strip()
    if _RE_CLASS_SHARE.match(s):
        s = s.replace('.', '-')
    s_upper = s.upper().strip()
    s_upper = TICKER_ALIASES.get(s_upper, s_upper)
    return s_upper if _RE_VALID_TICKER.match(s_upper) else ""


def _is_valid_number(val, allow_zero: bool = False, max_val: float = 1e9) -> bool:
    if isinstance(val, bool):
        return False
    try:
        num = float(val)
    except (TypeError, ValueError):
        return False
    if not math.isfinite(num) or num > max_val:
        return False
    return num >= 0.0 if allow_zero else num > 0.0


def _clean_category(category: str) -> str:
    s = re.sub(r'[\r\n\t`*_<>@]+', ' ', str(category or "")).strip()
    return s[:30] if s else "General"


# Helper: Visual Progress Bar
def make_progress_bar(val, max_val=100, length=10):
    ratio = max(0.0, min(1.0, val / max_val))
    filled = int(round(ratio * length))
    empty = length - filled
    return "█" * filled + "░" * empty


BOT_START_TIME = time.time()


def get_process_memory_mb():
    # 1. Linux / Docker / Koyeb container (reads VmRSS from /proc)
    if os.path.exists("/proc/self/status"):
        try:
            with open("/proc/self/status", "r") as f:
                for line in f:
                    if line.startswith("VmRSS:"):
                        return float(line.split()[1]) / 1024.0
        except Exception:
            pass

    # 2. Windows fallback
    try:
        import ctypes
        from ctypes import wintypes

        class PMC_EX(ctypes.Structure):
            _fields_ = [
                ('cb', wintypes.DWORD), ('PageFaultCount', wintypes.DWORD),
                ('PeakWorkingSetSize', ctypes.c_size_t), ('WorkingSetSize', ctypes.c_size_t),
                ('QuotaPeakPagedPoolUsage', ctypes.c_size_t), ('QuotaPagedPoolUsage', ctypes.c_size_t),
                ('QuotaPeakNonPagedPoolUsage', ctypes.c_size_t), ('QuotaNonPagedPoolUsage', ctypes.c_size_t),
                ('PagefileUsage', ctypes.c_size_t), ('PeakPagefileUsage', ctypes.c_size_t),
                ('PrivateUsage', ctypes.c_size_t)
            ]

        fn = ctypes.windll.kernel32.K32GetProcessMemoryInfo
        fn.argtypes = [wintypes.HANDLE, ctypes.POINTER(PMC_EX), wintypes.DWORD]
        fn.restype = wintypes.BOOL
        pmc = PMC_EX()
        pmc.cb = ctypes.sizeof(PMC_EX)
        handle = ctypes.windll.kernel32.GetCurrentProcess()
        if fn(handle, ctypes.byref(pmc), pmc.cb):
            return float(pmc.WorkingSetSize) / (1024.0 * 1024.0)
    except Exception:
        pass
    return 0.0


# Runtime hook registry (breaks upward dependency on discord_bot)
_bot_instance = None
_restart_handler = None


def register_bot(bot_instance):
    global _bot_instance
    _bot_instance = bot_instance


def get_bot():
    return _bot_instance


def register_restart_handler(handler):
    global _restart_handler
    _restart_handler = handler


async def request_restart(reason: str):
    if _restart_handler is not None:
        return await _restart_handler(reason)
    return None
