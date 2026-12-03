# TraceFlow Collector

โปรแกรมเดสก์ท็อปสำหรับดึง วิเคราะห์ และสรุปรายงานข้อมูล **MES Traceability** (ค่าเริ่มต้นรองรับ Thai SIIX MES และสามารถเปลี่ยน URL / WBS / ขนาดถาดได้เองในแอป) พร้อมฐานข้อมูลแคช SQLite, โหมดยิงบาร์โค้ดสด, โหมดค้นซ้ำตัวที่ Fail/ไม่พบข้อมูล และส่งออกรายงาน Excel / CSV อัตโนมัติ

---

## จุดเด่นและการอัปเกรดจากเวอร์ชันต้นฉบับ (v2.0)

| ด้าน | สิ่งที่ปรับปรุงและเพิ่มเข้ามาใหม่ |
|---|---|
| **ความเสถียร (Reliability)** | ปุ่ม **หยุดการค้นหา (Stop)** ทันทีไม่ต้องปิด Chrome · ระบบ **Auto-Retry** เมื่อเว็บช้าหรือเน็ตสะดุด · กู้คืนและ **Auto-Relogin กลางคัน** อัตโนมัติเมื่อ session หมดอายุ · รองรับ **Headless Mode (ซ่อน Chrome)** |
| **ฐานข้อมูล (SQLite)** | **Thread-safe** ด้วย `RLock` + `busy_timeout` ป้องกัน `database is locked` · แบ่งชุด query `IN (...)` ทีละ 500 ตัวรองรับงานหลายพัน Serial · แยกสถานะ `done` / `not_found` / `error` · **สำรองข้อมูล (Backup)** อัตโนมัติก่อนล้างฐานข้อมูล |
| **โหมดค้นซ้ำ (Smart Re-search)** | เลือกได้ 3 โหมด: **เฉพาะใหม่/ไม่พบ/ผิดพลาด**, **รวมตัวที่เคย Fail** (สำหรับบอร์ดที่ซ่อม/เทสใหม่แล้ว), และ **ค้นซ้ำทั้งหมด** |
| **หน้าตาและการใช้งาน (UI/UX)** | แถบ **KPI Dashboard สดในแอป** (Serial / FPY / Fail / แจ้งเตือน) · หน้าต่าง **ตั้งค่าในแอป** (แก้ URL / WBS / Retry / ขนาดถาดได้โดยไม่ต้องเปิด JSON) · ปุ่ม **วางเลข (Paste)** ไม่ต้องสร้างไฟล์ `.txt` เอง · ปุ่ม **Undo ล่าสุด** ตอนสแกนบาร์โค้ด · Log แยกสี + สลับธีมมืด/สว่าง |
| **รายงาน Excel & CSV** | เพิ่มชีทและตาราง **ไม่พบข้อมูล / ผิดพลาด** พร้อมตำแหน่ง `TRAY / ตัวที่` (ไม่มีเลขตกหล่นเงียบๆ) · เพิ่มคอลัมน์ **% Pass (Yield)** · Zebra striping + เส้นขอบ + จัดหน้าพร้อมพิมพ์แนวนอน · ส่งออก **CSV** สำหรับวิเคราะห์ต่อได้ |

---

## การติดตั้งและรันโปรแกรม

### ความต้องการของระบบ
- **Python 3.11+** (แนะนำ Python 3.12)
- **Google Chrome** (สำหรับโหมดค้นจริง — ไม่ต้องดาวน์โหลดเบราว์เซอร์ของ Playwright เพิ่ม)

### ติดตั้งและเปิดใช้งาน
```powershell
python -m pip install --user -r requirements.txt
python app.py
```

> สามารถกด **"ใช้โหมดทดสอบ (Mock)"** บนหน้า Login เพื่อทดลองใช้งานทุกฟีเจอร์และดูตัวอย่างรายงาน Excel ได้ทันทีโดยไม่ต้องเชื่อมต่อเว็บโรงงาน

---

## โหมดมือถือ (Mobile Web App / PWA + Factory PC Server)

