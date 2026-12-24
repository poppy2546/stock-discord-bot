# แผนการย้ายระบบแจ้งเตือนหุ้นอัตโนมัติขึ้น GitHub Actions

## 1. เป้าหมาย
ให้ระบบแจ้งเตือนราคาหุ้นและสัญญาณฉุกเฉิน (Flash Move / VIX Panic) ทำงานอัตโนมัติผ่าน **GitHub Actions** แม้ปิดคอมพิวเตอร์อยู่ โดย **ฟรี 100% ไม่ต้องผูกบัตร และไม่ต้องกดรีนิว** และใช้ **Supabase** ชุดเดียวกับบอท Discord ในเครื่อง (`start_bot.bat`)

## 2. สถาปัตยกรรมและ Workflow

```mermaid
flowchart TD
    Cron["GitHub Actions Schedule<br/>ทุก 15 นาที จ.-ศ. (13:00-22:00 UTC)"] --> Gate["เช็กเวลาตลาดสหรัฐฯ<br/>bot.alerts.get_us_market_state()"]
    Manual["workflow_dispatch<br/>(กดรันทดสอบเองได้)"] --> Restore
    Gate -->|"ตลาดปิด"| Skip["จบงานทันที (ไม่ยิง API / ไม่เสียเวลา)"]
    Gate -->|"ตลาดเปิด"| Restore["ดึงข้อมูลล่าสุดจาก Supabase<br/>user_alerts & user_portfolios"]
    Restore --> Fetch["ดึงราคาล่าสุดจาก Yahoo Finance<br/>(หุ้น Alert + พอร์ต + ^VIX)"]
    Fetch --> Check["ตรวจสอบเงื่อนไข<br/>1) Price Alert <= / >= target<br/>2) Emergency ±5% หุ้น / ±2.5% ETF / VIX Panic"]
    Check -->|"ไม่เข้าเงื่อนไข"| Log["บันทึก log สรุปสั้น ๆ และจบงาน"]
    Check -->|"เข้าเงื่อนไข"| Send["ส่งแจ้งเตือนเข้า Discord Webhook<br/>(discord_notifier._post_discord_json)"]
    Send --> Mark["อัปเดตสถานะ triggered / emergency state<br/>กลับขึ้น Supabase เพื่อกันส่งซ้ำ"]
```

## 3. การแบ่งหน้าที่ของระบบ
| ส่วน | รันที่ไหน | หน้าที่ |
| :--- | :--- | :--- |
| **แจ้งเตือนราคา & ฉุกเฉิน (24/7 ตอนปิดคอม)** | GitHub Actions (`poppy2546/stock-discord-bot`, `PUBLIC`) | เช็กราคาทุก 15 นาทีช่วงตลาดสหรัฐฯ เปิด ส่งเข้า Discord Webhook ฟรีไม่จำกัดนาที |
| **คำสั่งโต้ตอบ Discord (`/add`, `/scan`, `/portfolio`)** | เครื่องส่วนตัว (`start_bot.bat`) | จัดการ Watchlist / Alert / พอร์ต และซิงค์ข้อมูลขึ้น Supabase ทันที |
| **ฐานข้อมูลกลาง** | Supabase (`user_profiles`) | แหล่งข้อมูลร่วมระหว่างบอทในเครื่องกับ GitHub Actions |

## 4. ขั้นตอนการลงมือทำ (ทั้งหมด AI ทำให้ผ่าน `gh` CLI)

### ขั้นที่ 1: ตรวจสอบไฟล์เดิมที่แก้ค้าง
- ตรวจ `git diff scripts/check_alerts_once.py` เพื่อไม่ให้กระทบสคริปต์ read-only เดิมของ Antigravity

### ขั้นที่ 2: สร้างสคริปต์รันสำหรับ GitHub Actions (`scripts/run_github_alerts.py`)
- Reuse ฟังก์ชันที่มีอยู่แล้วในโปรเจกต์ (ไม่เขียนซ้ำ):
  - `bot.config` (โหลด env + `certifi` SSL)
  - `bot.alerts.get_us_market_state()` (รองรับ DST ตลาดสหรัฐฯ อัตโนมัติ)
  - `bot.alerts.detect_emergency_signals()` (กรอง `expected_bar_date` กันแจ้งเตือนราคาเก่า)
  - `bot.storage_supabase` (ดึงและบันทึกสถานะ `triggered` กลับ Supabase กันแจ้งเตือนซ้ำ)
  - `discord_notifier._is_valid_discord_webhook_url()` และ `_post_discord_json()`
