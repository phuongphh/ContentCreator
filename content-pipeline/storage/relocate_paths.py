"""
Đổi tiền tố đường dẫn file đã lưu trong DB sau khi dời thư mục dữ liệu.

Bảng `videos` lưu đường dẫn TUYỆT ĐỐI (video/audio/phụ đề/thumbnail). Khi
`CONTENT_DATA_DIR` đổi (vd dời `output/` từ ổ trong sang ổ dữ liệu), các dòng cũ
vẫn trỏ về chỗ cũ: job dọn đĩa sẽ không tìm thấy file để xoá và video chưa đăng
sẽ không upload được. Script này chỉ sửa chuỗi trong DB, KHÔNG đụng tới file —
việc chép file do người vận hành làm trước đó.

Mặc định chỉ báo cáo; thêm --apply để ghi. Một dòng chỉ được đổi khi file ở
đường dẫn MỚI đã tồn tại (hoặc file cũ cũng không còn — dòng đã được dọn), nên
chạy trước khi chép xong không làm hỏng dòng nào.

Chạy: python -m storage.relocate_paths --from <thư mục cũ> --to <thư mục mới> [--apply]
"""

from __future__ import annotations

import argparse
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from storage.database import get_connection

logger = logging.getLogger(__name__)

_COLUMNS = ("video_path", "audio_path", "subtitle_path", "thumbnail_path")


def relocate(old: str, new: str, apply: bool = False) -> dict:
    """Trả {changed, waiting, columns_missing}; `waiting` = file mới chưa có mà file cũ còn."""
    old, new = os.path.abspath(old), os.path.abspath(new)
    if old == new:
        raise ValueError("--from và --to trùng nhau")
    prefix = old.rstrip(os.sep) + os.sep
    stats = {"changed": 0, "waiting": 0, "columns_missing": []}
    conn = get_connection()
    try:
        present = {row[1] for row in conn.execute("PRAGMA table_info(videos)")}
        for column in _COLUMNS:
            if column not in present:
                stats["columns_missing"].append(column)
                continue
            rows = conn.execute(
                f"SELECT id, {column} FROM videos WHERE {column} IS NOT NULL AND {column} != ''"
            ).fetchall()
            for row in rows:
                current = row[1]
                if not current.startswith(prefix):
                    continue
                target = os.path.join(new, current[len(prefix):])
                if not os.path.exists(target) and os.path.exists(current):
                    stats["waiting"] += 1
                    continue
                stats["changed"] += 1
                if apply:
                    conn.execute(f"UPDATE videos SET {column} = ? WHERE id = ?", (target, row[0]))
        if apply:
            conn.commit()
    finally:
        conn.close()
    return stats


def main(argv=None):
    logging.basicConfig(level=logging.INFO)
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument("--from", dest="old", required=True)
    parser.add_argument("--to", dest="new", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    stats = relocate(args.old, args.new, apply=args.apply)
    verb = "Đã đổi" if args.apply else "Sẽ đổi"
    print(f"{verb} {stats['changed']} đường dẫn; {stats['waiting']} dòng chờ (file mới chưa có).")
    if not args.apply:
        print("Thêm --apply để ghi vào DB.")
    return stats


if __name__ == "__main__":
    main()
