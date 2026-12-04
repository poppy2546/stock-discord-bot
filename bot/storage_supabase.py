import datetime
import hashlib
import json
import os
import re
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request

from scan_stocks import _parse_iso_ts
import bot.config as config

_json_mem_cache = {}


def _read_json_cached(filepath, default_factory=dict):
    with config._file_lock:
        if not os.path.exists(filepath):
            _json_mem_cache.pop(filepath, None)
            return default_factory() if callable(default_factory) else default_factory
        try:
            mtime = os.path.getmtime(filepath)
            cached = _json_mem_cache.get(filepath)
            if cached is not None and cached['mtime'] == mtime:
                return json.loads(cached['raw'])
            with open(filepath, "r", encoding="utf-8") as f:
                raw = f.read()
            parsed = json.loads(raw)
            _json_mem_cache[filepath] = {'mtime': mtime, 'raw': raw}
            return parsed
        except Exception:
            return default_factory() if callable(default_factory) else default_factory


# ==================== CLOUD PERSISTENCE (SUPABASE) ====================
# โครงสร้างตาราง Supabase (public.user_profiles): แยกแถวตาม user_id เพื่อความยืดหยุ่นสูงสุดและต่อยอด Dashboard ได้ทันที
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").strip().rstrip("/")
SUPABASE_KEY = (
    os.getenv("SUPABASE_KEY")
    or os.getenv("SUPABASE_SERVICE_ROLE_KEY")
    or ""
).strip()
SUPABASE_TABLE = (os.getenv("SUPABASE_TABLE") or "user_profiles").strip()
_RE_SQL_IDENT = re.compile(r'^[A-Za-z_][A-Za-z0-9_]{0,63}$')


def _is_valid_supabase_config(url: str, key: str, table: str) -> bool:
    if not (url and key and table and _RE_SQL_IDENT.match(table)):
        return False
    try:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme == "https" and bool(host):
            return True
        if parsed.scheme == "http" and host in {"localhost", "127.0.0.1"}:
            return True
    except Exception:
        pass
    return False


_SUPABASE_ENABLED = _is_valid_supabase_config(SUPABASE_URL, SUPABASE_KEY, SUPABASE_TABLE)
_SUPABASE_IGNORED_UIDS = {"unit_test_user_888", "test_user_999", "friend_123"}
_SUPABASE_SYNC_DEBOUNCE_SEC = 4.0
_supabase_state_lock = threading.Lock()
_supabase_last_synced_hash = {}
_supabase_sync_timer = None
_supabase_sync_dirty = False
_supabase_write_seq = 0

USER_DATA_FILES = {
    "user_watchlists": config.USER_WATCHLIST_FILE,
    "user_alerts": config.USER_ALERT_FILE,
    "user_portfolios": config.USER_PORTFOLIO_FILE,
}
_suppress_cloud_sync = False


def _compute_user_payload_hash(watchlist, portfolio, alerts) -> str:
    payload = json.dumps(
        {"watchlist": watchlist, "portfolio": portfolio, "alerts": alerts},
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _write_json_local_only(filepath, data):
    with config._file_lock:
        temp_path = None
        try:
            raw = json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False)
            target_dir = os.path.dirname(os.path.abspath(filepath))
            os.makedirs(target_dir, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=target_dir, prefix=".tmp_", suffix=".json", delete=False
            ) as f:
                temp_path = f.name
                f.write(raw)
            os.replace(temp_path, filepath)
            mtime = os.path.getmtime(filepath)
            _json_mem_cache[filepath] = {'mtime': mtime, 'raw': raw}
        except Exception as e:
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass
            print(f"Error saving {filepath}: {e}")


