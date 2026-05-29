#!/usr/bin/env python3
"""
Daemon ที่สแกน /storage/vseries/*/*.mp4 ทุก N วินาที (default 3600 = 1 ชม.)
- ข้ามไฟล์ที่ process แล้วใน state.db (ดูจาก path+mtime)
- backup ต้นฉบับไป /storage/_vseries_backup/{folder}/{file} ก่อนแตะ
- แตะไฟล์ output ทับที่ path เดิม (atomic rename)
- ส่ง Telegram แจ้งเตือนเมื่อ success/failed
- รัน graceful ต่อ SIGTERM/SIGINT
"""

from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shutil
import signal
import sqlite3
import sys
import tempfile
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

import requests
import yaml

from remove_watermark import process_video, extract_screenshot, ProcessResult


# ---------- logging ----------
log = logging.getLogger("vseries")


def setup_logging(level=logging.INFO):
    log.setLevel(level)
    if log.handlers:
        return
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    ))
    log.addHandler(h)


# ---------- shutdown ----------
SHUTDOWN = False


def _on_signal(signum, _frame):
    global SHUTDOWN
    log.info("ได้รับสัญญาณ %s — รอ process ปัจจุบันเสร็จก่อน shutdown", signum)
    SHUTDOWN = True


signal.signal(signal.SIGTERM, _on_signal)
signal.signal(signal.SIGINT, _on_signal)