- รองรับ flag `--force` สำหรับกดรันทดสอบนอกเวลาตลาด (โดยค่าเริ่มต้น `workflow_dispatch` ใช้ทดสอบได้ทันที)
- รองรับ `--dry-run` สำหรับทดสอบในเครื่องก่อน push โดยไม่แก้ข้อมูลจริงใน Supabase

### ขั้นที่ 3: สร้างไฟล์ Workflow (`.github/workflows/stock-alerts.yml`)
- **Trigger:**
  - `schedule`: `*/15 13-22 * * 1-5` (ครอบคลุมทั้งช่วง DST EDT 13:30–20:15 UTC และ EST 14:30–21:15 UTC; ให้โค้ด Python เช็ก `get_us_market_state()` กรองเวลาจริงอีกชั้น)
  - `workflow_dispatch`: รองรับ input `dry_run` และ `force`
- **Security:**
  - `permissions: contents: read` (สิทธิ์ต่ำสุด)
  - `concurrency: stock-alerts` (กันรันซ้อนกัน)
  - ใช้ `actions/checkout@v4` และ `actions/setup-python@v5` (`python-version: "3.11"`) พร้อม cache pip
  - อ่านค่าความลับจาก GitHub Secrets เท่านั้น ไม่พิมพ์ secret ลง log

### ขั้นที่ 4: ตั้งค่า GitHub Secrets ผ่าน `gh secret set`
- อ่านค่าจาก `.env` ในเครื่องแล้วส่งตรงเข้า GitHub Secrets (ไม่แสดงค่าลับในแชท/log):
  - `SUPABASE_URL`
  - `SUPABASE_KEY`
  - `DISCORD_WEBHOOK_URL`
  - `DISCORD_OWNER_ID` (สำหรับแท็ก/อ้างอิงผู้ใช้ตามต้องการ)
- หมายเหตุ: ตรวจสอบให้แน่ใจว่า repository `poppy2546/stock-discord-bot` **ไม่มีไฟล์ `.env` หลุดขึ้น git**

### ขั้นที่ 5: ทดสอบในเครื่องก่อน Push
- รัน `python scripts/run_github_alerts.py --dry-run --force`
- ตรวจว่าเชื่อมต่อ Supabase, Yahoo Finance และสร้าง payload แจ้งเตือนถูกต้อง

### ขั้นที่ 6: Commit, Push และทดสอบรันจริงบน GitHub Actions
- Commit เฉพาะไฟล์ที่เกี่ยวข้อง (`.github/workflows/stock-alerts.yml`, `scripts/run_github_alerts.py`, `docs/GITHUB_ACTIONS_ALERT_PLAN.md`)
- `git push origin main`
- สั่ง `gh workflow run stock-alerts.yml -f dry_run=true -f force=true`
- เช็กสถานะรันด้วย `gh run list` / `gh run view` ให้ขึ้นสีเขียว (`success`)

## 5. ข้อจำกัดที่ควรรู้
- GitHub Actions `schedule` อาจหน่วง 1–5 นาทีในช่วงคนใช้เยอะ (ยอมรับได้สำหรับแจ้งเตือนราคาหุ้น)
- `workflow` ตัวนี้ทำหน้าที่ **แจ้งเตือนขาออก** เท่านั้น ไม่รับคำสั่ง `/add`, `/scan` บน Discord (ส่วนนั้นยังใช้ `start_bot.bat` ในเครื่อง)
- ข้อมูล Alert ที่ส่งออกผ่าน Webhook จะ**ไม่ส่งข้อมูลต้นทุน/พอร์ตส่วนตัว** ถ้าไม่เปิดใช้งานเพิ่มเติม
- ต้องระวังเรื่องสิทธิ์ Webhook URL: ทุกคนในช่อง Discord ที่ Webhook ชี้ไปจะเห็นข้อความแจ้งเตือนราคา
- ถ้าไม่ต้องการให้ repo เป็น `PUBLIC` สามารถเปลี่ยนเป็น `PRIVATE` ได้ (มีโควต้าฟรี 2,000 นาที/เดือน — ถ้ารันทุก 15 นาทีเฉพาะวันตลาดเปิด ~8.5 ชม./วัน ≈ ~700–1,000 นาที/เดือน ยังอยู่ในโควต้าฟรี)
