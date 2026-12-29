from __future__ import annotations

"""
Drama Track Orchestrator (Phase 5 EPIC #5.4) — pipeline end-to-end:

1. Collect  — nguồn story cho track Drama: HuggingFace (con trỏ tiến), Arctic
              Shift, Lemmy, Google Sheet và seed thủ công qua Telegram
              (notifier/seed_bot.py: /seed_vn, /seed_url). Bước này an toàn khi
              rỗng — score/rewrite/render đọc thẳng từ bảng `stories` nên seed
              nào cũng chảy qua.
2. Score    — rubric 6 tiêu chí bằng Haiku (Phase 3, processors/drama_scorer.py)
3. Rewrite  — Việt hoá bằng Sonnet (Phase 3, processors/drama_rewriter.py)
4. Render   — TTS + phụ đề + multi-scene composer (Phase 4, video/drama_composer.py)
5. Dispatch — TỰ phát hành (review_bot.auto_dispatch): YouTube (Chuyện Đời) tự
              đăng theo CADENCE qua scheduler/post_scheduler.py, TikTok gửi
              Telegram (Bé MC) đăng tay + 1 tin FYI. KHÔNG còn nút ✅ chặn.

Resume-from-crash: mỗi bước đọc trạng thái từ DB thay vì nhớ trong RAM —
story đi 'pending' → (scored) → 'approved' → 'produced'; video đi 'draft' →
'ready' → 'approved' → 'published'. Chạy lại sau crash:
- collector dedupe theo source_id (Phase 2);
- scorer/rewriter chỉ nhặt story chưa có rubric_score/rewritten_content;
- render bỏ qua story đã có video row (videos.story_id, migration 006) — một
  lần crash giữa render không bao giờ tạo 2 video cho 1 story;
- upload dedupe nằm ở scheduler (claim + platform_video_id).

Chạy: python main_drama.py [--step collect|score|rewrite|render] [--limit N]
(không có --step = chạy đủ các bước).
"""

import argparse
import json
import logging
import logging.handlers
import os
import re
import sys
from datetime import date, datetime
from difflib import SequenceMatcher

sys.path.insert(0, os.path.dirname(__file__))

import config
import config_drama
from storage.database import (
    init_db, insert_video, update_video_paths, update_video_status,
    update_video_metadata, get_videos_by_story, set_video_subtitles_burned,
    set_video_experiment,
)
from storage.pipeline_state import get_int, set_int
from storage.stories import get_by_status, get_ranked, update_status

LOGS_DIR = os.path.join(os.path.dirname(__file__), "logs")
os.makedirs(LOGS_DIR, exist_ok=True)

logging.basicConfig(
    level=getattr(logging, config.LOG_LEVEL, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.handlers.RotatingFileHandler(
            os.path.join(LOGS_DIR, "drama_pipeline.log"),
            maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8",
        ),
    ],
)
logger = logging.getLogger(__name__)

DRAMA_DESTINATION = "drama_youtube"  # khoá trong channels.py

RENDER_CYCLE_KEY = "drama_youtube.render_cycle_position"
RENDER_CYCLE = ("conversation", "narrative", "narrative",
                "debate", "narrative", "narrative")


BG_EXPERIMENT_ID = "drama_bg_video"


def _bg_now() -> datetime:
    """Current product-local time (Asia/Ho_Chi_Minh, UTC+7, no DST). Patchable."""
    from datetime import timedelta, timezone
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Asia/Ho_Chi_Minh")
    except Exception:  # noqa: BLE001 - tzdata missing: fixed offset is identical
        tz = timezone(timedelta(hours=7))
    return datetime.now(tz)


def bg_experiment_arm(now: datetime | None = None) -> str | None:
    """None when the switch is off (no enrollment); else "clip" on even local
    days of the month, "photo" on odd ones."""
    if not config_drama.DRAMA_BG_VIDEO_ENABLED:
        return None
    day = (now or _bg_now()).day
    return "clip" if day % 2 == 0 else "photo"


def _normalize_speech(text: str) -> str:
    """Chuẩn hoá text để so trùng NỘI DUNG ĐỌC: bỏ dấu câu, hạ chữ thường,
    gộp whitespace. Hai câu chỉ khác dấu chấm/phẩy/xuống dòng đọc lên y hệt
    nhau — so sánh raw string sẽ trượt các bản trùng kiểu đó.
    """
    return " ".join(re.sub(r"[^\w\s]", " ", text.lower()).split())


def _spoken_duplicate(part: str, whole: str) -> bool:
    """True nếu `part` đã được đọc bên trong `whole` (trùng nội dung nói).

    Hai tầng — cả hai chạy trên text đã _normalize_speech():
    1. Containment: `part` xuất hiện nguyên văn (sau chuẩn hoá) trong `whole`.
    2. Fuzzy prefix: model hay lặp lại hook/title ở CÂU MỞ ĐẦU script với vài
       chữ xê dịch ("Tôi không ngờ chồng mình..." vs "Không ngờ chồng mình...")
       — exact match trượt nhưng người nghe vẫn nghe "đọc tiêu đề 2 lần".
       So SequenceMatcher giữa `part` và đoạn đầu cùng độ dài của `whole`;
       >= 0.8 coi là trùng. Chỉ so PREFIX (không trượt cửa sổ cả bài) để một
       câu tình cờ giống ở giữa chuyện không bị cắt oan.
    """
    p, w = _normalize_speech(part), _normalize_speech(whole)
    if not p or not w:
        return False
    if p in w:
        return True
    p_words, w_words = p.split(), w.split()
    prefix = " ".join(w_words[:len(p_words)])
    return SequenceMatcher(None, p, prefix).ratio() >= 0.8