ใช้งานผ่านมือถือทั้ง **Android และ iPhone** โดยเปิด Server ไว้บนเครื่อง PC ในวง LAN โรงงาน 1 เครื่อง (เครื่องที่เข้าเว็บ MES ได้):

```powershell
# เปิดพร้อม HTTPS อัตโนมัติ (แนะนำ เพื่อให้เปิดกล้องสดบนมือถือ Android/iPhone ได้ทันที)
python web_server.py --host 0.0.0.0 --port 8000 --https
```

- Terminal จะแสดงลิงก์ LAN ของเครื่อง PC เช่น `https://192.168.1.25:8000`
- ครั้งแรกบนมือถือจะขึ้นคำเตือนใบรับรอง (Self-signed):
  - **Android (Chrome):** กด **ขั้นสูง (Advanced)** → **ดำเนินการต่อไปยัง...**
  - **iPhone (Safari):** กด **แสดงรายละเอียด** → **ไปที่เว็บไซต์นี้**
- ติดตั้งเป็นแอปบนหน้าจอหลัก:
  - **Android (Chrome):** กดเมนู `⋮` → **เพิ่มลงหน้าจอหลัก / Install App**
  - **iPhone (Safari):** กดปุ่มแชร์ → **เพิ่มไปยังหน้าจอโฮม (Add to Home Screen)**
- **ฟีเจอร์บนมือถือ:**
  - สแกนบาร์โค้ด / QR / DataMatrix ด้วย **📷 กล้องสด** (รองรับทั้ง Android และ iPhone ทำงานแบบ Offline ใน LAN ไม่ต้องต่อเน็ต) หรือ **📸 ถ่ายรูปสแกน** (ใช้ได้แม้เปิดผ่าน HTTP ธรรมดา), เครื่องยิง Bluetooth, วางเลข หรืออัปโหลด `.txt`
  - สั่ง **ค้นหา / หยุด / ค้นซ้ำตัว Fail** จากมือถือพร้อมแถบความคืบหน้าและ Log สด
  - ดู **KPI สด**, แตะ Serial เพื่อดู **History S/N** และดาวน์โหลด **Excel (.xlsx) / CSV / `_Serial.txt`** ลงมือถือทันที

---

## การสร้างไฟล์ `.exe` สำหรับเครื่องหน้างาน (Windows)

```powershell
python -m pip install --user -r requirements-dev.txt
python -m PyInstaller -y --clean TraceFlowCollector.spec
```

- ไฟล์ผลลัพธ์อยู่ที่ `dist/TraceFlowCollector/TraceFlowCollector.exe`
- เวลาย้ายไปเครื่องหน้างาน ให้ก๊อปปี้ **ทั้งโฟลเดอร์ `TraceFlowCollector`** (ต้องมี `_internal` อยู่ข้างไฟล์ `.exe`)
- เครื่องหน้างานต้องมี **Google Chrome** (ไม่จำเป็นต้องติดตั้ง Python)
- ไฟล์ `settings.json` และ `browser_profile/` จะถูกสร้างอัตโนมัติข้างไฟล์ `.exe`

---

## วิธีใช้งานเบื้องต้น

1. **เข้าสู่ระบบ** ด้วยบัญชี MES (รหัสผ่านเก็บเฉพาะในหน่วยความจำ ไม่บันทึกลงไฟล์) หรือเข้า **โหมดทดสอบ (Mock)**
2. **เลือกโฟลเดอร์ปลายทาง** สำหรับเก็บ `tracking.db`, `site_config.json`, `Excel/`, `Scan/`, `Paste/`
3. **นำเข้าเลข Serial** ได้ 3 วิธี:
   - เลือกไฟล์ `.txt` (บรรทัดละ 1 ตัว รองรับอักขระพิเศษ เช่น `[)>06VE...` และไฟล์ไทย `cp874`/`utf-8`)
   - กดปุ่ม **วางเลข (Paste)** เพื่อวางจาก Excel/Notepad โดยตรง
   - คลิกช่อง **หรือสแกน** แล้วยิงบาร์โค้ดทีละตัว (มีกันยิงซ้ำ + ปุ่ม **Undo ล่าสุด**)
