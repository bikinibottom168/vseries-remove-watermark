#!/usr/bin/env python3
"""สแกน input/*.mp4 ทุกไฟล์ → รายงานตำแหน่ง+score+resolution
สรุปท้ายโดยจัดกลุ่มตาม resolution + เน้น outlier"""
import cv2, glob, os, sys, json, time
from pathlib import Path
sys.path.insert(0, ".")
from mosaic_watermark import detect_logo, REF_HEIGHT, FIXED_TEXT_BOXES

t0 = time.time()
files = sorted(glob.glob("input/*.mp4"))
print(f"scanning {len(files)} files...\n")

results = []
for i, path in enumerate(files, 1):
    name = os.path.basename(path)
    cap = cv2.VideoCapture(path)
    if not cap.isOpened():
        print(f"[{i:3d}/{len(files)}] {name}: เปิดไม่ได้")
        continue
    fw = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    fh = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    auto = fh / REF_HEIGHT
    try:
        box, score = detect_logo(Path(path), Path("logo.png"),
                                 sample_frames=60, threshold=0.3,
                                 scales=(auto,))
    except Exception as e:
        print(f"[{i:3d}/{len(files)}] {name}: ERROR {e}")
        continue
    rec = {
        "name": name,
        "res": f"{fw}x{fh}",
        "scale": round(auto, 3),
        "score": round(score, 3),
        "found": box is not None,
    }
    if box:
        x, y, w, h = box
        tb = FIXED_TEXT_BOXES[0]
        tx, ty, tw, th = [int(round(v*auto)) for v in tb]
        rec.update(logo=(x, y, w, h), textbox=(tx, ty, tw, th))
    results.append(rec)
    flag = "✅" if score >= 0.6 else ("⚠️ " if score >= 0.4 else "❌")
    if box:
        print(f"[{i:3d}/{len(files)}] {flag} {rec['res']:9s} s={auto:.2f} sc={score:.2f}  "
              f"logo=({x:4d},{y:4d})  {name}")
    else:
        print(f"[{i:3d}/{len(files)}] {flag} {rec['res']:9s} s={auto:.2f} sc={score:.2f}  NOT FOUND  {name}")

# save json + summary
Path("scan_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")

# group by resolution
from collections import defaultdict
groups = defaultdict(list)
for r in results:
    groups[r["res"]].append(r)

print(f"\n========== สรุป (เวลาที่ใช้ {time.time()-t0:.0f}s) ==========")
for res, items in sorted(groups.items(), key=lambda kv: -len(kv[1])):
    scores = [r["score"] for r in items]
    print(f"\n{res}  n={len(items)}  score min/avg/max = {min(scores):.2f}/{sum(scores)/len(scores):.2f}/{max(scores):.2f}")
    # หา outlier: score ต่ำกว่า avg-0.1 หรือ position ผิดปกติ
    positions = [r.get("logo") for r in items if r.get("logo")]
    if positions:
        xs = [p[0] for p in positions]; ys = [p[1] for p in positions]
        # logo ในวิดีโอ source เดียวกันควรอยู่ตำแหน่งเดียวกัน — เช็คว่า cluster ที่หลัก ๆ คือไหน
        from statistics import median
        mx, my = median(xs), median(ys)
        print(f"  median logo position: ({mx}, {my})")
        outliers = [r for r in items if r.get("logo") and
                    (abs(r["logo"][0]-mx) > 80 or abs(r["logo"][1]-my) > 80)]
        for r in outliers:
            print(f"  ⚠️  outlier: sc={r['score']:.2f} logo={r['logo']}  {r['name']}")
    # low-score แม้ position ตรง
    low = [r for r in items if r["score"] < 0.5]
    if low:
        print(f"  ค่า score ต่ำ < 0.5: {len(low)} ไฟล์")
        for r in low[:5]:
            print(f"    sc={r['score']:.2f}  logo={r.get('logo')}  {r['name']}")

print(f"\n💾 scan_results.json บันทึกแล้ว ({len(results)} records)")