def _closing_question(rewrite: dict, dialogue: list[dict]) -> str:
    """Câu hỏi cuối của kịch bản v3 dạng hội thoại, để NGƯỜI DẪN CHUYỆN đọc.

    Câu hỏi mời khán giả chọn phe không phải lời nhân vật. Kịch bản v3 viết trước
    19/12/2026 lưu câu hỏi dính vào cuối lượt thoại cuối cùng (giọng nhân vật đọc
    luôn câu hỏi): gỡ nó khỏi lượt đó (sửa `dialogue` tại chỗ). Trả về "" khi không
    phải kịch bản v3 hoặc không có câu hỏi.
    """
    if not rewrite.get("v3"):
        return ""
    q = rewrite.get("question")
    question = (q.get("text") if isinstance(q, dict) else "") or ""
    # Same cleaning as the character lines (parse_dialogue), so the suffix match below
    # works on a stored line and no markup reaches TTS or the subtitles.
    from video.text_preprocessor import strip_nonspeech_artifacts
    question = strip_nonspeech_artifacts(str(question).strip())
    if not question:
        return ""
    last = dialogue[-1]
    text = str(last.get("text", "")).rstrip()
    if text.endswith(question) and text[:-len(question)].strip():
        last["text"] = text[:-len(question)].rstrip()
    return question


def build_narration(rewrite: dict, dialogue: list[dict] | None = None) -> str:
    """Ghép text TTS từ output rewriter: hook + script + vn_reactions + vn_commentary.

    Prompt rewriter trả hook/vn_commentary/vn_reactions thành FIELD RIÊNG nhưng
    model có thể đã lặp các phần này bên trong script (nhất là hook/title ở câu
    mở đầu). Bản cũ chỉ check substring RAW — hook lặp lại với khác biệt dấu
    câu/vài chữ vẫn lọt, khiến video đọc tiêu đề 2 lần; tệ hơn,
    subtitle_generator lại XOÁ segment trùng khỏi phụ đề (audio thì vẫn đọc)
    nên toàn bộ phụ đề phía sau lệch timing. Fix tận gốc tại đây: so trùng
    theo NỘI DUNG ĐỌC (bỏ dấu câu/hoa thường) + fuzzy match câu mở đầu script
    (xem _spoken_duplicate). Prompt v2 cũng cấm script mở đầu bằng hook —
    check này là enforcement cho story cũ lẫn model không nghe lời.

    `vn_reactions` (beat "cộng đồng phán xử" Việt hoá từ top comments Reddit —
    issue #92 follow-up) đặt SAU script, TRƯỚC commentary: story → đám đông phán
    xử → góc nhìn người kể + CTA. Optional: story không có comment thì field rỗng
    và bị bỏ qua, nên narration của story cũ không đổi.

    Với hội thoại (conversation/debate), phần mở (hook) và phần kết
    (reactions + commentary + CTA) là lời NGƯỜI DẪN CHUYỆN, không phải lời
    nhân vật: chúng được chèn thành lượt riêng speaker "N" ở đầu/cuối
    `dialogue` (sửa tại chỗ) để TTS đọc bằng giọng người dẫn chuyện
    (`TTS_VOICE_ID_DRAMA_NARRATOR`, issue #184) và phụ đề vẫn khớp từng lượt.
    Câu hỏi cuối của kịch bản v3 cũng là lời người dẫn chuyện: nó mở đầu phần kết,
    trước reactions/commentary/CTA (xem _closing_question).

    Mỗi phần được gỡ artifact phi-giọng-đọc (delimiter/markdown lọt từ LLM)
    TRƯỚC khi ghép: narration này vừa là input TTS vừa được lưu làm
    script_text cho phụ đề — sanitize ở đây giữ audio và phụ đề khớp nhau.
    """
    from video.text_preprocessor import strip_nonspeech_artifacts
    question = ""
    if dialogue:
        question = _closing_question(rewrite, dialogue)
        script = "\n\n".join(turn["text"] for turn in dialogue)
    else:
        script = strip_nonspeech_artifacts((rewrite.get("script") or "").strip())
    hook = strip_nonspeech_artifacts((rewrite.get("hook") or "").strip())
    reactions = strip_nonspeech_artifacts((rewrite.get("vn_reactions") or "").strip())
    commentary = strip_nonspeech_artifacts((rewrite.get("vn_commentary") or "").strip())

    intro = []
    outro = []
    if hook and not _spoken_duplicate(hook, script):
        intro.append(hook)
    elif hook and script:
        logger.info("Hook already spoken at the start of script — not repeating it")
    if question:
        outro.append(question)
    if reactions and not _spoken_duplicate(reactions, script):
        outro.append(reactions)
    if commentary and not _spoken_duplicate(commentary, script):
        outro.append(commentary)

    # CTA cuối narration (chủ kênh 07/2026): drama kết bằng giọng "follow"
    # ("Follow để nghe chuyện đời mỗi ngày"). Guarantee tầng code — prompt
    # rewriter đã dặn nhưng story cũ/model không nghe lời vẫn được cứu; đã có
    # CTA trong commentary (kể cả biến thể "follow"/"đăng ký kênh") thì hàm
    # không nối gì (không đọc 2 lần).
    from video.text_preprocessor import ensure_subscribe_cta
    text = "\n\n".join(intro + ([script] if script else []) + outro)
    narration = ensure_subscribe_cta(text, config.DRAMA_SUBSCRIBE_CTA,
                                     extra_markers=("follow",))
    if dialogue:
        from video.drama_composer import NARRATOR_SPEAKER
        closing = ("\n\n".join(outro) + narration[len(text):]).strip()
        if intro:
            dialogue.insert(0, {"speaker": NARRATOR_SPEAKER, "display_name": "",
                                "text": "\n\n".join(intro)})
        if closing:
            dialogue.append({"speaker": NARRATOR_SPEAKER, "display_name": "",
                             "text": closing})
    return narration