# ---------- lockfile ----------
class FileLock:
    def __init__(self, path):
        self.path = Path(path)
        self.fd = None

    def __enter__(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fd = open(self.path, "w")
        try:
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError(f"มี watcher ตัวอื่นถือ lock อยู่: {self.path}")
        self.fd.write(str(os.getpid()))
        self.fd.flush()
        return self

    def __exit__(self, *exc):
        try:
            fcntl.flock(self.fd, fcntl.LOCK_UN)
            self.fd.close()
            self.path.unlink(missing_ok=True)
        except Exception:
            pass


# ---------- state DB ----------
SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    path TEXT PRIMARY KEY,
    mtime REAL,
    size INTEGER,
    status TEXT,
    score REAL,
    logo_x INTEGER, logo_y INTEGER, logo_w INTEGER, logo_h INTEGER,
    attempts INTEGER DEFAULT 0,
    error TEXT,
    processed_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_status ON files(status);
"""


# ใช้ร่วมกันได้หลาย thread — serialize ทุก write/read ผ่าน lock เดียว
DB_LOCK = threading.Lock()


def open_state(path):
    # check_same_thread=False เพราะ worker หลาย thread แชร์ connection เดียว
    # (การเข้าถึงทุกครั้งถูกครอบด้วย DB_LOCK แล้ว)
    db = sqlite3.connect(path, timeout=30, check_same_thread=False)
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("PRAGMA busy_timeout=30000")
    db.executescript(SCHEMA)
    db.row_factory = sqlite3.Row
    return db


def state_get(db, path):
    with DB_LOCK:
        row = db.execute("SELECT * FROM files WHERE path=?", (path,)).fetchone()
        return dict(row) if row else None


def state_upsert(db, **kv):
    cols = ",".join(kv.keys())
    placeholders = ",".join("?" * len(kv))
    updates = ",".join(f"{k}=excluded.{k}" for k in kv.keys() if k != "path")
    with DB_LOCK:
        db.execute(
            f"INSERT INTO files({cols}) VALUES({placeholders}) "
            f"ON CONFLICT(path) DO UPDATE SET {updates}",
            tuple(kv.values()),
        )
        db.commit()


# ---------- Telegram ----------
class Telegram:
    def __init__(self, cfg):
        self.enabled = bool(cfg.get("enabled"))
        self.token = cfg.get("token", "")
        self.chat_id = str(cfg.get("chat_id", ""))
        self.notify_on = cfg.get("notify_on", {})
        self.base = f"https://api.telegram.org/bot{self.token}" if self.token else ""

    def _should(self, kind):
        return self.enabled and self.notify_on.get(kind, False)

    def send_text(self, kind, text):
        if not self._should(kind):
            return
        try:
            r = requests.post(f"{self.base}/sendMessage",
                              data={"chat_id": self.chat_id, "text": text,
                                    "parse_mode": "HTML"},
                              timeout=30)
            if not r.ok:
                log.warning("telegram sendMessage failed: %s", r.text[:200])
        except Exception as e:
            log.warning("telegram error: %s", e)

    def send_media_group(self, kind, caption, photo_paths):
        if not self._should(kind):
            return
        try:
            media = []
            files = {}
            for i, p in enumerate(photo_paths):
                name = f"photo{i}"
                media.append({
                    "type": "photo",
                    "media": f"attach://{name}",
                    **({"caption": caption, "parse_mode": "HTML"} if i == 0 else {}),
                })
                files[name] = (Path(p).name, open(p, "rb"), "image/jpeg")
            r = requests.post(f"{self.base}/sendMediaGroup",
                              data={"chat_id": self.chat_id,
                                    "media": json.dumps(media)},
                              files=files, timeout=60)
            for _, (_, fh, _) in files.items():
                fh.close()
            if not r.ok:
                log.warning("telegram sendMediaGroup failed: %s", r.text[:200])
        except Exception as e:
            log.warning("telegram media error: %s", e)


# ---------- file helpers ----------
def disk_free_bytes(path):
    p = str(path)
    while not os.path.exists(p):
        p = os.path.dirname(p) or "/"
    s = os.statvfs(p)
    return s.f_bavail * s.f_frsize


class DiskGuard:
    """จองพื้นที่ดิสก์แบบ thread-safe เมื่อรันหลายงานพร้อมกัน
    กันกรณีหลาย ffmpeg เขียน temp/backup รวมกันจนดิสก์เต็ม"""

    def __init__(self, watch_path: Path, backup_path: Path):
        self.watch_path = watch_path
        self.backup_path = backup_path
        self._lock = threading.Lock()
        self._reserved_work = 0    # temp + output ใน watch_path
        self._reserved_backup = 0  # สำเนาใน backup_path

    def try_reserve(self, size: int) -> bool:
        """พยายามจอง work=size*2.5, backup=size*1.2 — คืน True ถ้าจองได้"""
        need_work = int(size * 2.5)
        need_backup = int(size * 1.2)
        with self._lock:
            free = disk_free_bytes(self.watch_path)
            free_backup = disk_free_bytes(self.backup_path)
            if (free - self._reserved_work) < need_work:
                return False
            if (free_backup - self._reserved_backup) < need_backup:
                return False
            self._reserved_work += need_work
            self._reserved_backup += need_backup
            return True

    def release(self, size: int):
        need_work = int(size * 2.5)
        need_backup = int(size * 1.2)
        with self._lock:
            self._reserved_work = max(0, self._reserved_work - need_work)
            self._reserved_backup = max(0, self._reserved_backup - need_backup)


def atomic_move(src: Path, dst: Path):
    """rename src → dst โดยให้อยู่ filesystem เดียวกัน (atomic)"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    os.replace(src, dst)


def safe_copy(src: Path, dst: Path):
    """copy src → dst โดยเขียนเป็น .tmp ก่อน rename"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".tmp_{uuid.uuid4().hex}_{dst.name}")
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dst)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise


# ---------- main processing ----------
def process_one(path: Path, cfg: dict, db, telegram: Telegram,
                disk_guard: "DiskGuard | None" = None) -> str:
    """รับ path ของไฟล์ที่ต้อง process — คืน status: done|no_logo|failed|skipped"""
    logo_path = Path(cfg["logo_path"])
    watch_path = Path(cfg["watch_path"])
    backup_path = Path(cfg["backup_path"])
    threshold = float(cfg.get("threshold", 0.55))
    ref_height = int(cfg.get("ref_height", 1280))
    text_boxes_ref = [tuple(b) for b in cfg.get("fixed_text_boxes", [])]
    pad = int(cfg.get("pad", 12))
    ffmpeg_timeout = int(cfg.get("ffmpeg_timeout", 1800))
    max_retries = int(cfg.get("max_retries", 1))
    preset = str(cfg.get("ffmpeg_preset", "faster"))
    crf = int(cfg.get("crf", 18))
    ffmpeg_threads = int(cfg.get("ffmpeg_threads", 0))

    rel = path.relative_to(watch_path)
    backup_target = backup_path / rel

    # disk space check / reserve (thread-safe เมื่อรันขนาน)
    try:
        size = path.stat().st_size
    except OSError as e:
        log.warning("stat ไม่ได้ ข้าม %s: %s", rel, e)
        return "skipped"
    reserved = False
    if disk_guard is not None:
        if not disk_guard.try_reserve(size):
            log.warning("disk ไม่พอ (รวมงานที่รันพร้อมกัน) — skip %s", rel)
            return "skipped"
        reserved = True
    else:
        free = disk_free_bytes(watch_path)
        free_backup = disk_free_bytes(backup_path)
        needed = size * 2.5  # working temp + new output
        if free < needed or free_backup < size * 1.2:
            log.warning("disk เต็ม (free=%.1fGB needed=%.1fGB) — skip %s",
                        free/1e9, needed/1e9, rel)
            return "skipped"

    try:
        return _process_one_locked(
            path, rel, size, cfg, db, telegram,
            logo_path, backup_target,
            threshold, ref_height, text_boxes_ref, pad,
            ffmpeg_timeout, max_retries, preset, crf, ffmpeg_threads,
        )
    finally:
        if reserved and disk_guard is not None:
            disk_guard.release(size)


def _process_one_locked(path, rel, size, cfg, db, telegram,
                        logo_path, backup_target,
                        threshold, ref_height, text_boxes_ref, pad,
                        ffmpeg_timeout, max_retries, preset, crf, ffmpeg_threads):
    state_upsert(db, path=str(path),
                 mtime=path.stat().st_mtime, size=size,
                 status="processing",
                 processed_at=datetime.now(timezone.utc).isoformat())

    # backup
    try:
        if not backup_target.exists():
            safe_copy(path, backup_target)
            log.info("backup → %s", backup_target)
        else:
            log.info("backup มีอยู่แล้ว ข้าม: %s", backup_target)
    except Exception as e:
        log.error("backup ล้มเหลว %s: %s", rel, e)
        state_upsert(db, path=str(path), status="failed",
                     error=f"backup: {e}",
                     processed_at=datetime.now(timezone.utc).isoformat())
        telegram.send_text("failed",
            f"❌ <b>Backup ล้มเหลว</b>\n<code>{rel}</code>\n{e}")
        return "failed"

    # process with retry
    attempts = 0
    last_err = None
    result: ProcessResult | None = None
    while attempts <= max_retries:
        attempts += 1
        tmp_out = path.parent / f".tmp_{uuid.uuid4().hex}_{path.name}"
        try:
            result = process_video(
                path, logo_path, tmp_out,
                ref_height=ref_height,
                text_boxes_ref=text_boxes_ref,
                threshold=threshold,
                pad=pad,
                ffmpeg_timeout=ffmpeg_timeout,
                preset=preset,
                crf=crf,
                ffmpeg_threads=ffmpeg_threads,
            )
            if result.status == "no_logo":
                tmp_out.unlink(missing_ok=True)
                log.info("⏭️  no_logo: %s (score=%.3f)", rel, result.score)
                state_upsert(db, path=str(path),
                             status="no_logo", score=result.score,
                             attempts=attempts, error=None,
                             processed_at=datetime.now(timezone.utc).isoformat())
                return "no_logo"
            if result.status == "done":
                # atomic replace
                atomic_move(tmp_out, path)
                break
            # failed
            tmp_out.unlink(missing_ok=True)
            last_err = result.error
            log.warning("attempt %d/%d ล้มเหลว: %s — %s",
                        attempts, max_retries+1, rel, last_err)
        except Exception as e:
            tmp_out.unlink(missing_ok=True)
            last_err = str(e)
            log.warning("attempt %d/%d exception: %s — %s",
                        attempts, max_retries+1, rel, last_err)
        if attempts <= max_retries:
            time.sleep(2)

    if result is None or result.status != "done":
        state_upsert(db, path=str(path), status="failed",
                     error=last_err, attempts=attempts,
                     processed_at=datetime.now(timezone.utc).isoformat())
        telegram.send_text("failed",
            f"❌ <b>แปลงล้มเหลว</b>\n<code>{rel}</code>\nattempt={attempts}\n{last_err}")
        return "failed"

    # done — บันทึก state + Telegram (with screenshots)
    bx, by, bw, bh = result.box
    state_upsert(db, path=str(path),
                 mtime=path.stat().st_mtime, size=path.stat().st_size,
                 status="done", score=result.score,
                 logo_x=bx, logo_y=by, logo_w=bw, logo_h=bh,
                 attempts=attempts, error=None,
                 processed_at=datetime.now(timezone.utc).isoformat())
    log.info("✅ done: %s (score=%.3f logo=(%d,%d,%d,%d) %s scale=%.2f)",
             rel, result.score, bx, by, bw, bh,
             result.resolution, result.auto_scale)

    # ส่ง Telegram + screenshots
    if telegram._should("success"):
        try:
            with tempfile.TemporaryDirectory(prefix="vw_shot_") as td:
                before = Path(td) / "before.jpg"
                after = Path(td) / "after.jpg"
                extract_screenshot(backup_target, before)  # ต้นฉบับ
                extract_screenshot(path, after)            # ผลลัพธ์
                caption = (
                    f"✅ <b>แปลงเสร็จ</b>\n"
                    f"<code>{rel}</code>\n"
                    f"resolution: {result.resolution}\n"
                    f"score: {result.score:.3f}\n"
                    f"logo: ({bx},{by},{bw},{bh})"
                )
                telegram.send_media_group("success", caption, [before, after])
        except Exception as e:
            log.warning("ส่ง telegram success ไม่สำเร็จ: %s", e)

    return "done"


def scan_and_process(cfg, db, telegram):
    watch_path = Path(cfg["watch_path"])
    skip_prefix = cfg.get("skip_folder_prefix", "_")
    counts = {"done": 0, "no_logo": 0, "failed": 0, "skipped": 0, "already": 0}

    if not watch_path.exists():
        log.warning("ไม่พบ watch_path: %s", watch_path)
        return counts

    # สแกนทุกไฟล์ .mp4 ในทุก subfolder (1 ชั้น)
    targets = []
    for folder in sorted(watch_path.iterdir()):
        if not folder.is_dir():
            continue
        if folder.name.startswith(skip_prefix):
            continue
        for mp4 in sorted(folder.glob("*.mp4")):
            targets.append(mp4)

    log.info("สแกนพบ .mp4 ทั้งหมด %d ไฟล์", len(targets))

    # คัดเฉพาะไฟล์ที่ต้อง process จริง (ขั้นนี้เบา ทำ sequential ได้)
    todo = []
    for path in targets:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        row = state_get(db, str(path))
        if row and row["mtime"] == mtime and row["status"] in ("done", "no_logo"):
            counts["already"] += 1
            continue
        if row and row["status"] == "failed" and row["attempts"] >= 5:
            log.info("ข้าม (failed เกิน %d ครั้ง): %s",
                     row["attempts"], path.relative_to(watch_path))
            counts["skipped"] += 1
            continue
        todo.append(path)

    if not todo:
        return counts

    max_workers = max(1, int(cfg.get("max_workers", 1)))
    disk_guard = DiskGuard(watch_path, Path(cfg["backup_path"]))
    log.info("เริ่มแปลง %d ไฟล์ พร้อมกัน %d งาน (ffmpeg_threads=%s preset=%s)",
             len(todo), max_workers,
             cfg.get("ffmpeg_threads", 0), cfg.get("ffmpeg_preset", "faster"))

    counts_lock = threading.Lock()

    def _work(path):
        if SHUTDOWN:
            return "skipped"
        try:
            return process_one(path, cfg, db, telegram, disk_guard)
        except Exception as e:
            log.exception("process_one error %s: %s", path, e)
            return "failed"

    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_work, p): p for p in todo}
        for fut in as_completed(futures):
            status = fut.result()
            with counts_lock:
                counts[status] = counts.get(status, 0) + 1

    return counts


def load_config(path):
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="/etc/vseries-watermark/config.yml")
    ap.add_argument("--once", action="store_true",
                    help="รันรอบเดียวแล้วจบ (ทดสอบ/manual)")
    ap.add_argument("--dry-run", action="store_true",
                    help="แค่สแกนรายงาน ไม่ process จริง (TODO)")
    args = ap.parse_args()

    setup_logging()
    cfg = load_config(args.config)
    log.info("vseries-watermark started config=%s", args.config)
    log.info("  watch_path  = %s", cfg["watch_path"])
    log.info("  backup_path = %s", cfg["backup_path"])
    log.info("  threshold   = %s", cfg.get("threshold", 0.55))
    log.info("  poll        = %ss", cfg.get("poll_interval", 3600))
    log.info("  max_workers = %s (ffmpeg_threads=%s, preset=%s, crf=%s)",
             cfg.get("max_workers", 1), cfg.get("ffmpeg_threads", 0),
             cfg.get("ffmpeg_preset", "faster"), cfg.get("crf", 18))

    state_db_path = cfg.get("state_db", "/var/lib/vseries-watermark/state.db")
    Path(state_db_path).parent.mkdir(parents=True, exist_ok=True)
    db = open_state(state_db_path)
    telegram = Telegram(cfg.get("telegram", {}))
    lock_path = cfg.get("lock_path", "/run/vseries-watermark.lock")

    with FileLock(lock_path):
        while not SHUTDOWN:
            t0 = time.time()
            try:
                counts = scan_and_process(cfg, db, telegram)
                log.info("รอบนี้: %s (เวลา %.0fs)", counts, time.time()-t0)
            except Exception as e:
                log.exception("scan error: %s", e)
            if args.once:
                break
            interval = int(cfg.get("poll_interval", 3600))
            # sleep แบบ interruptable
            for _ in range(interval):
                if SHUTDOWN:
                    break
                time.sleep(1)
    log.info("vseries-watermark stopped")


if __name__ == "__main__":
    main()
