# vseries-watermark

ระบบ daemon ลบ watermark "โรงหยก" + ลายน้ำกลม จากไฟล์ MP4 อัตโนมัติบน Ubuntu

---

## สารบัญ

1. [ภาพรวมระบบ](#1-ภาพรวมระบบ)
2. [การติดตั้งครั้งแรก](#2-การติดตั้งครั้งแรก)
3. [คู่มือใช้งานประจำวัน](#3-คู่มือใช้งานประจำวัน)
4. [การตรวจสอบสถานะและ log](#4-การตรวจสอบสถานะและ-log)
5. [การจัดการไฟล์ที่ failed / no_logo](#5-การจัดการไฟล์ที่-failed--no_logo)
6. [การปรับ config](#6-การปรับ-config)
7. [การ re-process / reset](#7-การ-re-process--reset)
8. [การแก้ปัญหา](#8-การแก้ปัญหา)
9. [การถอนการติดตั้ง](#9-การถอนการติดตั้ง)
10. [Security & ข้อควรระวัง](#10-security--ข้อควรระวัง)

---

## 1. ภาพรวมระบบ

### ทำอะไร

1. สแกน `/storage/vseries/{ซีรีส์}/{ตอน}.mp4` ทุก ๆ 1 ชม.
2. ถ้าเจอไฟล์ใหม่ที่ยังไม่เคย process:
   - Backup ต้นฉบับไปที่ `/storage/_vseries_backup/{ซีรีส์}/{ตอน}.mp4`
   - หา logo "โรงหยก" ในวิดีโออัตโนมัติ
   - ถ้าเจอ → ลบ logo + ลบ text watermark "rongyok.com" → เขียนทับที่ path เดิม
   - ถ้าไม่เจอ logo → ถือว่าคลิปไม่มี watermark ข้ามไป ไม่แตะไฟล์
3. ส่ง Telegram แจ้งเตือนผลลัพธ์พร้อมภาพ before/after
4. จดสถานะใน SQLite — รันใหม่ครั้งถัดไปจะข้ามไฟล์ที่ done แล้ว

### คุณสมบัติ

- **Auto-detect** ตำแหน่ง logo อัตโนมัติด้วย temporal-mean + SQDIFF
- **Auto-scale** ตาม resolution (608p / 720p / 1080p / etc.)
- **ลบ text watermark** ที่ตำแหน่งคงที่ (กำหนดใน config — scale ตาม resolution)
- **State tracking** (SQLite) — ไม่ process ซ้ำ
- **Atomic file ops** — crash กลางทางไฟล์เดิมไม่หาย
- **Backup** ต้นฉบับถาวร
- **Telegram alert** + screenshot before/after
- **Systemd service** — รันตลอดเวลา
- **Lockfile** กันรันซ้อน
- **Graceful shutdown** บน SIGTERM/SIGINT

### โครงสร้างโฟลเดอร์

| Path | คำอธิบาย |
|---|---|
| `/storage/vseries/{ซีรีส์}/{ตอน}.mp4` | input + output (ทับที่เดิม) |
| `/storage/_vseries_backup/{ซีรีส์}/{ตอน}.mp4` | backup ต้นฉบับถาวร |
| `/opt/vseries-watermark/` | source + venv + logo.png |
| `/etc/vseries-watermark/config.yml` | config (permission 600) |
| `/var/lib/vseries-watermark/state.db` | SQLite state |
| `/run/vseries-watermark.lock` | lockfile |

---

## 2. การติดตั้งครั้งแรก

### 2.1 ระบบที่ต้องการ

- Ubuntu 20.04+ (หรือ Debian-based อื่น)
- มี `sudo` permission
- พื้นที่ disk: 2× ขนาด video collection (เก็บทั้ง original + backup)
- RAM: 2 GB+
- CPU: ยิ่ง core เยอะยิ่งเร็ว (ffmpeg ใช้ทุก core)

### 2.2 ขั้นตอนติดตั้ง

```bash
# ── บนเครื่อง dev / mac ของคุณ ──
# 1. คัดลอก folder ทั้งหมดไปยัง server
scp -r vseries-watermark/ user@server.example.com:/tmp/

# ── ssh เข้า Ubuntu server ──
ssh user@server.example.com

# 2. รัน install.sh (จะติดตั้ง ffmpeg + python venv + systemd)
cd /tmp/vseries-watermark
sudo ./install.sh
```

`install.sh` จะ:
- `apt install ffmpeg python3-venv python3-pip libgl1 libglib2.0-0`
- สร้าง `/opt/vseries-watermark/venv/` แล้ว `pip install opencv-python-headless numpy pyyaml requests`
- คัดลอกไฟล์ source ไป `/opt/vseries-watermark/`
- สร้าง `/etc/vseries-watermark/config.yml` (ครั้งแรกเท่านั้น — รันซ้ำจะไม่เขียนทับ)
- ติดตั้ง systemd unit (ยังไม่ start)

### 2.3 ตั้งค่า Telegram

```bash
sudo nano /etc/vseries-watermark/config.yml
```

แก้ส่วน `telegram`:

```yaml
telegram:
  enabled: true
  token: "8604497829:AAHuyF9..."      # ← ใส่ token จริง
  chat_id: "6795775557"                # ← ใส่ chat_id จริง
  notify_on:
    success: true     # แจ้งเมื่อแปลงเสร็จ พร้อมภาพ before/after
    failed: true      # แจ้งเมื่อล้มเหลว
    skip: false       # ไม่แจ้งเมื่อ skip (กัน spam)
```

**วิธีหา token + chat_id:**
1. Telegram คุย [@BotFather](https://t.me/BotFather) → `/newbot` → ตั้งชื่อ → ได้ token
2. ส่งข้อความใด ๆ ไปยัง bot ใหม่
3. เปิด `https://api.telegram.org/bot<TOKEN>/getUpdates` → หา `chat.id` ในผลลัพธ์

### 2.4 ทดสอบรอบเดียวก่อน enable service

วาง mp4 ทดสอบ 1-2 ไฟล์ใน `/storage/vseries/test/` แล้วรัน:

```bash
sudo /opt/vseries-watermark/venv/bin/python3 \
    /opt/vseries-watermark/watcher.py \
    --config /etc/vseries-watermark/config.yml \
    --once
```

ดูผล:
- มีข้อความ `✅ done: ...` = ทำงานปกติ
- ไฟล์เดิมใน `/storage/vseries/test/` จะถูกแทนที่ด้วยเวอร์ชันที่ลบ watermark แล้ว
- เปิดดูใน video player ว่า watermark หายไหม
- ดู backup ที่ `/storage/_vseries_backup/test/`
- ถ้า Telegram ตั้งไว้ → ควรได้ภาพ before/after

### 2.5 เปิด service ให้รันตลอด

```bash
sudo systemctl enable --now vseries-watermark
```

`enable` = boot ทุกครั้งจะ start อัตโนมัติ
`--now` = start ทันทีไม่ต้องรอ reboot

ดู log real-time:

```bash
sudo journalctl -u vseries-watermark -f
```

---

## 3. คู่มือใช้งานประจำวัน

### 3.1 เพิ่มไฟล์ใหม่

แค่วางไฟล์ไว้ใน `/storage/vseries/{ซีรีส์}/` ที่มีอยู่ หรือสร้างโฟลเดอร์ซีรีส์ใหม่ก็ได้

```bash
# ตัวอย่าง — วางไฟล์ใหม่
sudo cp /path/to/ทายาทลับ_EP25.mp4 /storage/vseries/ทายาทลับ/
sudo cp /path/to/ทายาทลับ_EP26.mp4 /storage/vseries/ทายาทลับ/
```

ภายในไม่เกิน 1 ชม. daemon จะสแกนเจอและประมวลผลให้อัตโนมัติ

ถ้าอยากให้มัน process ทันทีโดยไม่รอ:

```bash
sudo systemctl restart vseries-watermark
```

(restart จะ trigger scan รอบใหม่ทันที)

### 3.2 ดูผลใน Telegram

ทุกครั้งที่ daemon แปลงไฟล์เสร็จ คุณจะได้ข้อความ:

```
✅ แปลงเสร็จ
ทายาทลับ/EP25.mp4
resolution: 720x1280
score: 0.880
logo: (560, 25, 141, 130)
[ภาพ before]  [ภาพ after]
```

ถ้าล้มเหลว:

```
❌ แปลงล้มเหลว
ทายาทลับ/EP25.mp4
attempt=2
ffmpeg exit 1
```

### 3.3 ดูว่ามีไฟล์ใหม่ที่ยังไม่ process กี่ไฟล์

```bash
# ทั้งหมดใน /storage/vseries
sudo find /storage/vseries -name "*.mp4" -type f | wc -l

# ที่ done แล้ว
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT COUNT(*) FROM files WHERE status='done'"

# ค้างอยู่ (ยังไม่เคย process)
diff <(sudo find /storage/vseries -name "*.mp4" -type f | sort) \
     <(sudo sqlite3 /var/lib/vseries-watermark/state.db \
       "SELECT path FROM files" | sort)
```

---

## 4. การตรวจสอบสถานะและ log

### 4.1 สถานะ service

```bash
# active / inactive / failed
sudo systemctl status vseries-watermark

# is-active เฉพาะตอบ active/inactive
systemctl is-active vseries-watermark

# is-enabled เฉพาะตอบ enabled/disabled (boot start)
systemctl is-enabled vseries-watermark
```

### 4.2 Log

```bash
# real-time (Ctrl+C เพื่อหยุด)
sudo journalctl -u vseries-watermark -f

# 100 บรรทัดล่าสุด
sudo journalctl -u vseries-watermark -n 100

# 1 ชม. ที่ผ่านมา
sudo journalctl -u vseries-watermark --since "1 hour ago"

# วันนี้
sudo journalctl -u vseries-watermark --since today

# เฉพาะ error / warning
sudo journalctl -u vseries-watermark -p warning

# กรองเฉพาะที่มี keyword
sudo journalctl -u vseries-watermark | grep "done\|failed"
```

### 4.3 สรุปสถานะจาก state.db

```bash
# สรุปจำนวนไฟล์แต่ละ status
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT status, COUNT(*) FROM files GROUP BY status"
```

ผลตัวอย่าง:
```
done|98
no_logo|24
failed|2
```

```bash
# ดูไฟล์ที่ score ใกล้ threshold (ควรเช็คด้วยตา)
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT path, score FROM files
     WHERE score BETWEEN 0.50 AND 0.65 ORDER BY score"

# 10 ไฟล์ล่าสุดที่ process
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT processed_at, status, path FROM files
     ORDER BY processed_at DESC LIMIT 10"

# resolution distribution
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT logo_w || 'x' || logo_h, COUNT(*) FROM files
     WHERE status='done' GROUP BY logo_w, logo_h"
```

---

## 5. การจัดการไฟล์ที่ failed / no_logo

### Status meanings

| status | หมายความว่า | ต้องทำอะไร |
|---|---|---|
| `processing` | กำลังประมวลผล (หรือ crash กลางทาง) | ปกติจะ retry รอบถัดไปอัตโนมัติ |
| `done` | สำเร็จ — ทั้ง logo + text ถูกลบ | ไม่ต้องทำอะไร |
| `no_logo` | ไม่พบ logo (score < 0.55) — ถือว่าคลิปไม่มี watermark | ตรวจด้วยตา — ถ้าจริงไม่มี ก็ไม่ต้องทำอะไร |
| `failed` | ล้มเหลวหลัง retry — ดู error column | ดู section ถัดไป |

### 5.1 ดูไฟล์ที่ failed

```bash
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT path, error, attempts FROM files WHERE status='failed'"
```

Error ที่พบบ่อย:

| error | สาเหตุ | แก้ |
|---|---|---|
| `ffmpeg timeout` | ไฟล์ใหญ่ใช้เวลาเกิน 30 นาที | เพิ่ม `ffmpeg_timeout` ใน config |
| `ffmpeg exit 1` | ไฟล์ corrupt หรือ codec แปลก | ตรวจไฟล์ต้นฉบับ |
| `disk เต็ม` | พื้นที่ว่างไม่พอ | ลบ backup เก่า / เพิ่ม disk |
| `backup: ...` | เขียน backup ไม่ได้ | ตรวจ permission ของ `/storage/_vseries_backup/` |

### 5.2 ลอง process ไฟล์ failed อีกครั้ง

```bash
# ลบ row ออก → รอบถัดไป daemon จะ process ใหม่
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "DELETE FROM files WHERE path='/storage/vseries/ทายาทลับ/EP25.mp4'"

# หรือ trigger scan ทันที
sudo systemctl restart vseries-watermark
```

### 5.3 ตรวจสอบไฟล์ no_logo ด้วยตา

```bash
# list ไฟล์ที่ระบบบอกว่าไม่มี logo
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "SELECT path, score FROM files WHERE status='no_logo' ORDER BY score DESC"
```

เปิดไฟล์เหล่านี้ดูใน video player:
- **ไม่มี logo จริง** → ปล่อยไว้ (ระบบทำถูกแล้ว)
- **มี logo แต่ระบบจับไม่ได้** → ลด threshold ใน config (เช่น 0.50) แล้วลบ row ออกจาก state เพื่อให้ลอง process ใหม่

---

## 6. การปรับ config

```bash
sudo nano /etc/vseries-watermark/config.yml
sudo systemctl restart vseries-watermark   # ให้ config ใหม่มีผล
```

ค่าที่ปรับบ่อย:

```yaml
poll_interval: 3600       # ลองเปลี่ยนเป็น 600 (10 นาที) ถ้าอยากให้ไวขึ้น

threshold: 0.55           # ลด = จับ logo ได้ง่ายขึ้น แต่ false positive เพิ่ม
                          # เพิ่ม = แม่นยำขึ้น แต่บางไฟล์อาจถูก skip

ref_height: 1280          # height ของวิดีโอที่ใช้สร้าง logo.png + วัด fixed_text_boxes
                          # ถ้าเปลี่ยน logo.png ต้องคำนึงด้วย

fixed_text_boxes:         # ตำแหน่ง text watermark (สัดส่วนเทียบ ref_height)
  - [250, 1100, 230, 120] # x, y, w, h ของ "โรงหยก/rongyok.com"
  # เพิ่ม watermark อื่นได้:
  # - [100, 50, 200, 80]

pad: 12                   # ขยายขอบ box delogo — เพิ่มถ้ายังเห็นขอบ watermark
                          # ลดถ้า artifact streak มากเกิน

ffmpeg_timeout: 1800      # 30 นาที — ถ้าไฟล์ใหญ่/CPU ช้าให้เพิ่ม

max_retries: 1            # retry กี่ครั้งหลัง fail (รวมครั้งแรกแล้วเป็น 2 ครั้งสูงสุด)
```

> ⚠️ ถ้าเปลี่ยน `threshold` หรือ `logo.png` → ไฟล์ที่ process ไปแล้วจะไม่ทำใหม่ (ดู state.db ว่า done แล้ว) ถ้าอยาก redo ต้องลบ row ออกจาก state.db เอง (ดู section ถัดไป)

---

## 7. การ re-process / reset

### 7.1 Re-process ไฟล์เดียว

```bash
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "DELETE FROM files WHERE path='/storage/vseries/ทายาทลับ/EP25.mp4'"
```

> ⚠️ ไฟล์ใน `/storage/vseries/` ตอนนี้คือเวอร์ชันที่ลบ watermark ไปแล้ว ถ้าอยาก process ใหม่จาก "ต้นฉบับ" ต้อง restore จาก backup ก่อน:
> ```bash
> sudo cp /storage/_vseries_backup/ทายาทลับ/EP25.mp4 \
>         /storage/vseries/ทายาทลับ/EP25.mp4
> sudo sqlite3 /var/lib/vseries-watermark/state.db \
>     "DELETE FROM files WHERE path='/storage/vseries/ทายาทลับ/EP25.mp4'"
> ```

### 7.2 Re-process ทั้งหมด (รีเซ็ต)

```bash
sudo systemctl stop vseries-watermark

# restore ทุกไฟล์จาก backup
sudo rsync -av /storage/_vseries_backup/ /storage/vseries/

# clear state
sudo rm /var/lib/vseries-watermark/state.db

# start ใหม่
sudo systemctl start vseries-watermark
```

### 7.3 Re-process เฉพาะที่ failed

```bash
sudo sqlite3 /var/lib/vseries-watermark/state.db \
    "DELETE FROM files WHERE status='failed'"
sudo systemctl restart vseries-watermark
```

---

## 8. การแก้ปัญหา

### 8.1 Service ไม่ start

```bash
sudo systemctl status vseries-watermark
sudo journalctl -u vseries-watermark -n 50
```

ดู error → แก้ตาม:

| Error | สาเหตุ | แก้ |
|---|---|---|
| `No such file or directory: '/etc/vseries-watermark/config.yml'` | ยังไม่ได้รัน install.sh หรือถูกลบ | `sudo ./install.sh` |
| `ModuleNotFoundError: No module named 'cv2'` | venv ไม่ครบ | `cd /opt/vseries-watermark && sudo venv/bin/pip install opencv-python-headless` |
| `Permission denied: '/storage/...'` | service ไม่มี permission | ตรวจ owner ของ /storage หรือเปลี่ยน User ใน systemd unit |

### 8.2 มี watcher ตัวอื่นถือ lock อยู่

```
RuntimeError: มี watcher ตัวอื่นถือ lock อยู่: /run/vseries-watermark.lock
```

```bash
# เช็คว่ามี process จริง ๆ ไหม
ps aux | grep watcher.py

# ถ้าไม่มี (อาจตายแล้วลืมปลด lock) — ลบ lock manual
sudo rm /run/vseries-watermark.lock
sudo systemctl restart vseries-watermark
```

### 8.3 ffmpeg timeout บ่อย

ไฟล์ใหญ่/CPU ช้า — แก้:

```yaml
ffmpeg_timeout: 3600   # เพิ่มเป็น 1 ชม.
```

### 8.4 Disk เต็ม

```bash
# ดูพื้นที่
df -h /storage

# ขนาด backup
sudo du -sh /storage/_vseries_backup/

# ถ้าต้องการลบ backup ของซีรีส์ที่จบแล้ว
sudo rm -rf /storage/_vseries_backup/ซีรีส์ที่เลิกตามแล้ว/
```

### 8.5 Telegram ไม่ส่ง

```bash
# 1. ตรวจ config
sudo cat /etc/vseries-watermark/config.yml | grep -A 10 telegram

# 2. ดู log ของ telegram
sudo journalctl -u vseries-watermark | grep -i telegram

# 3. ทดสอบ token + chat_id ตรง ๆ
curl -X POST "https://api.telegram.org/bot<TOKEN>/sendMessage" \
     -d "chat_id=<CHAT_ID>" \
     -d "text=test"
```

### 8.6 ลบ logo ผิดที่

ดูคะแนนจาก journal:

```bash
sudo journalctl -u vseries-watermark | grep "score=" | tail -20
```

ถ้าไฟล์ที่ผิด score < 0.65 — false positive:
```yaml
threshold: 0.65   # เพิ่ม
```
แล้ว re-process ไฟล์เดียวนั้น (section 7.1)

ถ้าไฟล์ที่ผิด score > 0.7 — ตรวจ logo.png ว่าใช่ template ของซีรีส์นี้จริงไหม

### 8.7 Process ช้ามาก

```bash
# CPU ใช้กี่ %
top -p $(pgrep -d, -f watcher.py)

# ถ้า ffmpeg ใช้ CPU 100% เพียง 1 core — preset ของ x264 อาจไม่เหมาะ
# แก้ที่ remove_watermark.py บรรทัด:
#   "-c:v", "libx264", "-crf", "18", "-preset", "medium"
# เปลี่ยน "medium" → "fast" หรือ "veryfast" (เร็วขึ้น คุณภาพลดเล็กน้อย)
```

---

## 9. การถอนการติดตั้ง

```bash
# stop + disable
sudo systemctl stop vseries-watermark
sudo systemctl disable vseries-watermark

# ลบไฟล์
sudo rm /etc/systemd/system/vseries-watermark.service
sudo rm -rf /opt/vseries-watermark
sudo rm -rf /etc/vseries-watermark
sudo rm -rf /var/lib/vseries-watermark
sudo rm -f /run/vseries-watermark.lock
sudo systemctl daemon-reload

# (เลือก) ลบ backup
sudo rm -rf /storage/_vseries_backup
```

---

## 10. Security & ข้อควรระวัง

### 10.1 Telegram token

- **อย่า commit `config.yml` ขึ้น git** — `.gitignore` ใน source กำหนดไว้แล้ว
- File permission: `chmod 600 /etc/vseries-watermark/config.yml` (install.sh ทำให้แล้ว) — เฉพาะ root อ่านได้
- ถ้า token หลุดออกไป (เคยอยู่ใน screenshot / chat / log สาธารณะ) → revoke ทันที:
  Telegram คุย [@BotFather](https://t.me/BotFather) → `/mybots` → เลือก bot → `Bot Settings` → `Revoke current access token`

### 10.2 Service permission

Service รันเป็น `root` (กำหนดใน [systemd/vseries-watermark.service](systemd/vseries-watermark.service)) เพราะต้องเข้าถึง `/storage/`

ถ้าอยากจำกัด permission ให้สร้าง user แยก:

```bash
sudo useradd -r -s /bin/false vseries
sudo chown -R vseries:vseries /storage/vseries /storage/_vseries_backup \
    /var/lib/vseries-watermark
# แก้ User= ใน /etc/systemd/system/vseries-watermark.service
sudo nano /etc/systemd/system/vseries-watermark.service
# เปลี่ยน "User=root" → "User=vseries"
sudo systemctl daemon-reload
sudo systemctl restart vseries-watermark
```

### 10.3 Atomic file safety

ระบบใช้ `os.replace()` (atomic rename) ทุกครั้งที่เขียนไฟล์ใหม่ทับ — แต่ **ต้องอยู่ filesystem เดียวกัน** เท่านั้น โดยปกติ `/tmp_xxx.mp4` ที่ระบบสร้างจะอยู่ในโฟลเดอร์เดียวกับ output (ไม่ใช่ `/tmp/`) → atomic เสมอ

ถ้าระบบ crash ระหว่าง:
- **ก่อน** backup → ไม่มีอะไรเสียหาย
- **ระหว่าง** backup → backup ไฟล์ครึ่ง ๆ ถูกลบ (เพราะใช้ `.tmp_` ก่อน rename) ต้นฉบับยังอยู่
- **ระหว่าง** ffmpeg → tmp file ค้าง รันรอบใหม่จะ overwrite ใหม่ ต้นฉบับ + backup ยังอยู่
- **ระหว่าง** atomic rename → atomic ไม่มีสถานะ "ครึ่ง ๆ"

### 10.4 Backup retention

ตามที่ตั้ง — `/storage/_vseries_backup/` เก็บถาวร ไม่มี auto-cleanup ตรวจ disk เป็นระยะและลบเองตามต้องการ

---

## ภาคผนวก: โครงสร้าง state.db

```sql
CREATE TABLE files (
    path TEXT PRIMARY KEY,        -- absolute path ของไฟล์
    mtime REAL,                   -- mtime ตอน process (ถ้าไฟล์ถูกแทนที่ mtime จะเปลี่ยน → process ใหม่)
    size INTEGER,                 -- ขนาดไฟล์ตอน process
    status TEXT,                  -- pending | processing | done | no_logo | failed
    score REAL,                   -- คะแนน match logo (0-1)
    logo_x, logo_y, logo_w, logo_h INTEGER,  -- ตำแหน่ง logo ที่เจอ
    attempts INTEGER,             -- จำนวนครั้งที่พยายาม process
    error TEXT,                   -- error message ถ้า failed
    processed_at TEXT             -- ISO timestamp UTC
);
CREATE INDEX idx_status ON files(status);
```