def _dispatch_stuck_videos() -> int:
    """Tự phát hành lại video drama đã render xong nhưng chưa dispatch được.

    auto_dispatch() lỗi (Telegram/scheduler down lúc render) để video kẹt
    'ready' trong khi story đã 'produced' — resume guard chặn render lại nên
    không gì tự đẩy video đó đi nữa (finding của Codex review PR #70). Mỗi lần
    chạy render, thử dispatch lại; auto_dispatch claim 'ready'→'approved' nên
    không bao giờ route trùng.
    """
    from storage.database import get_videos_by_status
    from notifier.review_bot import auto_dispatch
    count = 0
    for video in get_videos_by_status("ready"):
        if video.get("track") != "drama":
            continue
        if auto_dispatch(video["id"]):
            count += 1
        else:
            logger.warning("Re-dispatch failed again for video %d", video["id"])
    if count:
        logger.info("Re-dispatched %d stuck 'ready' drama video(s)", count)
    return count


def _reschedule_unqueued_videos() -> int:
    """Cứu video đã phát hành nhưng chưa có lịch đăng YouTube (issue #115).

    Best-effort: DB chưa migrate / scheduler lỗi thì chỉ log, KHÔNG chặn render.
    """
    try:
        from scheduler.post_scheduler import reschedule_unqueued
        return reschedule_unqueued(track="drama")
    except Exception as e:
        logger.warning("Reschedule video chưa có lịch lỗi (non-fatal): %s", e)
        return 0


def _render_budget(limit: int) -> int:
    """Số video được phép render lần này = min(limit, chỗ trống trong queue).

    Backpressure của issue #115: CADENCE drama_youtube chỉ có 1 slot/ngày
    (T2-T7) nên render nhiều hơn sức đăng chỉ tạo backlog 30 ngày rồi video
    thứ 2 mỗi ngày rơi khỏi lịch — tốn TTS/ảnh/disk cho video không có chỗ.
    Buffer vẫn còn, nhưng nằm ở tầng RẺ: story 'approved' tích trong bảng
    `stories`, ngày nào queue vơi thì render tiếp.

    Lỗi tra cứu (DB chưa migrate...) → trả `limit` như cũ: backpressure là
    tối ưu chi phí, không được phép làm dừng cả pipeline.
    """
    try:
        from scheduler.post_scheduler import queue_capacity, queue_depth_days
        capacity = queue_capacity("drama_youtube", track="drama",
                                  video_type="short")
        depth = queue_depth_days("drama_youtube")
    except Exception as e:
        logger.warning("Không đo được độ sâu queue (non-fatal): %s", e)
        return limit
    if capacity <= 0:
        logger.info(
            "Queue drama_youtube đã đủ %.1f ngày (trần %d) — bỏ qua render hôm "
            "nay, story vẫn nằm chờ ở bảng stories",
            depth, config.queue_target_days("drama_youtube"))
        return 0
    if capacity < limit:
        logger.info("Queue drama_youtube còn %d slot trong %d ngày tới — render "
                    "%d/%d video", capacity,
                    config.queue_target_days("drama_youtube"), capacity, limit)
    return min(limit, capacity)


def _render_format(story: dict) -> str:
    from processors.drama_rewriter import dialogue_issues, parse_dialogue

    try:
        rewrite = json.loads(story.get("rewritten_content") or "")
    except (TypeError, ValueError):
        return "narrative"
    turns = parse_dialogue(rewrite)
    if not turns or dialogue_issues(rewrite, turns):
        return "narrative"
    fmt = rewrite.get("narrative_format") or rewrite.get("format") or "conversation"
    return fmt if fmt in config.DRAMA_DIALOGUE_FORMATS else "narrative"


def render_approved_stories(limit: int | None = None,
                            summary: dict | None = None) -> list[int]:
    """Render các story 'approved' (đã Việt hoá) thành video + tự phát hành.

    Returns list video_id đã tạo. Story đã có video (resume guard) bị bỏ qua
    không tính vào limit.
    """
    limit = limit if limit is not None else config.DRAMA_VIDEOS_PER_RUN
    _dispatch_stuck_videos()
    _reschedule_unqueued_videos()
    limit = _render_budget(limit)
    if limit <= 0:
        return []
    # Queue room for a multi-part story: every part counts as one video, and the
    # parts of one story are rendered in the same run even past the per-run limit.
    room = _render_budget(max(limit, 3)) if config_drama.DRAMA_MULTIPART_ENABLED else limit
    if config_drama.DRAMA_CATEGORY_PLAN_ENABLED:
        if room == limit:
            return _render_by_category(limit, summary)
        return _render_by_category(limit, summary, room=room)
    # Search the approved backlog for the due format. A recent-only slice can
    # miss dialogue whenever fresh narrative drafts arrive every day.
    candidates = [
        (story, _render_format(story))
        for story in get_ranked("approved", "drama")
    ]
    created: list[int] = []
    attempts_left = limit * 3
    while candidates and len(created) < limit and attempts_left:
        if config_drama.DRAMA_MULTIPART_ENABLED:
            candidates = _fitting(candidates, room - len(created), key=lambda c: c[0])
            if not candidates:
                break
        position = get_int(RENDER_CYCLE_KEY, 0) % len(RENDER_CYCLE)
        due = RENDER_CYCLE[position]
        cont = (next((i for i, (s, _) in enumerate(candidates) if _is_continuation(s)), None)
                if config_drama.DRAMA_MULTIPART_ENABLED else None)
        index = cont if cont is not None else next(
            (i for i, (_, fmt) in enumerate(candidates) if fmt == due), None)
        matched = index is not None and cont is None
        if index is None:
            index = next((i for i, (_, fmt) in enumerate(candidates)
                          if fmt == "narrative"), 0)
            if due != "narrative" and summary is not None:
                summary.setdefault("render_notes", []).append(
                    f"Thiếu kịch bản dạng {due}: dựng narrative thay thế, giữ nguyên vị trí chu kỳ")
        story, _ = candidates.pop(index)
        missing = _missing_parts(story)
        if missing is not None:
            if not missing:
                logger.info("Story %d already has every part — skipping (resume guard)",
                            story["id"])
                continue
            attempts_left -= 1
            ids = _render_multipart(story, missing, _multipart_info(story)[1])
            created.extend(ids)
            if ids and matched:
                set_int(RENDER_CYCLE_KEY, (position + 1) % len(RENDER_CYCLE))
            continue
        # Resume guard: row 'failed' (lỗi transient đã phát hiện — TTS chết,
        # ffmpeg lỗi) KHÔNG chặn retry; mọi row khác (kể cả 'draft' do crash
        # giữa render — không biết đã đi tới đâu) chặn auto-render lại, chờ
        # người xử lý tay.
        existing = [v for v in get_videos_by_story(story["id"])
                    if v.get("status") not in ("failed", "rejected")]
        if existing:
            logger.info("Story %d already has video %s — skipping (resume guard)",
                        story["id"], [v["id"] for v in existing])
            continue
        attempts_left -= 1
        video_id = _render_story(story)
        if video_id:
            created.append(video_id)
            if matched:
                set_int(RENDER_CYCLE_KEY, (position + 1) % len(RENDER_CYCLE))
    logger.info("Rendered %d drama video(s): %s", len(created), created)
    return created


