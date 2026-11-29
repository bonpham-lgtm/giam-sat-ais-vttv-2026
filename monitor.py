import json
import os
from datetime import datetime, timezone, timedelta
import requests

TG_BOT_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.environ.get("TG_CHAT_ID", "").strip()
AIS_BEARER_TOKEN = os.environ.get("AIS_BEARER_TOKEN", "").strip()
STATE_FILE = os.environ.get("STATE_FILE", "zone_state.json").strip()

TARGET_VESSELS = [
    "SG.10817",
    "SG.10532",
    "SG.8191",
    "SG.10529",
    "SG.10552",
]

LOST_THRESHOLD_MINUTES = 30
MAP_URL = "https://giamsatnaovet.com:5106/api/project-atons/map?projectIds=163&onlyRunning=true"

# Đa giác V1 -> V2 -> V3 -> V4 (hệ WGS-84 thập phân quy đổi từ bảng tọa độ)
ZONE_V1_V4_POLYGON = [
    (10.278128, 107.122944),  # V1: 10°16'41.26"N, 107°7'22.60"E
    (10.278142, 107.129336),  # V2: 10°16'41.31"N, 107°7'45.61"E
    (10.271811, 107.129347),  # V3: 10°16'18.52"N, 107°7'45.65"E
    (10.271800, 107.122958),  # V4: 10°16'18.48"N, 107°7'22.65"E
]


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


def format_vn_time(dt_utc: datetime) -> str:
    vn_dt = dt_utc.astimezone(timezone(timedelta(hours=7)))
    return vn_dt.strftime("%H:%M:%S %d/%m/%Y")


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


def _to_float(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(str(val).strip())
        return f
    except (ValueError, TypeError):
        return None


def extract_coords(item: dict):
    lat_keys = ("lat", "latitude", "y", "coordY", "posLat")
    lon_keys = ("lon", "lng", "longitude", "x", "coordX", "posLon")

    lat = None
    lon = None

    for k in lat_keys:
        v = _to_float(item.get(k))
        if v is not None:
            lat = v
            break

    for k in lon_keys:
        v = _to_float(item.get(k))
        if v is not None:
            lon = v
            break

    # Hỗ trợ trường hợp tọa độ nằm trong object lồng nhau (ví dụ position / location / coordinate)
    for nested_key in ("position", "location", "coordinate", "coords"):
        nested = item.get(nested_key)
        if isinstance(nested, dict):
            if lat is None:
                for k in lat_keys:
                    v = _to_float(nested.get(k))
                    if v is not None:
                        lat = v
                        break
            if lon is None:
                for k in lon_keys:
                    v = _to_float(nested.get(k))
                    if v is not None:
                        lon = v
                        break

    # Kiểm tra hợp lý cho vùng biển Việt Nam (lat ~ 8..24, lon ~ 102..118)
    if lat is not None and lon is not None:
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            return lat, lon
    return None, None


def point_in_polygon(lat: float, lon: float, polygon: list) -> bool:
    """Ray-casting algorithm: trả về True nếu (lat, lon) nằm bên trong đa giác."""
    inside = False
    n = len(polygon)
    j = n - 1
    for i in range(n):
        lat_i, lon_i = polygon[i]
        lat_j, lon_j = polygon[j]

        intersects = ((lon_i > lon) != (lon_j > lon)) and (
            lat < (lat_j - lat_i) * (lon - lon_i) / ((lon_j - lon_i) or 1e-12) + lat_i
        )
        if intersects:
            inside = not inside
        j = i
    return inside


def load_state(path: str) -> dict:
    if not path or not os.path.exists(path):
        return {"inside_v1_v4": {}}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                if not isinstance(data.get("inside_v1_v4"), dict):
                    data["inside_v1_v4"] = {}
                return data
    except Exception as exc:
        print(f"Không đọc được {path} ({exc}), khởi tạo trạng thái mới.")
    return {"inside_v1_v4": {}}


def save_state(path: str, state: dict):
    if not path:
        return
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)


