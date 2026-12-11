# แผนระบบแจ้งเตือนหุ้นอัตโนมัติในแชท Antigravity (Scheduled Automation)

## 1. เป้าหมาย
ให้ Antigravity ปลุกตัวเองขึ้นมาเช็กราคาหุ้นเทียบกับรายการ Alert อัตโนมัติเฉพาะช่วงตลาดสหรัฐฯ เปิด และส่งบทวิเคราะห์พร้อมแผนรับมือเข้าแชททันทีเมื่อมีหุ้นแตะเป้า (โดยไม่รบกวนเมื่อยังไม่แตะเป้า)

## 2. สถาปัตยกรรมระบบ

```mermaid
flowchart LR
    Cron["Antigravity Schedule Sidecar<br/>(จ.-ศ. 21:30-04:00 น. ทุก 30 นาที)"] --> Agent["Antigravity Agent<br/>(reuse-conversation)"]
    Agent --> Skill["Skill: stock-alert-watcher"]
    Skill --> Script["scripts/check_alerts_once.py"]
    Script --> Storage["Supabase / user_alerts.json"]
    Script --> YF["Yahoo Finance (via bot.config certifi)"]
    Agent -->|"ไม่แตะเป้า"| Quiet["ตอบสถานะสั้น 1 บรรทัด"]
    Agent -->|"แตะเป้า"| Brief["ค้นข่าวล่าสุด + เทียบพอร์ต + สรุปแผนช้อน/ถือ/หั่น"]
```

## 3. องค์ประกอบที่สร้าง

| องค์ประกอบ | ตำแหน่ง | หน้าที่ |
| :--- | :--- | :--- |
| **1. แผนงาน (Markdown)** | `docs/AUTOMATION_ALERT_PLAN.md` | เอกสารออกแบบและขั้นตอนเปิดใช้งาน |
| **2. สคริปต์เช็ก Alert** | `scripts/check_alerts_once.py` | ดึง Alert ล่าสุด (Supabase/Local) + เช็กราคาปัจจุบัน + ส่งออก JSON แบบอ่านง่าย ไม่แก้ไฟล์จริง |
| **3. สกิล (Skill)** | `C:\Users\jo\.gemini\skills\stock-alert-watcher\SKILL.md` | คู่มือให้ Agent รู้วิธีรันสคริปต์ อ่านพอร์ต ค้นข่าว และสรุปผลภาษาไทยแบบกระชับ |
| **4. Scheduled Automation** | `US Stock Alert Watcher` | ตั้งเวลา Cron (`CRON_TZ=Asia/Bangkok */30 21-23,0-4 * * 1-5`) พร้อม `--reuse-conversation` ให้รายงานในแชทเดียว |

## 4. การแบ่งหน้าที่กับบอท Discord เดิม
- **บอท Discord (Cloud):** เฝ้าราคาถี่ทุก **3 นาที** (ฟรี 0 token) และรับคำสั่งตั้ง/ลบ Alert แบบก๊อปวาง
- **Antigravity Automation:** เช็กทุก **30 นาที** เฉพาะช่วงตลาดสหรัฐฯ เปิด (จ.–ศ.) เพื่อลดการใช้โควตา และทำหน้าที่ **วิเคราะห์เชิงลึกอัตโนมัติ** ทันทีเมื่อราคาแตะเป้าหรือใกล้เป้า (< 1.5%)

## 5. ขั้นตอนเปิดใช้งาน
1. เปิดหน้า **Automations Dashboard** ใน Antigravity
2. เปิดสวิตช์ **`US Stock Alert Watcher`**
3. รัน Test Run 1 ครั้งเพื่อยืนยันสิทธิ์คำสั่ง (`agent_permissions`) ให้พร้อมทำงานแบบ Unattended