def _upcoming_post_days(count: int) -> list[datetime]:
    """Next `count` free YouTube short slots of the drama channel (existing cadence)."""
    from scheduler.post_scheduler import CADENCE, free_slots
    specs = CADENCE[("drama_youtube", "drama", "short")]
    # Same clock as scheduler.post_scheduler.schedule_video (naive host-local
    # datetime.now()), so predicted slots match the slots actually assigned.
    now = datetime.now()
    return free_slots(DRAMA_DESTINATION, specs, now, days=max(30, count * 2))[:count]


def _fitting(candidates: list, room_left: int, key=lambda s: s) -> list:
    """Drop multi-part stories that need more videos than the queue has room for
    (they are not started; a one-part story is chosen instead)."""
    kept = []
    for c in candidates:
        missing = _missing_parts(key(c))
        if missing is None or len(missing) <= room_left:
            kept.append(c)
    return kept


def _render_by_category(limit: int, summary: dict | None,
                        room: int | None = None) -> list[int]:
    """Part B render: each video takes the top script of its slot's weekday category.

    Missing category → top script overall (never skip) + a report line.
    A multi-part story is chosen by its part 1's slot; later parts follow on the
    next free slots whatever their weekday category.
    """
    from processors import drama_categories as cats
    room = limit if room is None else room
    candidates = list(get_ranked("approved", "drama"))  # best score first
    created: list[int] = []
    attempts_left = limit * 3
    while candidates and len(created) < limit and attempts_left:
        if config_drama.DRAMA_MULTIPART_ENABLED:
            candidates = _fitting(candidates, room - len(created))
            if not candidates:
                break
        cont = next((s for s in candidates if _is_continuation(s)), None) \
            if config_drama.DRAMA_MULTIPART_ENABLED else None
        if cont is not None:
            candidates.remove(cont)
            missing = _missing_parts(cont)
            attempts_left -= 1
            created.extend(_render_multipart(cont, missing, _multipart_info(cont)[1]))
            continue
        # Re-read the real queue each time: the next free slot only advances
        # when the previous video was actually scheduled (dispatch can fail).
        try:
            slot_days = _upcoming_post_days(1)
        except Exception as e:  # noqa: BLE001 - planning must never stop rendering
            logger.warning("Không tính được ngày đăng kế tiếp (%s) — chọn truyện điểm cao nhất", e)
            slot_days = []
        slot = slot_days[0] if slot_days else None
        story = None
        if slot is not None:
            cat = cats.category_for_date(slot)
            story = cats.pick_for_category(candidates, cat)
            if story is None:
                note = (f"thiếu truyện chuyên mục {cats.category_label(cat)} "
                        f"cho ngày {cats.day_label(slot)}")
                logger.warning(note)
                if summary is not None:
                    summary.setdefault("category_notes", []).append(note)
        if story is None:
            story = candidates[0]
        candidates.remove(story)
        missing = _missing_parts(story)
        if missing is not None:
            if not missing:
                logger.info("Story %d already has every part — skipping (resume guard)",
                            story["id"])
                continue
            attempts_left -= 1
            created.extend(_render_multipart(story, missing, _multipart_info(story)[1]))
            continue
        existing = [v for v in get_videos_by_story(story["id"])
                    if v.get("status") not in ("failed", "rejected")]
        if existing:
            logger.info("Story %d already has video %s — skipping (resume guard)",
                        story["id"], [v["id"] for v in existing])
            continue
        attempts_left -= 1
        video_id = _render_story(story)
        if video_id:
            created.append(video_id)
    logger.info("Rendered %d drama video(s): %s", len(created), created)
    return created


YOUTUBE_TITLE_MAX = 100  # publisher/youtube_uploader.py cuts titles here
PART_TITLE_RE = re.compile(r"\(Phần (\d+)/(\d+)\)\s*$")
# Whether the last _render_story() dispatch (schedule/Telegram) succeeded; the
# multi-part loop stops on a failed dispatch so parts never queue out of order.
_LAST_DISPATCH_OK = [True]


def _part_title(title: str, index: int, total: int) -> str:
    """`title (Phần i/N)`, shortening the base title so the marker always survives.

    The YouTube uploader cuts titles at YOUTUBE_TITLE_MAX characters; without this
    a long title would be published with the part marker cut off.
    """
    suffix = f" (Phần {index}/{total})"
    room = YOUTUBE_TITLE_MAX - len(suffix)
    if len(title) > room:
        title = title[:room - 1].rstrip() + "…"
    return title + suffix


