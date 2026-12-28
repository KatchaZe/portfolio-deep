# งบรายไตรมาสจาก Webull (TSM, ASML, NVO)

`tools/webull_sync.py` รันบน Windows ของผู้ใช้ทุกวันพุธและเสาร์ 20:00 ดึงงบ 3 ตัวจาก Webull แล้วอัปโหลด
`webull_quarterly.json` ขึ้น Drive แอปอ่านไฟล์นี้ตอน Refresh (`sources/quarterly_import.py`)

- **ติดตั้ง (คำสั่งเดียว ให้ pip เลือก protobuf ที่ SDK ของ Webull ใช้ได้):** `pip install webull-openapi-python-sdk keyring google-api-python-client google-auth-oauthlib`
- **ตั้งค่า:** `python webull_sync.py setup` ในโฟลเดอร์ที่มี venv ของ Webull
- **ดูผล:** `webull_sync.log` ในโฟลเดอร์เดียวกัน
- **key อยู่ที่ไหน:** Windows Credential Manager เท่านั้น ห้ามใส่บน Render เพราะ key ของ Webull ส่งคำสั่งซื้อขายได้
- **สิทธิ์ Drive:** `drive.file` ด้วย OAuth client ตัวเดียวกับแอป เห็นเฉพาะไฟล์ที่แอปสร้าง
- **Webull ให้อนุมัติใหม่:** เกิดเมื่อไม่ได้เรียก API 15 วันติดกัน กด Authorize ในแอป Webull ภายใน 5 นาที หรือรันสคริปต์ใหม่
- **ยกเลิก:** `Unregister-ScheduledTask -TaskName "Portfolio Webull Sync"`
