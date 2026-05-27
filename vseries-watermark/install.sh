#!/usr/bin/env bash
# ติดตั้ง vseries-watermark บน Ubuntu (ต้องรันด้วย sudo)
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "❌ ต้องรันด้วย sudo: sudo ./install.sh"
    exit 1
fi

INSTALL_DIR=/opt/vseries-watermark
CONFIG_DIR=/etc/vseries-watermark
STATE_DIR=/var/lib/vseries-watermark
SRC_DIR="$(cd "$(dirname "$0")" && pwd)"

echo "==> [1/6] ติดตั้ง system packages (apt)"
# apt-get update อาจ fail บาง repo (เช่น Plesk 404) — ไม่เป็นไร install ยังใช้ cache เดิมได้
apt-get update -y || echo "⚠️  apt update มี error บาง repo — ดำเนินการต่อด้วย cache เดิม"
apt-get install -y --no-install-recommends \
    ffmpeg \
    python3 \
    python3-venv \
    python3-pip \
    libgl1 \
    libglib2.0-0

echo "==> [2/6] สร้างโฟลเดอร์: $INSTALL_DIR $CONFIG_DIR $STATE_DIR"
mkdir -p "$INSTALL_DIR" "$CONFIG_DIR" "$STATE_DIR"

echo "==> [3/6] คัดลอกไฟล์ source → $INSTALL_DIR"
cp "$SRC_DIR/remove_watermark.py" "$INSTALL_DIR/"
cp "$SRC_DIR/watcher.py"          "$INSTALL_DIR/"
cp "$SRC_DIR/logo.png"            "$INSTALL_DIR/"

echo "==> [4/6] สร้าง venv + ติดตั้ง python packages"
if [[ ! -d "$INSTALL_DIR/venv" ]]; then
    python3 -m venv "$INSTALL_DIR/venv"
fi
"$INSTALL_DIR/venv/bin/pip" install --upgrade pip
"$INSTALL_DIR/venv/bin/pip" install \
    opencv-python-headless \
    numpy \
    pyyaml \
    requests

echo "==> [5/6] config.yml"
if [[ ! -f "$CONFIG_DIR/config.yml" ]]; then
    cp "$SRC_DIR/config.example.yml" "$CONFIG_DIR/config.yml"
    chmod 600 "$CONFIG_DIR/config.yml"
    echo ""
    echo "    📝 สร้าง $CONFIG_DIR/config.yml แล้ว — กรุณาแก้:"
    echo "       sudo nano $CONFIG_DIR/config.yml"
    echo "       (ใส่ telegram token + chat_id)"
    echo ""
else
    echo "    ✓ config.yml มีอยู่แล้ว ไม่เขียนทับ"
fi

echo "==> [6/6] systemd service"
cp "$SRC_DIR/systemd/vseries-watermark.service" /etc/systemd/system/
systemctl daemon-reload

echo ""
echo "✅ ติดตั้งเสร็จ"
echo ""
echo "ขั้นตอนถัดไป:"
echo "  1. แก้ config:  sudo nano $CONFIG_DIR/config.yml"
echo "  2. ทดสอบรอบเดียว:  sudo $INSTALL_DIR/venv/bin/python3 $INSTALL_DIR/watcher.py --config $CONFIG_DIR/config.yml --once"
echo "  3. เปิด service:  sudo systemctl enable --now vseries-watermark"
echo "  4. ดู log:  sudo journalctl -u vseries-watermark -f"
echo "  5. ตรวจ status:  sudo systemctl status vseries-watermark"