def main():
    items = fetch_map_items()
    print(f"Đã lấy {len(items)} bản ghi từ MAP_URL.")

    now_utc = datetime.now(timezone.utc)
    time_vn_str = format_vn_time(now_utc)

    state = load_state(STATE_FILE)
    prev_inside_map = state.get("inside_v1_v4", {})
    next_inside_map = dict(prev_inside_map)

    lost_alerts = []
    zone_events = []

    for item in items:
        if not isinstance(item, dict):
            continue
        target_name = match_target_vessel(item)
        if not target_name:
            continue

        display_name = str(item.get("name") or target_name)

        # 1. Kiểm tra mất tín hiệu AIS
        lost_flag = bool(item.get("lostSignal"))
        reported_raw = item.get("positionReportedAt")
        reported_dt = parse_iso_time(reported_raw)

        if reported_dt:
            diff_minutes = (now_utc - reported_dt).total_seconds() / 60.0
            if diff_minutes > LOST_THRESHOLD_MINUTES or lost_flag:
                lost_alerts.append(
                    f"• <b>{target_name}</b> ({display_name}): mất tín hiệu <b>{int(diff_minutes)} phút</b> "
                    f"(lần cuối: <code>{reported_raw}</code>)"
                )
        elif lost_flag:
            lost_alerts.append(
                f"• <b>{target_name}</b> ({display_name}): cờ <code>lostSignal=true</code> (không có mốc thời gian)"
            )

        # 2. Kiểm tra VÀO / RA KHỎI vùng V1-V4
        lat, lon = extract_coords(item)
        if lat is not None and lon is not None:
            curr_inside = point_in_polygon(lat, lon, ZONE_V1_V4_POLYGON)
            prev_inside = bool(prev_inside_map.get(target_name, False))

            if curr_inside and not prev_inside:
                zone_events.append(
                    f"🟢 <b>ĐÃ VÀO V1-V4</b>: <b>{target_name}</b> ({display_name})\n"
                    f"   Tọa độ: <code>{lat:.6f}, {lon:.6f}</code> | Lúc: <code>{time_vn_str}</code>"
                )
            elif not curr_inside and prev_inside:
                zone_events.append(
                    f"🔴 <b>ĐÃ RỜI KHỎI V1-V4</b>: <b>{target_name}</b> ({display_name})\n"
                    f"   Tọa độ: <code>{lat:.6f}, {lon:.6f}</code> | Lúc: <code>{time_vn_str}</code>"
                )

            next_inside_map[target_name] = curr_inside
        else:
            print(f"Cảnh báo: Không tìm thấy tọa độ hợp lệ cho {target_name} ({display_name}).")

    state["inside_v1_v4"] = next_inside_map
    save_state(STATE_FILE, state)

    messages = []
    if zone_events:
        messages.append(
            "📍 <b>CẢNH BÁO DI CHUYỂN KHU VỰC V1–V4</b>\n"
            "Khu vực: <b>Vũng Tàu - Thị Vải</b>\n\n"
            + "\n".join(zone_events)
        )
    if lost_alerts:
        messages.append(
            "⚠️ <b>CẢNH BÁO MẤT TÍN HIỆU AIS (>30 PHÚT)</b>\n"
            "Khu vực: <b>Vũng Tàu - Thị Vải</b>\n\n"
            + "\n".join(lost_alerts)
        )

    if messages:
        full_text = "\n\n━━━━━━━━━━━━━━\n\n".join(messages)
        send_telegram(full_text)
        print("Đã gửi cảnh báo Telegram:\n", full_text)
    else:
        print(
            f"Kiểm tra lúc {now_utc.isoformat()}: Không có sự kiện vào/ra V1-V4 "
            f"và không có tàu nào mất tín hiệu >30 phút."
        )


if __name__ == "__main__":
    main()
