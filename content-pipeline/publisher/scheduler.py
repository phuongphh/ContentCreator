from __future__ import annotations

"""
Scheduler — Xác định loại video cần tạo theo ngày trong tuần.

Lịch nội dung (áp dụng cho CẢ 2 kênh AI Hôm Nay + Chuyện Đời):
- Thứ 2..7 (Mon–Sat): Video NGẮN (60-90s) → YouTube Shorts + TikTok
- Chủ nhật (Sun):     Video NGẮN + Video DÀI (5-10 phút, chỉ kênh AI)
Không còn ngày nghỉ (chạy đủ 7 ngày).

Đây là lịch SẢN XUẤT (pipeline tạo video loại gì mỗi ngày). Giờ ĐĂNG cụ thể do
scheduler/post_scheduler.py CADENCE quyết định (short → 12:00 mỗi ngày, long →
slot Sun 20:00 của kênh AI).
"""

import logging
from datetime import date, timedelta

import sys
import os
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

logger = logging.getLogger(__name__)

# day_of_week: 0=Mon, 1=Tue, ..., 6=Sun
SCHEDULE = {
    0: {"video_type": "short", "platforms": ["youtube_shorts", "tiktok"]},  # Monday
    1: {"video_type": "short", "platforms": ["youtube_shorts", "tiktok"]},  # Tuesday
    2: {"video_type": "short", "platforms": ["youtube_shorts", "tiktok"]},  # Wednesday
    3: {"video_type": "short", "platforms": ["youtube_shorts", "tiktok"]},  # Thursday
    4: {"video_type": "short", "platforms": ["youtube_shorts", "tiktok"]},  # Friday
    5: {"video_type": "short", "platforms": ["youtube_shorts", "tiktok"]},  # Saturday
    # Sunday: the morning run makes BOTH a short and the long video (AI track).
    # "video_type" stays the primary (long) for legacy readers; "video_types"
    # lists everything to produce. Drama has no long video (see drama pipeline).
    6: {"video_type": "long",  "video_types": ["short", "long"],
        "platforms": ["youtube", "youtube_shorts", "tiktok"]},                # Sunday
}

# Platforms each video type goes to.
PLATFORMS_BY_TYPE = {
    "short": ["youtube_shorts", "tiktok"],
    "long": ["youtube"],
}


def get_today_schedule(target_date: date = None) -> dict | None:
    """Get the publishing schedule for today (or a given date).

    Returns:
        dict with keys: video_type, platforms, scheduled_date
        or None if today is a day off.
    """
    if target_date is None:
        target_date = date.today()

    dow = target_date.weekday()
    entry = SCHEDULE.get(dow)

    if entry is None:
        logger.info("No schedule for %s (day off)", target_date)
        return None

    result = {
        "video_type": entry["video_type"],
        "video_types": list(entry.get("video_types") or [entry["video_type"]]),
        "platforms": entry["platforms"],
        "scheduled_date": target_date.isoformat(),
    }
    logger.info("Schedule for %s: %s video → %s",
                target_date, result["video_type"], ", ".join(result["platforms"]))
    return result


def get_next_scheduled_date(from_date: date = None) -> tuple[date, dict]:
    """Find the next scheduled publishing date from a given date.

    Returns:
        Tuple of (date, schedule_entry).
    """
    if from_date is None:
        from_date = date.today()

    for offset in range(1, 8):
        check_date = from_date + timedelta(days=offset)
        schedule = get_today_schedule(check_date)
        if schedule:
            return check_date, schedule

    return from_date + timedelta(days=1), get_today_schedule(from_date + timedelta(days=1))


def get_platform_label(platform: str) -> str:
    """Human-readable platform name."""
    return {
        "youtube": "YouTube",
        "youtube_shorts": "YouTube Shorts",
        "tiktok": "TikTok",
    }.get(platform, platform)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    today = date.today()
    for i in range(7):
        d = today + timedelta(days=i)
        schedule = get_today_schedule(d)
        day_name = d.strftime("%A")
        if schedule:
            print(f"{d} ({day_name}): {schedule['video_type']} → {schedule['platforms']}")
        else:
            print(f"{d} ({day_name}): OFF")
