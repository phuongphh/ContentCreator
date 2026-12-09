from __future__ import annotations

"""Operator tool: lọc kho drama theo upvote gốc.

    python -m storage.stock_filter backfill --csv <path> [--apply]
    python -m storage.stock_filter park [--apply]

Mặc định chỉ BÁO CÁO; --apply mới ghi.
"""

import argparse
import csv
import json
import logging
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
from storage.database import get_connection, get_videos_by_story
from storage.stories import effective_source_score

logger = logging.getLogger(__name__)

_MARKER = "TOP COMMENTS FROM REDDIT"
_PARKABLE = ("pending", "approved", "needs_review")


def group_counts() -> dict:
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT source, status, COUNT(*) AS n FROM stories WHERE track = 'drama' "
            "GROUP BY source, status"
        ).fetchall()
        return {f"{r['source']}/{r['status']}": r["n"] for r in rows}
    finally:
        conn.close()


def _print_counts(label: str, counts: dict) -> None:
    print(f"{label}:")
    for k in sorted(counts):
        print(f"  {k}: {counts[k]}")


def _load_csv(path: str) -> dict:
    csv.field_size_limit(16 * 1024 * 1024)
    index: dict = {}
    with open(path, newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.DictReader(f):
            rid = (row.get("id") or "").strip()
            if not rid:
                continue
            try:
                score = int(float(row.get("score")))
            except (TypeError, ValueError):
                continue
            index[rid] = (score, (row.get("verdict") or "").strip().lower(),
                          row.get("comment1") or "", row.get("comment2") or "")
    return index


def backfill(csv_path: str, apply: bool = False) -> dict:
    from collectors import hf_drama_importer as hf
    index = _load_csv(csv_path)
    before = group_counts()
    report = {"matched": 0, "unmatched": 0, "enriched": 0, "ids": []}
    conn = get_connection()
    try:
        rows = conn.execute(
            "SELECT id, source_id, status, raw_content, metadata FROM stories "
            "WHERE track = 'drama' AND source = 'huggingface' AND source_score IS NULL"
        ).fetchall()
        for row in rows:
            rid = (row["source_id"] or "").rsplit("_", 1)[-1]
            hit = index.get(rid)
            if hit is None:
                report["unmatched"] += 1
                continue
            score, verdict, c1, c2 = hit
            comments = hf._select_quality_comments(
                [{"content": c.strip(), "score": None} for c in (c1, c2) if c and c.strip()])
            meta = {}
            if row["metadata"]:
                try:
                    meta = json.loads(row["metadata"]) or {}
                except (ValueError, TypeError):
                    meta = {}
            if not isinstance(meta, dict):
                meta = {}
            if verdict:
                meta["verdict"] = verdict
            if comments:
                meta["top_comments"] = comments
            raw = row["raw_content"] or ""
            new_raw = raw
            if row["status"] != "produced" and comments and _MARKER not in raw:
                new_raw = hf._compose_raw_content(raw, comments)
                report["enriched"] += 1
            report["matched"] += 1
            report["ids"].append(row["id"])
            if apply:
                conn.execute(
                    "UPDATE stories SET source_score = ?, metadata = ?, raw_content = ? WHERE id = ?",
                    (score, json.dumps(meta, ensure_ascii=False), new_raw, row["id"]))
        if apply:
            conn.commit()
    finally:
        conn.close()
    _print_counts("Trước", before)
    _print_counts("Sau" if apply else "Sau (dry-run, chưa ghi)", group_counts())
    print(f"Khớp CSV: {report['matched']}, không khớp: {report['unmatched']}, "
          f"nối comment: {report['enriched']}")
    return report


def park(apply: bool = False) -> dict:
    before = group_counts()
    report = {"parked": [], "reset": [], "skipped_video": []}
    conn = get_connection()
    try:
        ph = ",".join("?" for _ in _PARKABLE)
        rows = conn.execute(
            f"SELECT id, source, source_score, metadata FROM stories "
            f"WHERE track = 'drama' AND status IN ({ph})", _PARKABLE).fetchall()
        for row in rows:
            if row["source"] in config.DRAMA_SCORE_EXEMPT_SOURCES:
                continue
            videos = get_videos_by_story(row["id"])
            if any((v.get("status") not in ("failed", "rejected")) for v in videos):
                report["skipped_video"].append(row["id"])
                continue
            sc = effective_source_score(dict(row))
            if sc is None or sc < config.DRAMA_MIN_SOURCE_SCORE:
                report["parked"].append(row["id"])
                if apply:
                    conn.execute("UPDATE stories SET status = 'parked' WHERE id = ?", (row["id"],))
            else:
                report["reset"].append(row["id"])
                if apply:
                    meta = {}
                    if row["metadata"]:
                        try:
                            meta = json.loads(row["metadata"]) or {}
                        except (ValueError, TypeError):
                            meta = {}
                    if not isinstance(meta, dict):
                        meta = {}
                    meta.pop("drama_youtube_narrative", None)
                    conn.execute(
                        "UPDATE stories SET status = 'pending', rubric_score = NULL, "
                        "rewritten_content = NULL, metadata = ? WHERE id = ?",
                        (json.dumps(meta, ensure_ascii=False) if meta else None, row["id"]))
        if apply:
            conn.commit()
    finally:
        conn.close()
    _print_counts("Trước", before)
    _print_counts("Sau" if apply else "Sau (dry-run, chưa ghi)", group_counts())
    print(f"Park: {len(report['parked'])}, reset về pending: {len(report['reset'])}, "
          f"bỏ qua do có video: {len(report['skipped_video'])}")
    return report


def _main() -> None:
    parser = argparse.ArgumentParser(description="Lọc kho drama theo upvote gốc")
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("backfill")
    b.add_argument("--csv", required=True)
    b.add_argument("--apply", action="store_true")
    p = sub.add_parser("park")
    p.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.command == "backfill":
        backfill(args.csv, apply=args.apply)
    else:
        park(apply=args.apply)
    if not args.apply:
        print("Chạy lại với --apply để ghi thay đổi.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    _main()