def _multipart_info(story: dict) -> tuple[dict, int] | None:
    """(rewrite, total_parts) for a stored multi-part script while the switch is on."""
    if not config_drama.DRAMA_MULTIPART_ENABLED:
        return None
    try:
        rewrite = json.loads(story.get("rewritten_content") or "")
    except (TypeError, ValueError):
        return None
    if not isinstance(rewrite, dict) or not rewrite.get("multipart"):
        return None
    parts = rewrite.get("parts")
    if (not isinstance(parts, list) or not 2 <= len(parts) <= 3
            or rewrite.get("total_parts") != len(parts)
            or not all(isinstance(p, dict) and p.get("script") for p in parts)):
        return None
    return rewrite, len(parts)


def _done_parts(story_id: int) -> set[int] | None:
    """Parts that already have a valid (not failed/rejected) video.

    None when a valid video without a part marker exists (story already produced
    as a single video).
    """
    done: set[int] = set()
    for v in get_videos_by_story(story_id):
        if v.get("status") in ("failed", "rejected"):
            continue
        m = PART_TITLE_RE.search(v.get("youtube_title") or "")
        if not m:
            return None
        done.add(int(m.group(1)))
    return done


def _missing_parts(story: dict) -> list[int] | None:
    """None for a one-part story; else the part numbers still without a video."""
    info = _multipart_info(story)
    if info is None:
        return None
    total = info[1]
    done = _done_parts(story["id"])
    if done is None:
        return []
    missing = [i for i in range(1, total + 1) if i not in done]
    # A part stuck at 'draft' (crashed render) is not finished: parts after it wait
    # until it is resolved, so later parts never publish ahead of it.
    drafts = {int(m.group(1)) for v in get_videos_by_story(story["id"])
              if v.get("status") == "draft"
              for m in [PART_TITLE_RE.search(v.get("youtube_title") or "")] if m}
    if drafts:
        first_draft = min(drafts)
        missing = [i for i in missing if i < first_draft]
    return missing


def _part_scheduled(video_id: int) -> bool:
    """True when the video has an active schedule on its destination channel."""
    from storage.database import get_video
    from storage.scheduled_posts import find_active
    video = get_video(video_id) or {}
    destination = video.get("destination")
    if not destination:
        return True
    return find_active(video_id, destination) is not None


def _is_continuation(story: dict) -> bool:
    """Multi-part story with some (not all, not zero) parts already rendered."""
    missing = _missing_parts(story)
    return missing is not None and 0 < len(missing) < _multipart_info(story)[1]


def _part_view(rewrite: dict, index: int, total: int) -> dict:
    """The rewrite as a single-video script for part `index` of `total`."""
    part = rewrite["parts"][index - 1]
    view = dict(rewrite)
    view["hook"] = part.get("hook") or ""
    view["script"] = part["script"]
    view["beats"] = part.get("beats")
    view["opening_candidates"] = part.get("opening_candidates")
    view["bg_queries"] = part.get("bg_queries")  # each part films its own beats
    view["vn_commentary"] = rewrite.get("vn_commentary") or ""
    view["vn_reactions"] = rewrite.get("vn_reactions") or ""
    view.pop("question", None)
    if index == total:
        if part.get("question"):
            view["question"] = part["question"]
    else:
        # Cliffhanger is the end of the script; the teaser follows it. No comment
        # invite, no net-citizen comments before the final part.
        view["vn_commentary"] = config_drama.DRAMA_MULTIPART_TEASER
        view["vn_reactions"] = ""
    return view


def _render_multipart(story: dict, missing: list[int], total: int) -> list[int]:
    """Render the missing parts in order; stop at the first failure."""
    ids: list[int] = []
    for index in missing:
        _LAST_DISPATCH_OK[0] = True
        video_id = _render_story(story, part=(index, total))
        if not video_id:
            break
        ids.append(video_id)
        if not _LAST_DISPATCH_OK[0]:
            logger.warning("Story %d part %d not dispatched — later parts wait for the "
                           "next run to keep the order", story["id"], index)
            break
    return ids