def _supabase_upsert_all_users(force: bool = False) -> bool:
    """ซิงค์เฉพาะข้อมูลผู้ใช้ที่เปลี่ยนแปลงขึ้นตาราง user_profiles บน Supabase แบบแยกแถวรายคน"""
    global _supabase_sync_dirty
    if not (_SUPABASE_ENABLED and _is_valid_supabase_config(SUPABASE_URL, SUPABASE_KEY, SUPABASE_TABLE)):
        return False
    with config._supabase_sync_lock:
        try:
            with _supabase_state_lock:
                start_seq = _supabase_write_seq
                last_hashes = dict(_supabase_last_synced_hash)
            with config._file_lock:
                watchlists = _read_json_cached(config.USER_WATCHLIST_FILE, dict)
                portfolios = _read_json_cached(config.USER_PORTFOLIO_FILE, dict)
                alerts = _read_json_cached(config.USER_ALERT_FILE, dict)
                owner_port = _read_json_cached(config.PORTFOLIO_FILE, dict)
            owner_uid = str(config.DISCORD_OWNER_ID or owner_port.get("owner_id") or "").strip()
            if owner_uid and owner_port.get("holdings"):
                u_port = portfolios.get(owner_uid) or {}
                if not u_port.get("holdings") or _parse_iso_ts(owner_port.get("updated_at")) >= _parse_iso_ts(u_port.get("updated_at")):
                    portfolios = dict(portfolios)
                    portfolios[owner_uid] = owner_port
            all_uids = (set(watchlists.keys()) | set(portfolios.keys()) | set(alerts.keys())) - _SUPABASE_IGNORED_UIDS
            if not all_uids:
                with _supabase_state_lock:
                    if _supabase_write_seq == start_seq:
                        _supabase_sync_dirty = False
                return True
            now_iso = datetime.datetime.now(datetime.timezone.utc).isoformat()
            rows = []
            synced_hashes = {}
            for uid in sorted(all_uids):
                uid_str = str(uid)
                wl = watchlists.get(uid, [])
                pf = portfolios.get(uid, {})
                al = alerts.get(uid, [])
                h = _compute_user_payload_hash(wl, pf, al)
                if not force and last_hashes.get(uid_str) == h:
                    continue
                rows.append(
                    {
                        "user_id": uid_str,
                        "watchlist": wl,
                        "portfolio": pf,
                        "alerts": al,
                        "updated_at": now_iso,
                    }
                )
                synced_hashes[uid_str] = h
            if not rows:
                with _supabase_state_lock:
                    if _supabase_write_seq == start_seq:
                        _supabase_sync_dirty = False
                return True
            url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}?on_conflict=user_id"
            body = json.dumps(rows, ensure_ascii=False, allow_nan=False).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=body,
                method="POST",
                headers={
                    "apikey": SUPABASE_KEY,
                    "Authorization": f"Bearer {SUPABASE_KEY}",
                    "Content-Type": "application/json",
                    "Prefer": "resolution=merge-duplicates,return=minimal",
                },
            )
            with urllib.request.urlopen(req, timeout=10) as resp:
                if 200 <= resp.status < 300:
                    with _supabase_state_lock:
                        _supabase_last_synced_hash.update(synced_hashes)
                        if _supabase_write_seq == start_seq:
                            _supabase_sync_dirty = False
                    return True
                return False
        except urllib.error.HTTPError as e:
            try:
                e.close()
            except Exception:
                pass
            print(f"⚠️ Supabase upsert warning: HTTP {e.code}", flush=True)
            return False
        except Exception as e:
            print(f"⚠️ Supabase upsert warning: {type(e).__name__}", flush=True)
            return False


def _run_debounced_supabase_sync():
    global _supabase_sync_timer
    with _supabase_state_lock:
        _supabase_sync_timer = None
    try:
        config._executor.submit(_supabase_upsert_all_users)
    except Exception:
        pass


def _schedule_supabase_sync():
    global _supabase_sync_timer, _supabase_sync_dirty, _supabase_write_seq
    with _supabase_state_lock:
        _supabase_write_seq += 1
        _supabase_sync_dirty = True
        if _supabase_sync_timer is not None:
            _supabase_sync_timer.cancel()
        timer = threading.Timer(_SUPABASE_SYNC_DEBOUNCE_SEC, _run_debounced_supabase_sync)
        timer.daemon = True
        _supabase_sync_timer = timer
        timer.start()


def _flush_supabase_sync() -> bool:
    global _supabase_sync_timer
    with _supabase_state_lock:
        if _supabase_sync_timer is not None:
            _supabase_sync_timer.cancel()
            _supabase_sync_timer = None
        dirty = _supabase_sync_dirty
    if not dirty:
        return True
    return _supabase_upsert_all_users(force=False)


