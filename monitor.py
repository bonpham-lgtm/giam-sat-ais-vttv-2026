import os
from datetime import datetime, timezone
import requests

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()
AIS_BEARER_TOKEN = os.environ.get("AIS_BEARER_TOKEN", "").strip()

TARGET_VESSELS = [
    "SG.10817",
    "SG.10532",
    "SG.8191",
    "SG.10529",
    "SG.10552",
]

LOST_THRESHOLD_MINUTES = 30
MAP_URL = "https://giamsatnaovet.com:5106/api/project-atons/map?projectIds=163&onlyRunning=true"


def build_auth_header(raw_token: str) -> str:
    token = (raw_token or "").strip()
    if not token:
        return ""
    if token.lower().startswith("bearer "):
        return token
    return f"Bearer {token}"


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


def fetch_map_items():
    auth_header = build_auth_header(AIS_BEARER_TOKEN)
    if not auth_header:
        raise RuntimeError("Thiếu biến môi trường AIS_BEARER_TOKEN")

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://giamsatnaovet.com/",
        "Accept": "application/json, text/plain, */*",
        "Authorization": auth_header,
    })

    resp = session.get(MAP_URL, timeout=25)
    resp.raise_for_status()
    data = resp.json()

    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for key in ("items", "targets", "data", "result", "list"):
            if isinstance(data.get(key), list):
                return data[key]
    return []


def parse_iso_time(ts_str):
    if not ts_str or not isinstance(ts_str, str):
        return None
    s = ts_str.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def normalize_code(val):
    return "".join(ch for ch in str(val or "").upper() if ch.isalnum())


def match_target_vessel(item: dict):
    candidates = [
        item.get("name"),
        item.get("identityCode"),
        item.get("vesselName"),
        item.get("code"),
    ]
    joined_norm = " ".join(normalize_code(c) for c in candidates if c is not None)
    for target in TARGET_VESSELS:
        if normalize_code(target) in joined_norm:
            return target
    return None


def main():
    items = fetch_map_items()
    print(f"Đã lấy {len(items)} bản ghi từ MAP_URL.")
    now_utc = datetime.now(timezone.utc)
    alerts = []

    for item in items:
        if not isinstance(item, dict):
            continue
        target_name = match_target_vessel(item)
        if not target_name:
            continue

        display_name = str(item.get("name") or target_name)
        lost_flag = bool(item.get("lostSignal"))
        reported_raw = item.get("positionReportedAt")
        reported_dt = parse_iso_time(reported_raw)

        if reported_dt:
            diff_minutes = (now_utc - reported_dt).total_seconds() / 60.0
            if diff_minutes > LOST_THRESHOLD_MINUTES or lost_flag:
                alerts.append(
                    f"• <b>{target_name}</b> ({display_name}): mất tín hiệu <b>{int(diff_minutes)} phút</b> "
                    f"(lần cuối: <code>{reported_raw}</code>)"
                )
        elif lost_flag:
            alerts.append(
                f"• <b>{target_name}</b> ({display_name}): cờ <code>lostSignal=true</code> (không có mốc thời gian)"
            )

    if alerts:
        text = (
            "⚠️ <b>CẢNH BÁO MẤT TÍN HIỆU AIS (>30 PHÚT)</b>\n"
            "Khu vực: <b>Vũng Tàu - Thị Vải</b>\n\n"
            + "\n".join(alerts)
        )
        send_telegram(text)
        print("Đã gửi cảnh báo Telegram:\n", text)
    else:
        print(f"Kiểm tra lúc {now_utc.isoformat()}: Không có tàu nào trong nhóm mất tín hiệu >30 phút.")


if __name__ == "__main__":
    main()