def _render_story(story: dict, part: tuple[int, int] | None = None) -> int | None:
    """Render 1 story: TTS → subtitle → compose → DB → push review.

    `part=(i, N)` renders part i of a multi-part story as its own video: title
    "(Phần i/N)", the part's script, and the story turns 'produced' only once
    every part has a video.

    Thứ tự ghi DB cho resume an toàn: insert video row (gắn story_id) TRƯỚC
    khi render — crash giữa render để lại row 'draft' + story vẫn 'approved',
    lần chạy sau resume guard thấy row là bỏ qua (người xử lý tay row draft
    mồ côi, thay vì pipeline tự render trùng). Lỗi transient PHÁT HIỆN ĐƯỢC
    (TTS/ffmpeg trả lỗi) thì row chuyển 'failed' → lần chạy sau tự retry.
    Story chỉ chuyển 'produced' sau khi render xong toàn bộ.
    """
    def _fail(video_id: int, why: str) -> None:
        # Lỗi transient đã phát hiện → row 'failed' để lần chạy sau tự retry
        # (resume guard bỏ qua row failed); khác với crash (row kẹt 'draft').
        logger.error("%s — video %d marked failed for retry", why, video_id)
        update_video_status(video_id, "failed")

    story_id = story["id"]
    try:
        rewrite = json.loads(story.get("rewritten_content") or "")
        if not isinstance(rewrite, dict):
            raise ValueError("rewritten_content must be a JSON object")
    except (ValueError, TypeError):
        logger.error("Story %d has malformed rewritten_content — flagging needs_review",
                     story_id)
        update_status(story_id, "needs_review")
        return None

    if part is not None:
        try:
            rewrite = _part_view(rewrite, part[0], part[1])
        except (KeyError, IndexError, TypeError):
            logger.error("Story %d has no usable part %d — flagging needs_review",
                         story_id, part[0])
            update_status(story_id, "needs_review")
            return None

    from processors.drama_rewriter import dialogue_issues, parse_dialogue
    dialogue = parse_dialogue(rewrite)
    issues = dialogue_issues(rewrite, dialogue)
    if issues:
        logger.warning("Story %d has invalid dialogue: %s", story_id, issues)
        update_status(story_id, "needs_review")
        return None

    narration = build_narration(rewrite, dialogue)
    if not narration:
        logger.error("Story %d has empty narration — flagging needs_review", story_id)
        update_status(story_id, "needs_review")
        return None

    title = rewrite.get("title", "") or (story.get("title") or "")
    if part is not None:
        title = _part_title(title, *part)
    tags = rewrite.get("tags") or []
    hashtags = " ".join(f"#{str(t).strip().lstrip('#').replace(' ', '')}"
                        for t in tags if str(t).strip())

    description = rewrite.get("hook", "") or title
    if part is not None and part[0] > 1:
        description = title  # the hook of a later part is its recap sentence
    if config_drama.DRAMA_CATEGORY_PLAN_ENABLED:
        from processors.drama_categories import category_hashtag
        cat_tag = category_hashtag(story.get("category"))
        if cat_tag:
            description = f"{description}\n\n{cat_tag}"
            hashtags = f"{hashtags} {cat_tag}".strip()

    video_id = insert_video(
        video_type="short",
        script_text=narration,
        youtube_title=title,
        youtube_description=description,
        tiktok_caption=title,
        tiktok_hashtags=hashtags,
        track="drama",
        destination=DRAMA_DESTINATION,
        story_id=story_id,
    )

    # Opt-in background experiment: the label records the ASSIGNED arm even if
    # some/all clip scenes later fall back to photos.
    bg_when = None
    if part is not None and config_drama.DRAMA_BG_VIDEO_ENABLED:
        # Each part is labelled by its own posting day (parts may differ).
        try:
            slots = _upcoming_post_days(1)
            bg_when = slots[0] if slots else None
        except Exception as e:  # noqa: BLE001 - labelling must never stop rendering
            logger.warning("Không tính được ngày đăng của phần %d (%s)", part[0], e)
    bg_arm = bg_experiment_arm(bg_when)
    if bg_arm:
        set_video_experiment(video_id, BG_EXPERIMENT_ID, bg_arm)

    base_dir = os.path.join(config.VIDEO_OUTPUT_DIR, "drama", date.today().isoformat())
    os.makedirs(base_dir, exist_ok=True)

    # TTS với voice riêng của track drama (Phase 4).
    from video.tts_client import synthesize_for_track, get_audio_duration
    from video.text_preprocessor import preprocess_for_tts
    audio_path = os.path.join(base_dir, f"audio_{video_id}.mp3")
    timeline = None
    if dialogue:
        from video.drama_composer import synthesize_dialogue
        stitched = synthesize_dialogue(
            dialogue, audio_path,
            narrative_format=rewrite.get("narrative_format"))
        if not stitched:
            logger.error("Dialogue TTS failed for story %d — needs_review", story_id)
            update_video_status(video_id, "failed")
            update_status(story_id, "needs_review")
            return None
        timeline = stitched[0]
    elif not synthesize_for_track(preprocess_for_tts(narration), "drama", audio_path):
        _fail(video_id, f"TTS failed for story {story_id}")
        return None
    duration = get_audio_duration(audio_path)
    if duration <= 0:
        _fail(video_id, f"Cannot determine audio duration for story {story_id}")
        return None

    # Subtitle: whisper-aligned nếu bật, fallback word-count (same as track AI).
    from video.subtitle_generator import generate_srt, write_entries_srt
    srt_path = os.path.join(base_dir, f"subtitle_{video_id}.srt")
    entries = None
    result = None
    if timeline:
        from video.drama_composer import write_dialogue_srt
        result = write_dialogue_srt(dialogue, timeline, srt_path)
    else:
        if config.SUBTITLE_TIMING_MODE == "whisper":
            try:
                from video.subtitle_aligner import align
                entries = align(audio_path, narration)
            except Exception as e:
                logger.warning("Whisper alignment error: %s — using word-count", e)
        result = (write_entries_srt(entries, srt_path) if entries
                  else generate_srt(narration, duration, srt_path))
    if not result:
        _fail(video_id, f"Subtitle generation failed for story {story_id}")
        return None

    # Compose multi-scene (Phase 4). Drama là video short — burn theo policy.
    burn = config.should_burn_subtitles("short")
    from video.drama_composer import compose_drama_video
    video_path = os.path.join(base_dir, f"video_{video_id}.mp4")
    compose_extra = {}
    bg_report: dict | None = None
    if bg_arm == "clip":
        from processors.drama_bg_queries import scene_contexts, scene_query_sets
        from video.templates import load_template
        template = load_template("drama", "shorts")
        bg_report = {"assigned_arm": bg_arm}
        compose_extra.update(
            scene_queries=scene_query_sets(template["scenes"], rewrite.get("bg_queries")),
            scene_contexts=scene_contexts(template["scenes"], rewrite.get("beats")),
            curate_clips=True,
            bg_report=bg_report,
        )
    if not compose_drama_video(
        audio_path, srt_path if burn else None, video_path,
        thumbnail_prompt=rewrite.get("thumbnail_prompt"),
        lower_third=None,
        dialogue_turns=dialogue if timeline else None,
        dialogue_timeline=timeline,
        **compose_extra,
    ):
        _fail(video_id, f"Composition failed for story {story_id}")
        return None

    update_video_paths(video_id, audio_path=audio_path, subtitle_path=srt_path,
                       video_path=video_path)
    set_video_subtitles_burned(video_id, burn)
    if bg_report is not None:
        from processors.drama_clip_curator import save_report
        bg_report.setdefault("scenes", [])
        save_report(video_path, bg_report)  # best-effort: records what really ran
        logger.info("Video %d clip scenes: %s/%s", video_id,
                    bg_report.get("clip_scenes"), bg_report.get("scenes_total"))

    update_video_status(video_id, "ready")
    if part is None or set(range(1, part[1] + 1)) <= (_done_parts(story_id) or set()):
        update_status(story_id, "produced",
                      produced_at=datetime.now().isoformat(sep=" ", timespec="seconds"))

    # Tự phát hành: YouTube auto theo CADENCE, TikTok gửi Telegram đăng tay
    # (KHÔNG còn nút ✅ chặn). Dispatch lỗi để video kẹt 'ready';
    # _dispatch_stuck_videos() tự thử lại lần chạy render sau.
    from notifier.review_bot import auto_dispatch
    _LAST_DISPATCH_OK[0] = bool(auto_dispatch(video_id))
    if (_LAST_DISPATCH_OK[0] and part is not None and part[0] < part[1]
            and not _part_scheduled(video_id)):
        # auto_dispatch reports success even when no YouTube slot was found.
        _LAST_DISPATCH_OK[0] = False
    if not _LAST_DISPATCH_OK[0]:
        logger.error("Could not auto-dispatch video %d — video stays 'ready'; "
                     "_dispatch_stuck_videos() sẽ tự thử lại ở lần chạy render sau",
                     video_id)

    logger.info("Story %d rendered → video %d (%.0fs audio)", story_id, video_id, duration)
    return video_id