4. เลือกช่องค้นหา (`Serial` / `Panel Serial` / `Serial Assembly`), ชนิดถาด (`PCB` / `Radome` หรือกำหนดเองใน `⚙ ตั้งค่า`), และโหมดค้นซ้ำ
5. กด **▶ เริ่มค้นหา** (กด **⏹ หยุด** ได้ทุกเมื่อ ข้อมูลที่ดึงไปแล้วจะถูกบันทึกไว้ครบ)
6. เมื่อเสร็จสิ้น โปรแกรมจะส่งออกไฟล์ Excel และ `_Serial.txt` ให้อัตโนมัติใน `<โฟลเดอร์ปลายทาง>/Excel/<MM-DD-YY>/`

---

## โครงสร้างรายงาน Excel

- **`สรุป`**: ภาพรวม KPI (Serial, Tracking, Model, Fail, ไม่พบข้อมูล, **First Pass Yield**), ตาราง **TRACKING ไม่ตรง** พร้อมตำแหน่งถาด, ตาราง **ไม่พบข้อมูล/ผิดพลาด**, ตารางแยกตาม MODEL (คลิกลิงก์ไปชีทได้), ตารางแยกตาม PROCESS (เรียงตามสายการผลิต + **% Pass / % Fail** + กราฟแท่ง), อาการที่เจอบ่อย 15 อันดับ และ STATION ที่ Fail บ่อย 10 อันดับ
- **`Fail ตาม PROCESS`**: รายการ Serial ที่เคย Fail แยกตาม Process โดยนำตัวที่ผลล่าสุดยัง Fail ขึ้นก่อน (คลิก SERIAL กระโดดไป History ได้)
- **`History SN`**: ประวัติการเข้า Process ของแต่ละ Serial พร้อมสรุปลำดับผล เช่น `Fail ×2 → Not process → Pass`
- **`ไม่พบข้อมูล-ผิดพลาด`**: (แสดงเมื่อมีรายการไม่พบหรือ error) ระบุตำแหน่ง `TRAY / ตัวที่` และสาเหตุ
- **ชีทแยกตาม MODEL**: แบ่งกลุ่มตาม `TRACKING` (แถบสีแดงหากไม่ตรง TRACKING หลัก) พร้อมลิงก์คลิกไป `History SN`
- **โหมดเจาะดู PROCESS เดียว**: เลือก Process จากเมนูแล้วส่งออก จะได้ไฟล์ชีทเดียว `PROCESS <ชื่อ>` เรียงตามลำดับในถาดครบทุกตัว

---

## โหมด Auto SIIX (ครบทั้ง 4 งาน — เทียบเท่า AutoSIIXTool v40 web)

สลับแท็บด้านบนของแอป Desktop เป็น **`⚡ Auto SIIX (4 โหมด)`** หรือเปิดแท็บ **`Auto`** บนมือถือเพื่อสั่งรันบน PC ได้ครบทุกขั้นตอน:

1. **🏭 Production — Trace Record (`/traceability/traceRecord`)**
   - สแกน Tracking (`ตัวเลข-Lot`) ขึ้นคิวอัตโนมัติ เลือกได้หลายไฟล์ `.txt` ในคิวเดียว
   - ยืนยันสวิตช์ S/N เป็น **Manual** ก่อนยิง (กันกดพลาด) · รัน **รอบ 2 อัตโนมัติ** สำหรับตัว `TIMEOUT`/`NG`
   - **ตรวจซ้ำอัตโนมัติ (Auto-Verify)** ใน `/traceability/trace#1` ส่งออก `trace_result_*.csv`, `verify_*.csv` และ `verify_*.xlsx` (แยกชีทละ MODEL)
2. **🔧 Production — Trace Analysis / Rework 13 ขั้น (`/traceability/analysis`)**
   - ครบทั้ง 3 ช่วง: `Analyze Fail Before Process` → `Create Rework Record` (ครบทั้ง **36 Defect Symptoms** และ **Rework Action**) → กด `Reload Data` ที่ Rework S/N แล้วกดดินสอ `Pass` ให้ครบทุกแถว
   - ตรวจ Serial ใน Popup ทุกครั้งก่อนกดยืนยัน (ไม่ตรงสั่ง Cancel ทันที) ส่งออก `rework_result_*.csv`