def restore_user_data_from_supabase() -> bool:
    """ดึงข้อมูลผู้ใช้ทุกคนจากตาราง user_profiles บน Supabase มาลงไฟล์แคชในเครื่องตอนเปิดบอท"""
    global _suppress_cloud_sync
    if not (_SUPABASE_ENABLED and _is_valid_supabase_config(SUPABASE_URL, SUPABASE_KEY, SUPABASE_TABLE)):
        return False
    try:
        url = f"{SUPABASE_URL}/rest/v1/{SUPABASE_TABLE}?select=user_id,watchlist,portfolio,alerts"
        req = urllib.request.Request(
            url,
            method="GET",
            headers={
                "apikey": SUPABASE_KEY,
                "Authorization": f"Bearer {SUPABASE_KEY}",
                "Accept": "application/json",
            },
        )
        with urllib.request.urlopen(req, timeout=10) as resp:
            rows = json.loads(resp.read().decode("utf-8"))
        if not isinstance(rows, list) or not rows:
            return False

        with config._file_lock:
            watchlists = _read_json_cached(config.USER_WATCHLIST_FILE, dict)
            portfolios = _read_json_cached(config.USER_PORTFOLIO_FILE, dict)
            alerts = _read_json_cached(config.USER_ALERT_FILE, dict)
            local_owner_port = _read_json_cached(config.PORTFOLIO_FILE, dict)
            watchlists.pop("unit_test_user_888", None)
            portfolios.pop("unit_test_user_888", None)
            alerts.pop("unit_test_user_888", None)

            owner_portfolio = None
            needs_cloud_push = False
            restored_hashes = {}
            for r in rows:
                uid = str(r.get("user_id") or "").strip()
                if not uid or uid == "unit_test_user_888":
                    continue
                uid_overridden_by_local = False
                if isinstance(r.get("watchlist"), list):
                    watchlists[uid] = r["watchlist"]
                if isinstance(r.get("portfolio"), dict) and r["portfolio"]:
                    rem_p = r["portfolio"]
                    loc_p = portfolios.get(uid) or {}
                    is_owner_row = (config.DISCORD_OWNER_ID and uid == str(config.DISCORD_OWNER_ID)) or str(rem_p.get("owner_id", "")) == uid or str(local_owner_port.get("owner_id", "")) == uid
                    if is_owner_row and local_owner_port.get("holdings"):
                        if _parse_iso_ts(local_owner_port.get("updated_at")) > _parse_iso_ts(loc_p.get("updated_at")):
                            loc_p = local_owner_port
                    rem_ts = _parse_iso_ts(rem_p.get("updated_at"))
                    loc_ts = _parse_iso_ts(loc_p.get("updated_at"))
                    if loc_p.get("holdings") and loc_ts > 0 and (rem_ts == 0 or loc_ts > rem_ts):
                        portfolios[uid] = loc_p
                        needs_cloud_push = True
                        uid_overridden_by_local = True
                    else:
                        portfolios[uid] = rem_p
                    if is_owner_row:
                        owner_portfolio = portfolios[uid]
                if isinstance(r.get("alerts"), list):
                    alerts[uid] = r["alerts"]
                if uid not in _SUPABASE_IGNORED_UIDS and not uid_overridden_by_local:
                    rem_wl = r["watchlist"] if isinstance(r.get("watchlist"), list) else []
                    rem_pf = r["portfolio"] if isinstance(r.get("portfolio"), dict) else {}
                    rem_al = r["alerts"] if isinstance(r.get("alerts"), list) else []
                    restored_hashes[uid] = _compute_user_payload_hash(rem_wl, rem_pf, rem_al)

            _suppress_cloud_sync = True
            try:
                _write_json_local_only(config.USER_WATCHLIST_FILE, watchlists)
                _write_json_local_only(config.USER_PORTFOLIO_FILE, portfolios)
                _write_json_local_only(config.USER_ALERT_FILE, alerts)
                if owner_portfolio:
                    _write_json_local_only(config.PORTFOLIO_FILE, owner_portfolio)
            finally:
                _suppress_cloud_sync = False
        with _supabase_state_lock:
            _supabase_last_synced_hash.update(restored_hashes)
        if needs_cloud_push:
            _supabase_upsert_all_users()
        print(f"☁️ กู้คืนข้อมูลผู้ใช้จาก Supabase สำเร็จ ({len(rows)} ผู้ใช้)", flush=True)
        return True
    except urllib.error.HTTPError as e:
        try:
            e.close()
        except Exception:
            pass
        print(f"⚠️ ดึงข้อมูลจาก Supabase ไม่สำเร็จ: HTTP {e.code}", flush=True)
        return False
    except Exception as e:
        print(f"⚠️ ดึงข้อมูลจาก Supabase ไม่สำเร็จ: {type(e).__name__}", flush=True)
        return False


def _write_json_cached(filepath, data):
    _write_json_local_only(filepath, data)
    if not _suppress_cloud_sync and _SUPABASE_ENABLED and filepath in USER_DATA_FILES.values():
        _schedule_supabase_sync()


# Helper: Per-User Watchlist persistence (Thread-safe & Atomic write with in-memory mtime cache)
def load_user_watchlists():
    return _read_json_cached(config.USER_WATCHLIST_FILE, dict)


def save_user_watchlists(data):
    _write_json_cached(config.USER_WATCHLIST_FILE, data)


def get_user_symbols(user_id_str):
    watchlists = load_user_watchlists()
    return list(watchlists.get(str(user_id_str), []))


def _toggle_watchlist_ticker(user_id: str, sym: str) -> tuple[bool, str, bool]:
    """สลับเพิ่ม/ลบหุ้นใน Watchlist อย่างปลอดภัยภายใต้ _file_lock และจำกัดไม่เกิน 50 ตัว"""
    if not sym:
        return False, "❌ ชื่อหุ้นไม่ถูกต้อง", False
    with config._file_lock:
        watchlists = load_user_watchlists()
        current = list(watchlists.get(user_id, []))
        if sym in current:
            current.remove(sym)
            watchlists[user_id] = current
            save_user_watchlists(watchlists)
            return True, f"🗑️ ลบ `{sym}` ออกจาก Watchlist ส่วนตัวของคุณเรียบร้อยแล้ว (คงเหลือ {len(current)} ตัว)", False
        if len(current) >= config._MAX_WATCHLIST_SIZE:
            return False, f"⚠️ Watchlist ของคุณมีหุ้นครบ {config._MAX_WATCHLIST_SIZE} ตัวแล้ว กรุณาลบตัวที่ไม่ใช้ออกก่อนครับ", False
        current.append(sym)
        watchlists[user_id] = current
        save_user_watchlists(watchlists)
        return True, f"⭐ เพิ่ม `{sym}` เข้า Watchlist ส่วนตัวของคุณเรียบร้อยแล้ว (ปัจจุบันมี {len(current)} ตัว)", True