def run_daily(steps: list[str] | None = None, limit: int | None = None) -> dict:
    """Chạy pipeline Drama. `steps` None = đủ 4 bước. Returns summary dict."""
    logger.info("=== Drama pipeline started ===")
    init_db()
    steps = steps or ["collect", "score", "rewrite", "render"]
    summary: dict = {"errors": []}

    skip_collect_score = False
    if "collect" in steps or "score" in steps:
        threshold = config.DRAMA_SCORED_STOCK_MIN
        if threshold > 0:
            try:
                from storage.stories import count_scored_unused
                stock = count_scored_unused("drama")
                if stock >= threshold:
                    skip_collect_score = True
                    logger.info(
                        "Bỏ qua collect+score: kho truyện gốc đã chấm điểm "
                        "chưa dùng=%d >= ngưỡng %d", stock, threshold)
                    summary["collect_score_skipped"] = {
                        "reason": "du kho truyen goc da cham diem",
                        "scored_unused": stock,
                        "threshold": threshold,
                    }
            except Exception as e:
                logger.warning("Không đếm được kho truyện đã chấm điểm "
                               "(chạy collect+score như thường): %s", e)

    # Arctic Shift đang được ghi nhận là hỏng → thử lại đúng 1 request mỗi ngày,
    # kể cả ngày bỏ qua bước thu thập, để biết ngay khi nguồn sống lại.
    arctic_down = False
    if "collect" in steps:
        try:
            from collectors.arctic_drama_collector import check_recovery
            state = check_recovery()
            arctic_down = state == "down"
            if state == "recovered":
                summary["arctic_note"] = ("✅ Arctic Shift đã hoạt động lại: "
                                          "tự dùng lại nguồn truyện này")
        except Exception as e:
            arctic_down = True
            logger.error("Arctic recovery check failed: %s", e)
            summary["errors"].append(f"arctic_check: {e}")

    if "collect" in steps and not skip_collect_score:
        collected = 0
        # Lemmy (open Reddit-alternative) + Arctic Shift
        # + Google Sheet bridge (external funnel: Make.com RSS / manual paste —
        # off until GSHEET_DRAMA_URL is set). Each source is independent: one
        # failing doesn't sink the others or the rest of the pipeline.
        for name, collector, fn_name in (
            ("lemmy", "collectors.lemmy_drama_collector", "collect_all_lemmy"),
            ("gsheet", "collectors.gsheet_drama_importer", "collect_all_gsheet"),
            ("arctic", "collectors.arctic_drama_collector", "collect_all_arctic"),
        ):
            if name == "arctic" and arctic_down:
                continue
            try:
                mod = __import__(collector, fromlist=["*"])
                collected += getattr(mod, fn_name)()
            except Exception as e:
                # Cả dịch vụ hỏng: báo một lần rồi để check_recovery theo dõi,
                # không lặp lại thành lỗi mỗi sáng.
                if type(e).__name__ == "ArcticOutageError":
                    logger.warning("Collect (arctic) paused: %s", e)
                    summary["arctic_note"] = (
                        "🔌 Arctic Shift đang hỏng: tạm nghỉ nguồn truyện này, "
                        "mỗi sáng tự thử lại và báo khi dùng được")
                    continue
                logger.error("Collect (%s) failed: %s", name, e)
                summary["errors"].append(f"collect[{name}]: {e}")
        # Daily HuggingFace AITA import — the reliable drama source (issue #90).
        # ON by default now: with Reddit off (#78) and Lemmy drama communities
        # near-empty, the 270K-row AITA dump is the only dependable well of real
        # drama, and a drama channel doesn't need "thời sự". Default mode
        # "cursor" walks the static dump forward a fresh slice each day (never
        # re-imports the same rows). Best-effort; deep backfill remains the manual CLI tool.
        if config.HF_DRAMA_DAILY_ENABLED:
            try:
                from collectors.hf_drama_importer import import_daily
                collected += import_daily(limit=config.HF_DAILY_LIMIT)
            except Exception as e:
                # HF is best-effort. When datasets-server is down the importer now
                # falls back to the raw CSV on the Hub (issue #92), so this except
                # only fires when BOTH the API and that CSV fallback are unavailable
                # — a genuinely soft condition the deep-backfill cushion carries, so
                # warn without spamming the daily Telegram summary. Anything else
                # (real bug, 404 misconfig, no CSV in repo) is a hard error to surface.
                soft = False
                try:
                    from collectors.hf_drama_importer import HFDatasetUnavailableError
                    soft = isinstance(e, HFDatasetUnavailableError)
                except Exception:
                    pass
                if soft:
                    logger.warning("Collect (hf) soft-skip: %s", e)
                else:
                    logger.error("Collect (hf) failed: %s", e)
                    summary["errors"].append(f"collect[hf]: {e}")
        summary["collected"] = collected
        # Dọn bản trùng CŨ (nạp trước khi có chốt chặn content_hash — issue
        # #120) ngay sau bước nạp, TRƯỚC khi chấm điểm: story trùng bị loại ở
        # đây thì không tốn một call Haiku nào, cũng không thể lọt tới render
        # rồi đăng lại nội dung đã lên sóng. Chỉ đổi status của bản CHƯA dùng
        # (bản đã 'produced' luôn được giữ), dữ liệu vẫn còn để truy vết.
        try:
            from storage.stories import resolve_duplicates
            report = resolve_duplicates(track="drama", apply=True)
            if report["marked"]:
                logger.info("Đã vô hiệu hoá %d story trùng nội dung: %s",
                            len(report["marked"]),
                            [m["id"] for m in report["marked"]])
            for ids in report["already_produced"]:
                logger.warning("Story trùng đã ĐĂNG nhiều lần, cần xử lý tay: %s", ids)
            summary["duplicates_removed"] = len(report["marked"])
        except Exception as e:
            # Dọn dẹp là việc phụ — không được chặn pipeline sản xuất.
            logger.warning("Dọn story trùng thất bại (non-fatal): %s", e)

    if "score" in steps and not skip_collect_score:
        try:
            from processors.drama_scorer import score_all_pending
            summary["scored"] = score_all_pending()
        except Exception as e:
            logger.error("Score failed: %s", e)
            summary["errors"].append(f"score: {e}")

    def _inventory(key: str) -> None:
        try:
            from storage.stories import count_approved_unused_by_format
            summary[key] = count_approved_unused_by_format("drama")
        except Exception as e:
            logger.error("Inventory (%s) failed: %s", key, e)
            summary["errors"].append(f"{key}: {e}")

    _inventory("inventory_before")
    if "rewrite" in steps:
        try:
            if config_drama.DRAMA_CATEGORY_PLAN_ENABLED:
                from processors.drama_rewriter import rewrite_for_category_stock
                counts = rewrite_for_category_stock()
            else:
                from processors.drama_rewriter import rewrite_for_stock
                counts = rewrite_for_stock()
            summary["rewritten"] = counts["approved"]
            summary["rewrite_needs_review"] = counts["needs_review"]
            summary["rewrite_attempts"] = counts["attempts"]
        except Exception as e:
            logger.error("Rewrite failed: %s", e)
            summary["errors"].append(f"rewrite: {e}")
    _inventory("inventory_after")
    if config_drama.DRAMA_CATEGORY_PLAN_ENABLED:
        try:
            from processors import drama_categories as cats
            from storage.stories import get_by_status as _by_status
            stock = cats.stock_by_category(_by_status("approved", limit=None, track="drama"))
            summary["category_stock"] = {c: stock.get(c, 0)
                                         for c in cats.scheduled_categories()}
        except Exception as e:
            logger.error("Category stock report failed: %s", e)
            summary["errors"].append(f"category_stock: {e}")

    if "render" in steps:
        try:
            summary["rendered"] = render_approved_stories(limit=limit, summary=summary)
        except Exception as e:
            logger.error("Render failed: %s", e)
            summary["errors"].append(f"render: {e}")

    _send_summary_safe(summary)
    logger.info("=== Drama pipeline completed: %s ===", summary)
    return summary


