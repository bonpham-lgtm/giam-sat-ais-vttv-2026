import json
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
import requests

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()
AIS_USER = os.environ.get("AIS_USER", "").strip()
AIS_PASS = os.environ.get("AIS_PASS", "").strip()

BASE_URL = "https://giamsatnaovet.com"
# Thay 2 đường dẫn dưới đây theo request thật trong tab Network (F12) khi đăng nhập & tải danh sách tàu
LOGIN_URL = f"{BASE_URL}/api/login"
DATA_URL = f"{BASE_URL}/api/vessels"

TARGET_VESSELS = [
    "SG.10817",
    "SG.10532",
    "SG.8191",
    "SG.10529",
    "SG.10552",
]

LOST_THRESHOLD_MINUTES = 30
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def send_telegram(message: str):
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("Thiếu TG_BOT_TOKEN hoặc TG_CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TG_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
    }
    resp = requests.post(url, json=payload, timeout=20)
    resp.raise_for_status()


def fetch_vessels_data():
    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0",
        "Referer": BASE_URL,
    })

    if AIS_USER and AIS_PASS:
        try:
            session.post(
                LOGIN_URL,
                data={"username": AIS_USER, "password": AIS_PASS},
                timeout=20,
            )
        except Exception as e:
            print(f"Cảnh báo khi đăng nhập: {e}")

    resp = session.get(DATA_URL, timeout=20)
    resp.raise_for_status()
    return resp.json()


def parse_timestamp(ts_value):
    if ts_value is None:
        return None
    if isinstance(ts_value, (int, float)):
        if ts_value > 1e11:
            ts_value = ts_value / 1000.0
        return datetime.fromtimestamp(ts_value, tz=timezone.utc)
    if isinstance(ts_value, str):
        s = ts_value.strip().replace("Z", "+00:00")
        try:
            dt = datetime.fromisoformat(s)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=VN_TZ)
            return dt.astimezone(timezone.utc)
        except ValueError:
            pass
    return None


def extract_vessel_list(raw_data):
    if isinstance(raw_data, list):
        return raw_data
    if isinstance(raw_data, dict):
        for key in ("data", "vessels", "ships", "items", "rows", "list"):
            if isinstance(raw_data.get(key), list):
                return raw_data[key]
    return []


def match_vessel(item: dict) -> str | None:
    text_blob = json.dumps(item, ensure_ascii=False).upper()
    for code in TARGET_VESSELS:
        if code.upper() in text_blob:
            return code
    return None


def extract_last_time(item: dict):
    candidate_keys = [
        "last_time", "lastTime", "last_update", "lastUpdate", "updated_at",
        "updatedAt", "time", "timestamp", "gps_time", "gpsTime", "msg_time"
    ]
    for k in candidate_keys:
        if k in item and item[k]:
            dt = parse_timestamp(item[k])
            if dt:
                return dt
    return None


def main():
    now_utc = datetime.now(timezone.utc)
    try:
        raw_data = fetch_vessels_data()
        vessels = extract_vessel_list(raw_data)
    except Exception as e:
        send_telegram(
            f"⚠️ <b>Lỗi kết nối nguồn AIS (giamsatnaovet.com)</b>\n"
            f"Chi tiết: <code>{str(e)[:300]}</code>"
        )
        raise

    found_map = {}
    for item in vessels:
        if isinstance(item, dict):
            code = match_vessel(item)
            if code:
                found_map[code] = item

    alerts = []
    missing_info = []

    for code in TARGET_VESSELS:
        item = found_map.get(code)
        if not item:
            missing_info.append(f"• <b>{code}</b>: Không tìm thấy trong dữ liệu trả về")
            continue

        last_dt = extract_last_time(item)
        if not last_dt:
            missing_info.append(f"• <b>{code}</b>: Không đọc được mốc thời gian tín hiệu")
            continue

        diff_minutes = (now_utc - last_dt).total_seconds() / 60.0
        if diff_minutes > LOST_THRESHOLD_MINUTES:
            vn_time = last_dt.astimezone(VN_TZ)
            alerts.append(
                f"🚨 <b>{code}</b> mất tín hiệu <b>{int(diff_minutes)} phút</b> "
                f"(lần cuối: {vn_time.strftime('%H:%M %d/%m/%Y')})"
            )

    if alerts:
        msg = (
            "⚓ <b>CẢNH BÁO MẤT TÍN HIỆU AIS (>30 PHÚT)</b>\n"
            "Dự án: <b>Vũng Tàu - Thị Vải</b>\n\n"
            + "\n".join(alerts)
        )
        send_telegram(msg)
        print("Đã gửi cảnh báo mất tín hiệu qua Telegram.")
    elif missing_info and os.environ.get("NOTIFY_PARSE_ISSUE") == "1":
        send_telegram(
            "ℹ️ <b>Kiểm tra cấu trúc dữ liệu AIS</b>\n" + "\n".join(missing_info)
        )
    else:
        print("Tất cả 5 tàu đều có tín hiệu trong vòng 30 phút (hoặc chờ cấu hình endpoint thực tế).")


if __name__ == "__main__":
    main()
2. Nội dung cho file .github/workflows/ais_check.yml
YAML
name: AIS Signal Monitor

on:
  schedule:
    - cron: "*/15 * * * *"
  workflow_dispatch:

jobs:
  check-ais:
    runs-on: ubuntu-latest
    steps:
      - name: Checkout code
        uses: actions/checkout@v4

      - name: Set up Python
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"

      - name: Install dependencies
        run: pip install requests

      - name: Run AIS monitor
        env:
          AIS_USER: ${{ secrets.AIS_USER }}
          AIS_PASS: ${{ secrets.AIS_PASS }}
          TG_BOT_TOKEN: ${{ secrets.TG_BOT_TOKEN }}
          TG_CHAT_ID: ${{ secrets.TG_CHAT_ID }}
        run: python monitor.py
