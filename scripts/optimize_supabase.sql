-- Supabase Nano-Tier Diagnostics & Safe Tuning Script
-- รันใน Supabase Dashboard -> SQL Editor

-- ============================================================
-- 1. DIAGNOSTICS (Read-Only): ตรวจหาสาเหตุ Slow Queries / RAM / Bloat
-- ============================================================

-- 1.1 ดู 10 Query ที่ช้าที่สุด
SELECT
    left(query, 120) AS query,
    calls,
    round(mean_exec_time::numeric, 1) AS avg_ms,
    round(total_exec_time::numeric, 1) AS total_ms
FROM pg_stat_statements
ORDER BY mean_exec_time DESC
LIMIT 10;

-- 1.2 ดู Connections ที่เปิดอยู่แยกตาม user / application / state
SELECT
    usename,
    application_name,
    state,
    count(*) AS connections
FROM pg_stat_activity
GROUP BY 1, 2, 3
ORDER BY 4 DESC;

-- 1.3 ดูขนาดตารางและ Dead Tuples (Table Bloat)
SELECT
    relname,
    n_live_tup,
    n_dead_tup,
    pg_size_pretty(pg_total_relation_size(relid)) AS total_size
FROM pg_stat_user_tables
ORDER BY pg_total_relation_size(relid) DESC;

-- 1.4 ดู Extensions ที่เปิดใช้งานอยู่ (ปิดตัวที่ไม่ได้ใช้ใน Dashboard -> Database -> Extensions)
SELECT
    extname,
    extversion
FROM pg_extension
ORDER BY extname;


-- ============================================================
-- 2. SAFE NANO-TIER TUNING: จำกัด Memory ต่อ Query และตัด Realtime ที่ไม่ใช้
-- ============================================================

ALTER ROLE authenticator SET statement_timeout = '10s';
ALTER ROLE authenticator SET idle_in_transaction_session_timeout = '30s';
ALTER ROLE authenticator SET work_mem = '2MB';

-- เอา public.user_profiles ออกจาก supabase_realtime Publication เฉพาะเมื่อเปิดอยู่
DO $$
BEGIN
    IF EXISTS (
        SELECT 1
        FROM pg_publication_tables
        WHERE pubname = 'supabase_realtime'
          AND schemaname = 'public'
          AND tablename = 'user_profiles'
    ) THEN
        EXECUTE 'ALTER PUBLICATION supabase_realtime DROP TABLE public.user_profiles';
    END IF;
END
$$;


-- ============================================================
-- 3. MAINTENANCE (ต้องรันแยกทีละคำสั่ง ห้ามรันรวมใน Transaction Block)
-- ============================================================
-- 1) Highlight เฉพาะบรรทัด VACUUM ด้านล่าง แล้วกด Run แยกต่างหาก:
--    VACUUM (ANALYZE) public.user_profiles;
--
-- 2) หลังจากรันเสร็จ ให้กด Restart database 1 ครั้งที่:
--    Supabase Dashboard -> Project Settings -> General -> Restart database