def _send_summary_safe(summary: dict) -> None:
    try:
        from notifier.telegram_bot import send_alert
        lines = [f"🎭 DRAMA PIPELINE — {date.today().strftime('%d/%m/%Y')}"]
        skipped = summary.get("collect_score_skipped")
        if skipped:
            lines.append(
                f"⏭️ Bỏ qua thu thập/chấm điểm: kho đã có "
                f"{skipped['scored_unused']} truyện chấm điểm chưa dùng "
                f"(ngưỡng {skipped['threshold']})")
        if "collected" in summary:
            lines.append(f"📥 Thu thập: {summary['collected']} story mới")
        if summary.get("arctic_note"):
            lines.append(summary["arctic_note"])
        # Chỉ nhắc khi THẬT SỰ có bản trùng bị loại — ngày sạch không thêm dòng
        # rác vào tin sáng (issue #120).
        if summary.get("duplicates_removed"):
            lines.append(f"🧹 Loại {summary['duplicates_removed']} story trùng nội dung")
        if "scored" in summary:
            lines.append(f"🎯 Chấm điểm: {summary['scored']} story")
        if "rewritten" in summary:
            lines.append(f"✍️ Việt hoá hợp lệ: {summary['rewritten']} story")
            if summary.get("rewrite_needs_review"):
                lines.append(f"🔎 Việt hoá cần xem lại: {summary['rewrite_needs_review']} story")
        if summary.get("category_stock"):
            from processors.drama_categories import category_label
            lines.append("📚 Kho kịch bản: " + ", ".join(
                f"{category_label(c)} {n}" for c, n in summary["category_stock"].items()))
        for note in summary.get("category_notes", []):
            lines.append(f"⚠️ {note}")
        if "rendered" in summary:
            n = len(summary["rendered"])
            lines.append(f"🎬 Render: {n} video" +
                         (" (đã gửi duyệt — kiểm tra Telegram)" if n else ""))
        if summary["errors"]:
            lines.append(f"⚠️ Lỗi ({len(summary['errors'])}):")
            lines += [f"  • {e}" for e in summary["errors"][:5]]
        send_alert("\n".join(lines))
    except Exception as e:
        logger.warning("Summary notification failed (non-fatal): %s", e)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Drama track orchestrator (Phase 5)")
    parser.add_argument("--step", choices=["collect", "score", "rewrite", "render"],
                        action="append", dest="steps",
                        help="Chạy riêng 1 bước (lặp lại flag để chạy nhiều bước); "
                             "bỏ trống = chạy đủ pipeline")
    parser.add_argument("--limit", type=int, default=None,
                        help=f"Số video render tối đa (mặc định "
                             f"DRAMA_VIDEOS_PER_RUN={config.DRAMA_VIDEOS_PER_RUN})")
    args = parser.parse_args()
    run_daily(steps=args.steps, limit=args.limit)