3. **🛠 Engineer — Cancel SN (`/traceability/snCancel`)**
   - รองรับ **Single / Cascade**, โหมด `Already Cancelled → ลอง Process ถัดไปอัตโนมัติ` และ `หยุดหลังทำ 1 Serial`
   - ส่งออก `cancel_result_*.csv` และ `not_cancelled_*.txt`
4. **🔬 Engineer — Trace Analysis (`/traceability/analysis`)**
   - ค้นหา Serial (ขยาย Start Date 180 วันอัตโนมัติ) → กดดินสอ → ตรวจ Serial ตรงเป๊ะ → กด Update ส่งออก `analysis_result_*.csv`
- มีปุ่ม **หยุด 2 ระดับ** (`■ หยุด` หลังทำตัวปัจจุบันเสร็จ / `‼ ฉุกเฉิน` หรือกด **`Esc`** หยุดทันที), ตัวเลือก `📌 อยู่บนสุดเสมอ`, สแกน 18 หลักอัตโนมัติพร้อมปุ่ม `↩ ครั้งก่อน` และบันทึก `run_log_*.txt` ทุกครั้ง

---

## การทดสอบ (Tests)

```bash
python -m pip install -r requirements-dev.txt
pytest -v
python smoke_test.py
```

---

## โครงสร้างโปรเจกต์

```text
traceflow-collector/
├── app.py                      # หน้าตาโปรแกรม Desktop (Model Tracking + Auto SIIX 4 โหมด)
├── web_server.py               # เซิร์ฟเวอร์ FastAPI สำหรับโหมดมือถือ (LAN / PWA + /api/auto/*)
├── web/                        # หน้าเว็บแอปมือถือ (PWA: HTML/CSS/JS + กล้องสแกนบาร์โค้ด + แท็บ Auto)
├── core/
│   ├── __init__.py             # ข้อมูลชื่อและเวอร์ชันโปรแกรม
│   ├── config.py               # จัดการ settings.json และขนาดถาดที่กำหนดเอง
│   ├── txt_reader.py           # อ่านไฟล์ .txt / ข้อความที่วาง (รองรับหลาย encoding)
│   ├── db.py                   # SQLite แบบ Thread-safe + Chunked query + Backup
│   ├── fetcher.py              # Playwright + Chrome (Stop/Retry/Auto-Relogin/Headless) + Mock
│   ├── excel_writer.py         # สร้างรายงาน Excel, CSV และจัดระเบียบโฟลเดอร์
│   ├── auto_siix.py            # เอ็นจิน Auto SIIX ครบทั้ง 4 โหมด + 36 Defect Symptoms + Mock
│   └── auto_siix_ui.py         # หน้าตา GUI แผงควบคุม Auto SIIX ใน Desktop App
├── tests/                      # ชุด Unit & API Tests (pytest)
├── sample/numbers.txt          # ไฟล์ตัวอย่างข้อมูลจำลองสำหรับทดสอบ
├── site_config.example.json    # ตัวอย่างไฟล์ตั้งค่าเว็บ
├── TraceFlowCollector.spec     # สเปกสำหรับสร้าง .exe ด้วย PyInstaller
├── smoke_test.py               # สคริปต์ทดสอบ End-to-End ในโหมด Mock
└── .github/workflows/ci.yml    # GitHub Actions CI (Test + Build Windows .exe)
```

---

## ความปลอดภัยและข้อมูลส่วนตัว

- โปรแกรม **ไม่บันทึกรหัสผ่านลงไฟล์** เก็บเฉพาะในหน่วยความจำระหว่างเปิดโปรแกรม
- **ไม่ถอดรหัสหรือดึง Token** จากระบบโดยตรง ทำงานผ่านหน้าเว็บ Chrome ปกติ
- `.gitignore` ป้องกันการอัปโหลด `browser_profile/`, `settings.json`, `site_config.json`, `*.db`, `Excel/`, `Scan/` ขึ้น GitHub โดยอัตโนมัติ
