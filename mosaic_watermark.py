#!/usr/bin/env python3
"""
ตรวจหาโลโก้/ลายน้ำในวิดีโอด้วย Template Matching แล้วใส่โมเสส (pixelate)
ทับตำแหน่งที่เจอตลอดทั้งคลิป โดยใช้ ffmpeg ทำการเรนเดอร์

วิธีใช้:
    python mosaic_watermark.py --video input.mp4 --logo logo.png --output out.mp4
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np

# ตำแหน่งคงที่ของ text watermark "โรงหยก/rongyok.com" — อ้างอิงจากวิดีโอ 720x1280
# script จะ auto-scale ตาม height ของวิดีโอจริง (vh / REF_HEIGHT)
FIXED_TEXT_BOXES = [(250, 1100, 230, 120)]
REF_HEIGHT = 1280  # height ของวิดีโอที่ใช้สร้าง logo.png + วัด FIXED_TEXT_BOXES


def _load_template(logo_path: Path):
    logo = cv2.imread(str(logo_path), cv2.IMREAD_UNCHANGED)
    if logo is None:
        raise FileNotFoundError(f"อ่านไฟล์โลโก้ไม่ได้: {logo_path}")
    if logo.ndim == 3 and logo.shape[2] == 4:
        return logo[:, :, :3], logo[:, :, 3]
    tmpl = logo if logo.ndim == 3 else cv2.cvtColor(logo, cv2.COLOR_GRAY2BGR)
    return tmpl, None


def _match(frame, tmpl, mask):
    if mask is not None:
        res = cv2.matchTemplate(frame, tmpl, cv2.TM_CCORR_NORMED, mask=mask)
    else:
        res = cv2.matchTemplate(frame, tmpl, cv2.TM_CCOEFF_NORMED)
    res[np.isinf(res)] = 0
    res[np.isnan(res)] = 0
    _, v, _, l = cv2.minMaxLoc(res)
    return float(v), l


def _lock_scale(frame, logo_bgr, logo_mask,
                scales=(0.5, 0.75, 1.0, 1.25, 1.5)):
    """หา scale ที่ match โลโก้ดีที่สุดจากเฟรมเดียว — คืน (scale, score, loc)"""
    best = (-1.0, 1.0, (0, 0))
    for s in scales:
        tw = int(logo_bgr.shape[1] * s)
        th = int(logo_bgr.shape[0] * s)
        if tw < 16 or th < 16 or tw > frame.shape[1] or th > frame.shape[0]:
            continue
        t = cv2.resize(logo_bgr, (tw, th), interpolation=cv2.INTER_AREA)
        m = cv2.resize(logo_mask, (tw, th), interpolation=cv2.INTER_AREA) if logo_mask is not None else None
        try:
            v, l = _match(frame, t, m)
        except cv2.error:
            continue
        if v > best[0]:
            best = (v, s, l)
    return best


def _temporal_mean_frame(video_path: Path, n_samples: int = 60) -> np.ndarray:
    """เฉลี่ยภาพข้ามเวลา — background เบลอ ลายน้ำที่อยู่นิ่งจะ "ฝัง" ในผลรวม"""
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
                sample_frames: int = 60, threshold: float = 0.5,
                scales: tuple[float, ...] = (1.0,)):
    """หา watermark ที่อยู่นิ่ง (ตำแหน่งใดก็ได้) ด้วย temporal mean + SQDIFF
    คืน (box, score_inverse) — score ยิ่งสูงยิ่งดี (1 - sqdiff_normed)"""
    logo_bgr, logo_mask = _load_template(logo_path)
    mean_frame = _temporal_mean_frame(video_path, n_samples=sample_frames)

    best_score = -1.0
    best_box = None
    for s in scales:
        tw = int(logo_bgr.shape[1] * s)
        th = int(logo_bgr.shape[0] * s)
        if tw < 16 or th < 16 or tw > mean_frame.shape[1] or th > mean_frame.shape[0]:
            continue
        t = cv2.resize(logo_bgr, (tw, th), interpolation=cv2.INTER_AREA)
        m = cv2.resize(logo_mask, (tw, th), interpolation=cv2.INTER_AREA) if logo_mask is not None else None
        try:
            if m is not None:
                res = cv2.matchTemplate(mean_frame, t, cv2.TM_SQDIFF_NORMED, mask=m)
            else:
                # ไม่มี mask: ใช้ CCOEFF_NORMED ที่ zero-mean → robust ต่อ brightness
                res = cv2.matchTemplate(mean_frame, t, cv2.TM_CCOEFF_NORMED)
                # แปลงเป็น "loss" รูปแบบเดียวกับ SQDIFF (น้อย=ดี)
                res = 1.0 - res
        except cv2.error:
            continue
        res[np.isinf(res)] = 1.0
        res[np.isnan(res)] = 1.0
        mn, _, ml, _ = cv2.minMaxLoc(res)
        score = 1.0 - float(mn)  # convert: 1=ตรง, 0=แย่
        if score > best_score:
            best_score = score
            best_box = (ml[0], ml[1], tw, th)

    if best_box is None or best_score < threshold:
        return None, best_score
    return best_box, best_score


def detect_logo_track(video_path: Path, logo_path: Path,
                      sample_step_sec: float = 0.5,
                      threshold: float = 0.6,
                      lock_scale_threshold: float = 0.7):
    """ตามรอยโลโก้เลื่อน — sample ทุก sample_step_sec วินาที
    คืน list[(time_sec, x, y, w, h, score)] (เรียงตามเวลา)"""
    logo_bgr, logo_mask = _load_template(logo_path)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"เปิดวิดีโอไม่ได้: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 25.0
    total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    step = max(1, int(round(fps * sample_step_sec)))

    # หา scale ที่ดีที่สุดจาก 5 จุดต่างเวลา
    locked_scale = None
    best_v = -1.0
    for fi in np.linspace(0, max(0, total - 1), 5).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(fi))
        ok, frame = cap.read()
        if not ok:
            continue
        v, s, _ = _lock_scale(frame, logo_bgr, logo_mask)
        if v > best_v:
            best_v = v
            locked_scale = s

    if locked_scale is None or best_v < lock_scale_threshold:
        cap.release()
        return [], best_v

    tw = int(logo_bgr.shape[1] * locked_scale)
    th = int(logo_bgr.shape[0] * locked_scale)
    tmpl_s = cv2.resize(logo_bgr, (tw, th), interpolation=cv2.INTER_AREA)
    mask_s = cv2.resize(logo_mask, (tw, th), interpolation=cv2.INTER_AREA) if logo_mask is not None else None

    track = []
    n_samples = total // step + 1
    t_start = time.time()
    for i, fi in enumerate(range(0, total, step)):
        cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
        ok, frame = cap.read()
        if not ok:
            break
        try:
            v, loc = _match(frame, tmpl_s, mask_s)
        except cv2.error:
            continue
        if v >= threshold:
            track.append((fi / fps, loc[0], loc[1], tw, th, v))
        if i % 50 == 0 and i > 0:
            elapsed = time.time() - t_start
            eta = elapsed / i * (n_samples - i)
            print(f"    track {i}/{n_samples} ({100*i/n_samples:.0f}%) ETA {eta:.0f}s", flush=True)

    cap.release()
    return track, best_v


def _normalize_box(box: tuple[int, int, int, int], pad: int,
                   frame_size: tuple[int, int], for_delogo: bool = False):
    x, y, w, h = box
    fw, fh = frame_size
    x = max(0, x - pad)
    y = max(0, y - pad)
    w = min(fw - x, w + pad * 2)
    h = min(fh - y, h + pad * 2)
    if for_delogo:
        x = max(1, x)
        y = max(1, y)
        if x + w >= fw:
            w = fw - x - 1
        if y + h >= fh:
            h = fh - y - 1
    return x, y, w, h


def _write_sendcmd_file(track, label: str, pad: int,
                        frame_size: tuple[int, int], path: Path) -> int:
    """เขียนไฟล์ sendcmd สำหรับ delogo@label ตาม track — คืนจำนวน key-frames"""
    lines = []
    prev = None
    for entry in track:
        t = entry[0]
        x, y, w, h = entry[1], entry[2], entry[3], entry[4]
        x, y, w, h = _normalize_box((x, y, w, h), pad, frame_size, for_delogo=True)
        key = (x, y, w, h)
        if key == prev:
            continue
        lines.append(
            f"{t:.3f} delogo@{label} x {x}, "
            f"delogo@{label} y {y}, "
            f"delogo@{label} w {w}, "
            f"delogo@{label} h {h};"
        )
        prev = key
    path.write_text("\n".join(lines), encoding="utf-8")
    return len(lines)


def _build_filter(mode: str, boxes: list[tuple[int, int, int, int]],
                  pixel_size: int, pad: int, frame_size: tuple[int, int],
                  dynamic_specs: list[tuple[Path, tuple[int, int, int, int]]] | None = None) -> str:
    """dynamic_specs: list ของ (sendcmd_file, initial_box) ต่อหนึ่ง dynamic logo"""
    if not boxes and not dynamic_specs:
        raise ValueError("ต้องมีอย่างน้อย 1 box")

    if mode == "delogo":
        parts = []
        for b in boxes:
            x, y, w, h = _normalize_box(b, pad, frame_size, for_delogo=True)
            parts.append(f"delogo=x={x}:y={y}:w={w}:h={h}")
        for i, (cmd_file, init_box) in enumerate(dynamic_specs or []):
            x, y, w, h = _normalize_box(init_box, pad, frame_size, for_delogo=True)
            parts.append(f"sendcmd=f='{cmd_file}'")
            parts.append(f"delogo@d{i}=x={x}:y={y}:w={w}:h={h}")
        return f"[0:v]{','.join(parts)}[out]"

    if mode == "mosaic":
        # โซ่: in -> step1 -> step2 -> ... -> out
        chain = []
        prev = "[0:v]"
        for i, b in enumerate(boxes):
            x, y, w, h = _normalize_box(b, pad, frame_size)
            sw = max(1, w // pixel_size)
            sh = max(1, h // pixel_size)
            base = f"base{i}"
            src = f"src{i}"
            mos = f"mos{i}"
            out_label = "[out]" if i == len(boxes) - 1 else f"[step{i}]"
            chain.append(
                f"{prev}split=2[{base}][{src}];"
                f"[{src}]crop={w}:{h}:{x}:{y},"
                f"scale={sw}:{sh}:flags=area,"
                f"scale={w}:{h}:flags=neighbor[{mos}];"
                f"[{base}][{mos}]overlay={x}:{y}{out_label}"
            )
            prev = f"[step{i}]"
        return ";".join(chain)

    raise ValueError(f"ไม่รู้จัก mode: {mode}")


def run_ffmpeg(
    video_path: Path,
    output_path: Path,
    boxes: list[tuple[int, int, int, int]],
    frame_size: tuple[int, int],
    mode: str = "delogo",
    pixel_size: int = 16,
    pad: int = 6,
    dynamic_specs=None,
) -> None:
    """เรนเดอร์วิดีโอใหม่โดยใช้ filter ตาม mode (เก็บเสียงเดิม)"""
    vf = _build_filter(mode, boxes, pixel_size, pad, frame_size, dynamic_specs)

    cmd = [
        "ffmpeg", "-y",
        "-i", str(video_path),
        "-filter_complex", vf,
        "-map", "[out]",
        "-map", "0:a?",
        "-c:v", "libx264", "-crf", "18", "-preset", "medium",
        "-c:a", "copy",
        "-movflags", "+faststart",
        str(output_path),
    ]
    print("▶️  ", " ".join(cmd))
    subprocess.run(cmd, check=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="ใส่โมเสสทับลายน้ำในวิดีโอ")
    default_text_boxes = [f"{x},{y},{w},{h}" for x, y, w, h in FIXED_TEXT_BOXES]

    ap.add_argument("--video", required=True, type=Path, help="ไฟล์วิดีโอ input (.mp4)")
    ap.add_argument("--logo", required=True, type=Path,
                    help="โลโก้ trigger — หา auto ในคลิป ถ้าไม่เจอ จะไม่ลบอะไรเลย")
    ap.add_argument("--extra-box", type=str, nargs="*", default=default_text_boxes,
                    help=f"ตำแหน่งคงที่เพิ่มเติมที่จะลบเมื่อพบ --logo (default: {default_text_boxes})")
    ap.add_argument("--output", default=Path("output.mp4"), type=Path)
    ap.add_argument("--mode", choices=["delogo", "mosaic"], default="delogo",
                    help="delogo=เนียนกลืน, mosaic=โมเสส")
    ap.add_argument("--threshold", type=float, default=0.55, help="ขั้นต่ำของคะแนน trigger (0-1)")
    ap.add_argument("--frames", type=int, default=60, help="จำนวนเฟรมที่ใช้สร้าง temporal mean")
    ap.add_argument("--scales", type=float, nargs="+", default=[1.0],
                    help="สเกลสัมพัทธ์เพิ่มเติม (จะคูณกับ auto-scale ของ resolution) "
                         "เช่น --scales 1.0 หรือ --scales 0.95 1.0 1.05")
    ap.add_argument("--ref-height", type=int, default=REF_HEIGHT,
                    help=f"height ของวิดีโอที่ใช้สร้าง template (default {REF_HEIGHT})")
    ap.add_argument("--pixel-size", type=int, default=16, help="ขนาดบล็อก mosaic")
    ap.add_argument("--pad", type=int, default=12, help="ขยายขอบรอบกล่อง (px)")
    args = ap.parse_args()

    cap = cv2.VideoCapture(str(args.video))
    if not cap.isOpened():
        print(f"❌ เปิดวิดีโอไม่ได้: {args.video}")
        return 1
    fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()

    auto_scale = fh / args.ref_height
    effective_scales = tuple(s * auto_scale for s in args.scales)
    print(f"📐 resolution {fw}x{fh}  auto-scale={auto_scale:.3f}  "
          f"(template จะใช้ scales={[round(s,3) for s in effective_scales]})")

    print(f"🔍 ตรวจสอบ {args.logo.name} ในคลิป (temporal mean จาก {args.frames} เฟรม) ...")
    box, score = detect_logo(args.video, args.logo,
                             sample_frames=args.frames,
                             threshold=args.threshold,
                             scales=effective_scales)
    if box is None:
        print(f"✅ ไม่พบ {args.logo.name} (max score={score:.3f}) "
              f"→ คลิปนี้ไม่มี watermark ข้ามไป ไม่เรนเดอร์")
        return 0

    x, y, w, h = box
    print(f"✅ พบ {args.logo.name} ที่ x={x} y={y} w={w} h={h} (score={score:.3f})")

    boxes: list[tuple[int, int, int, int]] = [box]
    for spec in args.extra_box:
        try:
            parts = [int(p.strip()) for p in spec.split(",")]
            ex, ey, ew, eh = parts
        except Exception:
            ap.error(f"--extra-box รูปแบบผิด: {spec!r} (ต้องเป็น x,y,w,h)")
        # scale ตาม resolution
        sx = int(round(ex * auto_scale))
        sy = int(round(ey * auto_scale))
        sw = int(round(ew * auto_scale))
        sh = int(round(eh * auto_scale))
        print(f"📦 ตำแหน่งคงที่ (ref): x={ex} y={ey} w={ew} h={eh}  "
              f"→ scaled: x={sx} y={sy} w={sw} h={sh}")
        boxes.append((sx, sy, sw, sh))

    print(f"🎬 เรนเดอร์ mode={args.mode} จำนวน {len(boxes)} จุด")
    run_ffmpeg(args.video, args.output, boxes, frame_size=(fw, fh),
               mode=args.mode, pixel_size=args.pixel_size, pad=args.pad)
    print(f"🎉 เสร็จแล้ว: {args.output}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
