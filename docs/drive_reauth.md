# ขอ refresh token ใหม่ให้มีสิทธิ์อ่าน consensus import (round K7, 2026-12-07)

**ทำไม:** scheduled task ของ Claude เขียน `consensus_import.json` ลงโฟลเดอร์ Drive เดียวกับ `portfolio.json`
ผ่าน Google Drive connector แต่ token เดิมของแอปมีแค่ scope `drive.file` (แอปเห็นเฉพาะไฟล์ที่แอปสร้างเอง)
แอปจึงมองไม่เห็นไฟล์นี้ และหุ้นที่ FMP ไม่ครอบคลุมใช้ consensus เก่าจาก Yahoo (หมดอายุ 2026-12-15)

ตั้งแต่ K7 แอปขอ `drive.readonly` เพิ่ม **เฉพาะตัวอ่านไฟล์ import** และโค้ดอ่านได้แค่ไฟล์เดียว:
`consensus_import.json` ที่อยู่ในโฟลเดอร์ของ `portfolio.json` (`sources/gdrive_store.read_store_folder_json`)
ส่วนการอ่าน/เขียน `portfolio.json` ยังใช้ `drive.file` อย่างเดียวเหมือนเดิม — token เก่าจึงยังใช้ได้
แค่ consensus import จะขึ้นว่า "สิทธิ์ Google Drive ไม่พอ" จนกว่าจะเปลี่ยน token

ใช้เวลา ~5 นาที ทำบนเครื่อง Windows ของคุณ

## ขั้นตอน (OAuth: วิธีที่ใช้อยู่)

1. **Google Cloud Console** → โปรเจกต์ `portfolio-deep` → **Google Auth Platform → Data Access**
   → **Add or remove scopes** → ติ๊ก `.../auth/drive.readonly` (ช่อง *restricted scopes*) → **Update** → **Save**
   - ขั้นนี้แนะนำให้ทำ: รายการนี้คือสิ่งที่หน้า consent บอกผู้ใช้ และใช้ตอนส่งตรวจ (verification)
     แอปที่ยังไม่ผ่านการตรวจขอ scope นี้ได้ โดยจะเห็นหน้าเตือน "Google hasn't verified this app"
   - ถ้าข้ามขั้นนี้แล้วขั้นที่ 3 ขึ้น error เรื่อง scope ให้กลับมาทำขั้นนี้
2. เปิด **PowerShell** ในโฟลเดอร์โปรเจกต์ (ที่มี `app.py`) ที่ดึงโค้ด round-k7 แล้ว
   ```powershell
   pip install google-auth-oauthlib google-api-python-client
   python -m tools.get_gdrive_token
   ```
   - วาง **Client ID** และ **Client Secret** เดิม (Credentials → OAuth client ของคุณ;
     ถ้า secret ถูกซ่อน `****` ให้กด **+ Add secret** สร้างใหม่ แล้วอัปเดต `GDRIVE_OAUTH_CLIENT_SECRET` บน Render ด้วย)
3. เบราว์เซอร์เปิดหน้า consent → เลือกบัญชีของคุณ → ถ้าขึ้น "Google hasn't verified this app" กด **Advanced → Continue**
   → **ติ๊กทั้งสองช่อง** (ดู/ดาวน์โหลดไฟล์ทั้งหมดใน Drive และ ดู/แก้ไขไฟล์ที่แอปนี้สร้าง) → **Continue**
   - ถ้าไม่ได้ติ๊กครบ สคริปต์จะหยุดและบอกว่าขาด scope ไหน
4. สคริปต์ **คัดลอก refresh token ลง clipboard** (ไม่แสดงบนจอ ไม่เขียนลงไฟล์) และบอก 4 ตัวท้ายให้ตรวจ
   - เครื่องที่ไม่มี clipboard: `python -m tools.get_gdrive_token --show` (พิมพ์บนจอ — อย่าเซฟลงไฟล์)
5. **Render** → service → **Environment** → `GDRIVE_OAUTH_REFRESH_TOKEN` → **Edit** → วาง (Ctrl+V) → **Save Changes**
   (Render จะ redeploy เอง) Client ID เดิมไม่ต้องแก้
