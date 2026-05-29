#!/usr/bin/env python3
"""
ลบ watermark "โรงหยก" + ลายน้ำกลม จากไฟล์ MP4 — core engine
ใช้ temporal-mean + SQDIFF ค้นตำแหน่ง logo อัตโนมัติ + auto-scale ตาม resolution

ผลลัพธ์ของ process_video() เป็น dict สำหรับ watcher.py ใช้:
    {"status": "done"|"no_logo"|"failed",
     "score": float, "box": (x,y,w,h) | None,
     "auto_scale": float, "resolution": "WxH",
     "error": str | None}
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
from dataclasses import dataclass, asdict
from pathlib import Path

import cv2
import numpy as np


@dataclass
class ProcessResult:
    status: str                      # done | no_logo | failed
    score: float = 0.0
    box: tuple[int, int, int, int] | None = None
    text_boxes: list[tuple[int, int, int, int]] | None = None
    auto_scale: float = 1.0
    resolution: str = ""
    error: str | None = None

    def to_dict(self):
        d = asdict(self)
        if self.box is not None:
            d["box"] = list(self.box)
        if self.text_boxes is not None:
            d["text_boxes"] = [list(b) for b in self.text_boxes]
        return d


def _load_template(logo_path: Path):
    logo = cv2.imread(str(logo_path), cv2.IMREAD_UNCHANGED)
    if logo is None:
        raise FileNotFoundError(f"อ่านโลโก้ไม่ได้: {logo_path}")
    if logo.ndim == 3 and logo.shape[2] == 4:
        return logo[:, :, :3], logo[:, :, 3]
    tmpl = logo if logo.ndim == 3 else cv2.cvtColor(logo, cv2.COLOR_GRAY2BGR)
    return tmpl, None


def _temporal_mean(video_path: Path, n_samples: int = 60) -> np.ndarray:
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"เปิดวิดีโอไม่ได้: {video_path}")
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT)) or n_samples
    sample_at = np.linspace(0, max(0, total - 1), min(n_samples, total)).astype(int)
    acc = None
    count = 0
    for fi in sample_at:
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(fi))
        ok, f = cap.read()
        if not ok:
            continue
        f32 = f.astype(np.float32)
        acc = f32 if acc is None else acc + f32
        count += 1
    cap.release()
    if acc is None:
        raise RuntimeError("อ่านเฟรมไม่ได้สักเฟรม")
    return (acc / count).astype(np.uint8)


def detect_logo(video_path: Path, logo_path: Path,
                sample_frames: int, threshold: float,
                scales: tuple[float, ...]):
    """คืน (box, score) — score ยิ่งสูงยิ่งดี (1 - sqdiff_normed)"""
    logo_bgr, logo_mask = _load_template(logo_path)
    mean = _temporal_mean(video_path, n_samples=sample_frames)
    best_score = -1.0
    best_box = None
    for s in scales:
        tw = int(logo_bgr.shape[1] * s)
        th = int(logo_bgr.shape[0] * s)
        if tw < 16 or th < 16 or tw > mean.shape[1] or th > mean.shape[0]:
            continue
        t = cv2.resize(logo_bgr, (tw, th), interpolation=cv2.INTER_AREA)
        m = cv2.resize(logo_mask, (tw, th), interpolation=cv2.INTER_AREA) if logo_mask is not None else None
        try:
            if m is not None:
                res = cv2.matchTemplate(mean, t, cv2.TM_SQDIFF_NORMED, mask=m)
            else:
                res = 1.0 - cv2.matchTemplate(mean, t, cv2.TM_CCOEFF_NORMED)
        except cv2.error:
            continue
        res[np.isinf(res)] = 1.0
        res[np.isnan(res)] = 1.0
        mn, _, ml, _ = cv2.minMaxLoc(res)
        score = 1.0 - float(mn)
        if score > best_score:
            best_score = score
            best_box = (ml[0], ml[1], tw, th)
    if best_box is None or best_score < threshold:
        return None, best_score
    return best_box, best_score


def _normalize_box_for_delogo(box, pad, frame_size):
    x, y, w, h = box
    fw, fh = frame_size
    x = max(0, x - pad)
    y = max(0, y - pad)
    w = min(fw - x, w + pad * 2)
    h = min(fh - y, h + pad * 2)
    x = max(1, x)
    y = max(1, y)
    if x + w >= fw:
        w = fw - x - 1
    if y + h >= fh:
        h = fh - y - 1
    return x, y, w, h


def _build_delogo_filter(boxes, pad, frame_size):
    parts = []
    for b in boxes:
        x, y, w, h = _normalize_box_for_delogo(b, pad, frame_size)
        parts.append(f"delogo=x={x}:y={y}:w={w}:h={h}")
    return f"[0:v]{','.join(parts)}[out]"


def run_ffmpeg_delogo(video_in: Path, video_out: Path,
                     boxes, frame_size, pad: int = 12,
                     timeout: int = 1800,
                     preset: str = "faster",
                     crf: int = 18,
                     threads: int = 0):
    """threads=0 = ปล่อยให้ x264 เลือกเอง (กินทั้งเครื่อง);
    เมื่อรันหลายไฟล์พร้อมกันควรจำกัด เช่น threads=8"""
    vf = _build_delogo_filter(boxes, pad, frame_size)
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "warning",
        "-i", str(video_in),
        "-filter_complex", vf,
        "-map", "[out]",
        "-map", "0:a?",
        "-c:v", "libx264", "-crf", str(crf), "-preset", preset,
        "-threads", str(threads),
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(video_out),
    ]
    subprocess.run(cmd, check=True, timeout=timeout)


def extract_screenshot(video_path: Path, out_path: Path,
                       at_seconds: float = 5.0, target_width: int = 720):
    """ดึงเฟรมตัวอย่างจากวิดีโอเป็น .jpg ขนาดเล็ก สำหรับส่ง Telegram"""
    cmd = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{at_seconds:.2f}",
        "-i", str(video_path),
        "-vframes", "1",
        "-vf", f"scale={target_width}:-2",
        "-q:v", "5",
        str(out_path),
    ]
    subprocess.run(cmd, check=True, timeout=60)


def process_video(
    video_path: Path,
    logo_path: Path,
    output_path: Path,
    *,
    ref_height: int = 1280,
    text_boxes_ref: list[tuple[int, int, int, int]] | None = None,
    threshold: float = 0.55,
    sample_frames: int = 60,
    extra_scales: tuple[float, ...] = (1.0,),
    pad: int = 12,
    ffmpeg_timeout: int = 1800,
    preset: str = "faster",
    crf: int = 18,
    ffmpeg_threads: int = 0,
) -> ProcessResult:
    """หา logo + เรนเดอร์ลบทั้ง logo และ text_boxes (ที่ scale ตาม resolution)
    ถ้าไม่พบ logo → คืน status=no_logo โดยไม่แตะไฟล์ output
    """
    if not video_path.exists():
        return ProcessResult(status="failed", error=f"ไม่พบไฟล์: {video_path}")

    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        return ProcessResult(status="failed", error="เปิดไฟล์ไม่ได้")
    fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    auto_scale = fh / ref_height
    effective_scales = tuple(s * auto_scale for s in extra_scales)
    res_str = f"{fw}x{fh}"

    try:
        box, score = detect_logo(video_path, logo_path,
                                 sample_frames=sample_frames,
                                 threshold=threshold,
                                 scales=effective_scales)
    except Exception as e:
        return ProcessResult(status="failed", error=f"detect_logo error: {e}",
                             auto_scale=auto_scale, resolution=res_str)

    if box is None:
        return ProcessResult(status="no_logo", score=score,
                             auto_scale=auto_scale, resolution=res_str)

    # scale text boxes
    scaled_text = []
    for tb in (text_boxes_ref or []):
        tx, ty, tw_, th_ = tb
        scaled_text.append((
            int(round(tx * auto_scale)),
            int(round(ty * auto_scale)),
            int(round(tw_ * auto_scale)),
            int(round(th_ * auto_scale)),
        ))

    boxes = [box] + scaled_text

    try:
        run_ffmpeg_delogo(video_path, output_path, boxes, (fw, fh),
                          pad=pad, timeout=ffmpeg_timeout,
                          preset=preset, crf=crf, threads=ffmpeg_threads)
    except subprocess.TimeoutExpired:
        return ProcessResult(status="failed", error="ffmpeg timeout",
                             score=score, box=box, text_boxes=scaled_text,
                             auto_scale=auto_scale, resolution=res_str)
    except subprocess.CalledProcessError as e:
        return ProcessResult(status="failed", error=f"ffmpeg exit {e.returncode}",
                             score=score, box=box, text_boxes=scaled_text,
                             auto_scale=auto_scale, resolution=res_str)
    except Exception as e:
        return ProcessResult(status="failed", error=str(e),
                             score=score, box=box, text_boxes=scaled_text,
                             auto_scale=auto_scale, resolution=res_str)

    return ProcessResult(status="done", score=score, box=box,
                         text_boxes=scaled_text,
                         auto_scale=auto_scale, resolution=res_str)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--video", required=True, type=Path)
    ap.add_argument("--logo", required=True, type=Path)
    ap.add_argument("--output", required=True, type=Path)
    ap.add_argument("--threshold", type=float, default=0.55)
    ap.add_argument("--ref-height", type=int, default=1280)
    ap.add_argument("--text-box", type=str, action="append", default=[],
                    help="ตำแหน่ง text watermark x,y,w,h (อ้างอิงที่ ref-height)")
    ap.add_argument("--pad", type=int, default=12)
    ap.add_argument("--frames", type=int, default=60)
    ap.add_argument("--preset", default="faster",
                    help="x264 preset (ultrafast..veryslow). faster=เร็วขึ้น ภาพเท่าเดิม ไฟล์ใหญ่ขึ้นนิด")
    ap.add_argument("--crf", type=int, default=18, help="x264 CRF (คุณภาพ — น้อย=ดี)")
    ap.add_argument("--threads", type=int, default=0,
                    help="จำนวนเธรด ffmpeg (0=ทั้งเครื่อง; จำกัดเมื่อรันหลายไฟล์พร้อมกัน)")
    args = ap.parse_args()

    text_boxes = []
    for spec in args.text_box:
        parts = [int(p.strip()) for p in spec.split(",")]
        text_boxes.append(tuple(parts))

    result = process_video(
        args.video, args.logo, args.output,
        ref_height=args.ref_height,
        text_boxes_ref=text_boxes or None,
        threshold=args.threshold,
        sample_frames=args.frames,
        pad=args.pad,
        preset=args.preset,
        crf=args.crf,
        ffmpeg_threads=args.threads,
    )
    print(result.to_dict())
    return 0 if result.status in ("done", "no_logo") else 1


if __name__ == "__main__":
    sys.exit(main())