6. หลัง deploy (โค้ด round K7b ขึ้นไป): กด **Run Fundamental Refresh** แล้วดู
   - ป้าย Drive บนแถบบน: ต้องไม่มี `· consensus ✗` (วางเมาส์ดูรายละเอียดได้)
   - การ์ดหุ้นที่ FMP ไม่ครอบคลุม (AXON CELH ELV HCA LLY MELI NFLX ORCL REGN TMDX UNH): flag
     `consensus จาก Bigdata (นำเข้า 2026-12-xx)` และป้าย consensus สีส้ม ไม่มี flag `ไม่ได้ใช้ consensus import: ...`
     และไม่มี `consensus import not used: ...`
   - ถ้ายังเห็น `consensus import not used: rejected: stale` = ไฟล์เก่าเกิน 30 วัน ให้ดูว่า scheduled task รอบล่าสุดรันสำเร็จ
   - ถ้าเห็น `consensus import not used: ... fiscal years do not line up` = ปีงบในไฟล์ไม่ตรงกับ 10-K ล่าสุด (ก่อน K7b ทุกหุ้นขึ้นแบบนี้
     เพราะโค้ดเทียบกับไตรมาสล่าสุดแทน 10-K, E148)
   - ผลที่คาดไว้จากการ replay บน store K6 (2026-12-08): LLY fair value ~1063 → ~843 และ rating HOLD / Accumulate → HOLD,
     MELI −5%, หุ้นอื่นเปลี่ยนไม่เกินไม่กี่ % (ตัวเลขจริงขึ้นกับราคาและ consensus วันที่กด)
   - ล้าง clipboard (copy ข้อความอื่นทับ)

## สถานะ Testing / Production ของ OAuth consent screen

- `drive.readonly` เป็น **restricted scope** ของ Google
- แอปที่อยู่สถานะ **Testing**: test user ที่อยู่ในรายชื่อ (เจ้าของบัญชี) ขอ restricted scope ได้โดยไม่ต้องส่งตรวจ
  แต่ **token ของ test user หมดอายุใน 7 วัน** ([Google: Manage App Audience](https://support.google.com/cloud/answer/15549945))
  ถ้าแอปยังเป็น Testing อยู่ จะต้องขอ token ใหม่ทุกสัปดาห์ (ป้าย Drive จะขึ้น error)
- แอปสถานะ **In production** ที่ยังไม่ผ่านการตรวจ: ขอได้ แต่จะเห็นหน้า "unverified app" และมีเพดานผู้ใช้ใหม่ 100 คน
  ตลอดอายุโปรเจกต์ (ใช้คนเดียวจึงไม่กระทบ); token ไม่หมดอายุ 7 วัน
- ทั้งสองแบบไม่ต้องส่งแอปให้ Google ตรวจ สำหรับการใช้คนเดียว

## ถ้าใช้ Service Account (GDRIVE_SA_JSON)

ไม่ต้องสร้าง token ใหม่: ตัวอ่านไฟล์ import ขอ `drive.file` + `drive.readonly` ให้ service account เอง
ส่วน client ของ `portfolio.json` ยังใช้ `drive.file` อย่างเดียว (เหมือน OAuth, E151) จึงไม่เห็นไฟล์อื่นที่แชร์ให้ service account
แค่ต้อง **แชร์โฟลเดอร์ของ portfolio.json ให้อีเมล service account** (สิทธิ์ Viewer ก็พอสำหรับอ่านไฟล์ import)

## ความปลอดภัย

- refresh token = กุญแจ Drive ของคุณ — ห้าม commit ห้ามแชร์ ห้ามวางในแชท
- `drive.readonly` ให้สิทธิ์อ่านทั้ง Drive ในระดับ token แต่โค้ดอ่านแค่ไฟล์เดียว (ชื่อ + โฟลเดอร์แม่ตรงกัน)
  และมี test (`tests/test_round_k7.py` K7-1b) ที่แดงถ้าโค้ดเลิกกรองโฟลเดอร์
- ถอนสิทธิ์ได้ทุกเมื่อที่ https://myaccount.google.com/permissions
