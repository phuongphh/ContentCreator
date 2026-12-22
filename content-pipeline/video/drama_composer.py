from __future__ import annotations

"""
Drama Scene Composer (Phase 4 EPIC #4.2 — Video Composer Multi-track).

Builds a Drama Shorts video: pre-renders each template scene as its own short
segment (background + optional lower-third overlay baked in),
concatenates them into one "scene reel", then feeds that reel as the
background into the EXISTING `video_composer.compose_video()` — reusing its
already-robust audio/subtitle/crop pipeline rather than duplicating it.

Legacy prose scripts may supply optional static lower-third data. Structured
dialogue supplies timed speaker names for the escalation and twist scenes.
"""

import logging
import math
import os
import tempfile
import wave

import sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import config
import config_drama
from video.video_composer import _scale_filter, _run_ffmpeg, compose_video
from video.templates import load_template
from video.templates.drama import DIALOGUE_LOWER_THIRD_SCENES
from video.lower_third import render_lower_third
from video.image_generator import generate_illustration, cached_illustration_variants

logger = logging.getLogger(__name__)

# Plain ffmpeg lavfi sources — no external dependency, always available.
GRADIENT_SPECS = {
    "gradient_warm": ("0xFF6B35", "0xF7C59F"),
    "gradient_cool": ("0x2C3E50", "0x4A6FA5"),
}
SOLID_SPECS = {
    "solid_blue": "0x1B3A5C",
    "solid_brand": "0x0D1B2A",
}
_FALLBACK_BACKGROUND = "solid_blue"

# All scene segments are normalized to one frame rate so the stream-copy
# concat never mixes fps (lavfi sources default to 25, zoompan is told its
# own fps — without this the reel's timestamps would drift between scenes).
_SCENE_FPS = 30
# Ken Burns zoom travel over a scene (1.0 → 1.0+range). Subtle on purpose:
# strong zooms on AI stills read as cheap slideshow.
_ZOOM_RANGE = 0.10
# eq filter params for "illustration_dark" scenes: dim + slightly desaturate
# so the twist scene reads darker and subtitles stay legible on a busy image.
_DARKEN_FILTER = "eq=brightness=-0.18:saturation=0.85"


def _lavfi_source(background: str, width: int, height: int) -> str | None:
    """ffmpeg lavfi source spec (no duration) for a symbolic background name.

    Returns None if `background` isn't a known lavfi spec — caller should
    then treat it as something else (a real file / AI illustration prompt).
    """
    if background in GRADIENT_SPECS:
        c0, c1 = GRADIENT_SPECS[background]
        return f"gradients=s={width}x{height}:c0={c0}:c1={c1}"
    if background in SOLID_SPECS:
        color = SOLID_SPECS[background]
        return f"color=c={color}:s={width}x{height}"
    return None


def build_scene_segment_command(background: str, is_lavfi: bool, duration: float,
                                width: int, height: int, output_path: str,
                                overlay_png: str | None = None,
                                fill: bool = True, motion: bool = False,
                                zoom_in: bool = True,
                                darken: bool = False,
                                timed_overlays: dict[str, list[tuple[float, float]]] | None = None,
                                is_video: bool = False,
                                ) -> list[str]:
    """Build the ffmpeg command for ONE scene segment (pure, unit-testable).

    Args:
        background: an lavfi source spec string (is_lavfi=True) or a real
            file path to loop (is_lavfi=False, e.g. an AI illustration PNG).
        overlay_png: lower-third PNG, composited for the
            full segment duration when given.
        timed_overlays: PNG paths mapped to speaking intervals relative to the scene.
        motion: still-image sources only — animate a slow Ken Burns zoom via
            zoompan instead of holding a frozen frame (issue #103: static
            AI-image scenes read as dead air). Ignored for lavfi sources.
        zoom_in: zoom direction for `motion` (alternate per scene for variety).
        darken: dim + desaturate the background (illustration_dark scenes),
            applied AFTER scaling so the overlay PNG keeps full brightness.
    """
    scale_pad = _scale_filter(width, height, fill)

    if is_lavfi:
        cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", f"{background}:d={duration}"]
        chain = f"{scale_pad},fps={_SCENE_FPS}"
    elif motion:
        # A single still frame in; zoompan synthesizes every output frame, so
        # no -stream_loop is needed. Pre-scaling to 2x the target size keeps
        # the subpixel pan smooth (zoompan at 1:1 visibly jitters).
        frames = max(1, math.ceil(duration * _SCENE_FPS))
        big_w, big_h = width * 2, height * 2
        if zoom_in:
            zexpr = f"1+{_ZOOM_RANGE}*on/{frames}"
        else:
            zexpr = f"1+{_ZOOM_RANGE}-{_ZOOM_RANGE}*on/{frames}"
        cmd = ["ffmpeg", "-y", "-i", background]
        chain = (
            f"scale={big_w}:{big_h}:force_original_aspect_ratio=increase,"
            f"crop={big_w}:{big_h},"
            f"zoompan=z='{zexpr}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
            f":d={frames}:s={width}x{height}:fps={_SCENE_FPS}"
        )
    else:
        cmd = ["ffmpeg", "-y", "-stream_loop", "-1", "-i", background]
        chain = f"{scale_pad},fps={_SCENE_FPS}"

    if darken:
        chain += f",{_DARKEN_FILTER}"

    overlays = list((timed_overlays or {}).items())
    if overlay_png:
        overlays.insert(0, (overlay_png, []))
    if overlays:
        filters = [f"[0:v]{chain}[v0]"]
        for i, (png, intervals) in enumerate(overlays, 1):
            cmd += ["-i", png]
            enable = "+".join(f"gte(t,{start:.6f})*lt(t,{end:.6f})"
                              for start, end in intervals)
            condition = f":enable='{enable}'" if enable else ""
            filters.append(f"[v{i-1}][{i}:v]overlay=shortest=0{condition}[v{i}]")
        cmd += ["-filter_complex", ";".join(filters), "-map", f"[v{len(overlays)}]"]
    else:
        cmd += ["-vf", chain, "-map", "0:v"]

    if is_video:
        cmd += ["-an"]  # never carry the stock clip's own audio
    cmd += [
        "-t", str(duration),
        "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-pix_fmt", "yuv420p",
        output_path,
    ]
    return cmd


def build_scene_concat_command(concat_path: str, output_path: str) -> list[str]:
    """Build the ffmpeg command that concatenates pre-rendered scene segments.

    All segments share the same codec/size/pix_fmt (encoded that way by
    build_scene_segment_command), so a stream copy concat is safe and fast.
    """
    return [
        "ffmpeg", "-y",
        "-f", "concat", "-safe", "0", "-i", concat_path,
        "-c", "copy",
        output_path,
    ]


def _write_scene_concat_playlist(segment_paths: list[str], concat_path: str) -> str:
    lines = [f"file '{p}'" for p in segment_paths]
    with open(concat_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    return concat_path


def build_dialogue_timeline(turn_durations: list[float],
                            gap: float | None = None) -> list[tuple[float, float]]:
    """(start, end) per turn; turns are sequential (no overlap) with a gap."""
    gap = config.DRAMA_DIALOGUE_GAP_SECONDS if gap is None else gap
    timeline, t = [], 0.0
    for d in turn_durations:
        timeline.append((t, t + d))
        t += d + gap
    return timeline


def write_dialogue_srt(turns: list[dict], timeline: list[tuple[float, float]],
                       srt_path: str) -> str | None:
    """Split captions within each turn's actual audio boundaries."""
    from video.subtitle_generator import build_wordcount_entries, write_entries_srt
    if not turns or len(turns) != len(timeline):
        return None
    entries = []
    for turn, (start, end) in zip(turns, timeline):
        entries.extend(
            (start + cue_start, start + cue_end, text)
            for cue_start, cue_end, text in
            build_wordcount_entries(turn["text"], end - start)
        )
    return write_entries_srt(entries, srt_path)


# Speaker slot for narrator passages (hook, reactions, commentary, CTA) in a
# conversation/debate video. Never a character: no lower-third, own voice.
NARRATOR_SPEAKER = "N"


def narrator_voice() -> str:
    """Default narrator voice (always, for conversation and debate)."""
    return (getattr(config, "TTS_VOICE_ID_DRAMA_NARRATOR", "") or "").strip() or "preset_my_duyen"


def _norm_gender(value) -> str | None:
    g = str(value or "").strip().lower()
    if g in ("f", "female", "nu", "nữ", "woman", "girl"):
        return "F"
    if g in ("m", "male", "nam", "man", "boy"):
        return "M"
    return None


def genders_from_turns(turns: list[dict]) -> dict[str, str] | None:
    """speaker -> 'F'/'M' from optional per-turn 'gender'; None if absent."""
    found = {}
    for t in turns or []:
        g = _norm_gender(t.get("gender"))
        if g:
            found.setdefault(str(t["speaker"]).upper(), g)
    return found or None


def resolve_dialogue_voices(genders: dict[str, str] | None) -> dict[str, str]:
    """Resolve {A: voice, B: voice} once so a speaker keeps one voice."""
    genders = genders or {}
    va, vb = config.pick_dialogue_voices([genders.get("A"), genders.get("B")])
    return {"A": va, "B": vb}


def voice_for_speaker(speaker: str, narrative_format: str | None = None,
                      voice_map: dict[str, str] | None = None) -> str | None:
    """Map a speaker slot to a TTS voice id via config voice profile map.

    Narrator slot 'N' always uses the default narrator voice. A pre-resolved
    `voice_map` (gender-based) takes precedence for dialogue speakers; without
    it the legacy maps apply (narrative single-voice unchanged).
    """
    if str(speaker).upper() == NARRATOR_SPEAKER:
        return narrator_voice()
    if voice_map:
        v = (voice_map.get(str(speaker).upper()) or "").strip()
        if v:
            return v
    voices = (config.DRAMA_CONVERSATION_VOICES
              if narrative_format == "conversation"
              else config.DRAMA_DIALOGUE_VOICES)
    voice = voices.get(str(speaker).upper())
    voice = (voice or "").strip()
    return voice or None


def _default_dialogue_synth(text: str, voice_id: str, path: str) -> bool:
    """Real TTS via the existing facade (normalized text, drama speed)."""
    from video.tts_client import text_to_speech
    from video.text_preprocessor import preprocess_for_tts
    _, speed = config.tts_profile_for_track("drama")
    return bool(text_to_speech(preprocess_for_tts(text), path,
                               voice_id=voice_id, speed=speed,
                               allow_fallback=False))


def validate_dialogue_voices(turns: list[dict],
                             narrative_format: str | None = None,
                             voice_map: dict[str, str] | None = None,
                             allow_shared_voice: bool = False) -> list[str]:
    """Issues: unknown speaker, blank voice, not exactly 2 distinct voices.

    Narrator turns (speaker 'N', added by main_drama.build_narration for the
    hook/reactions/commentary) are not characters: they don't count toward
    the two speakers, the distinct-voice rule or the alternation rule.
    `allow_shared_voice` lets two same-gender speakers reuse the default voice
    when that gender's extra-voice list is empty (issue #184: config gaps
    must never block a render).
    """
    issues = []
    speakers = []
    for t in turns:
        s = str(t["speaker"]).upper()
        if voice_for_speaker(s, narrative_format, voice_map) is None:
            issues.append(f"no voice configured for speaker {s}")
        if s != NARRATOR_SPEAKER and s not in speakers:
            speakers.append(s)
    if len(speakers) != 2:
        issues.append(f"dialogue needs exactly 2 speakers, got {len(speakers)}")
    voices = {voice_for_speaker(s, narrative_format, voice_map) for s in speakers}
    if len(voices) < len(speakers) and not allow_shared_voice:
        issues.append("speakers must use distinct voices")
    character_turns = [t for t in turns
                       if str(t["speaker"]).upper() != NARRATOR_SPEAKER]
    for a, b in zip(character_turns, character_turns[1:]):
        if a["speaker"] == b["speaker"]:
            issues.append("dialogue speakers must alternate")
            break
    return issues


def synthesize_dialogue(turns: list[dict], output_path: str,
                        synth=None, narrative_format: str | None = None,
                        genders: dict[str, str] | None = None
                        ) -> tuple[list[tuple[float, float]], str] | None:
    """Synthesize each turn with its speaker voice and stitch with silences.

    Returns (timeline, output_path) or None if any turn fails (caller must
    log + move story to needs_review, never render a video missing speech).
    `synth(text, voice_id, path) -> bool` is injectable.
    """
    voice_map = None
    allow_shared = False
    if narrative_format in config.DRAMA_DIALOGUE_FORMATS:
        g = genders if genders is not None else genders_from_turns(turns)
        if g:
            voice_map = resolve_dialogue_voices(g)
            # Same gender + empty extra list -> default voice reused on
            # purpose (issue #184); only that case may share one voice.
            allow_shared = (g.get("A") is not None and g.get("A") == g.get("B")
                            and voice_map["A"] == voice_map["B"])
            if allow_shared:
                logger.warning("Both speakers are %s and no extra voice is "
                               "configured — reusing %s for both", g["A"],
                               voice_map["A"])
    issues = validate_dialogue_voices(turns, narrative_format, voice_map,
                                      allow_shared_voice=allow_shared)
    if issues:
        logger.error("Invalid dialogue voices: %s", issues)
        return None
    if synth is None:
        synth = _default_dialogue_synth
    with tempfile.TemporaryDirectory() as tmp:
        paths, durations = [], []
        for i, turn in enumerate(turns):
            voice = voice_for_speaker(turn["speaker"], narrative_format, voice_map)
            p = os.path.join(tmp, f"turn_{i}.mp3")
            try:
                ok = synth(turn["text"], voice, p)
            except Exception as e:  # noqa: BLE001
                logger.error("TTS error on turn %d: %s", i, e)
                ok = False
            if not ok:
                logger.error("TTS failed for dialogue turn %d (speaker %s)",
                             i, turn["speaker"])
                return None
            # MP3 container duration can include encoder padding. Measure the
            # same decoded samples that will actually be used in the concat.
            pcm = os.path.join(tmp, f"turn_{i}.wav")
            if not _run_ffmpeg(["ffmpeg", "-y", "-i", p, "-vn", "-ar", "24000",
                                "-ac", "1", "-c:a", "pcm_s16le", pcm], pcm):
                return None
            with wave.open(pcm, "rb") as audio:
                duration = audio.getnframes() / audio.getframerate()
            if duration <= 0:
                logger.error("Empty audio for dialogue turn %d", i)
                return None
            paths.append(pcm)
            durations.append(duration)
        gap = config.DRAMA_DIALOGUE_GAP_SECONDS
        timeline = build_dialogue_timeline(durations, gap)
        cmd = ["ffmpeg", "-y"]
        for p in paths:
            cmd += ["-i", p]
        parts = []
        last = len(paths) - 1
        for i in range(len(paths)):
            if i < last and gap > 0:
                parts.append(f"[{i}:a]apad=pad_dur={gap}[a{i}]")
            else:
                parts.append(f"[{i}:a]anull[a{i}]")
        concat_in = "".join(f"[a{i}]" for i in range(len(paths)))
        fc = ";".join(parts) + f";{concat_in}concat=n={len(paths)}:v=0:a=1[out]"
        cmd += ["-filter_complex", fc, "-map", "[out]", output_path]
        if _run_ffmpeg(cmd, output_path) is None:
            return None
    return timeline, output_path


def scaled_scene_durations(template: dict, total_duration: float) -> list[float]:
    """Scale each scene's template duration proportionally to sum to `total_duration`.

    Real narration length varies per story; the template's per-scene
    durations are a relative-weight guideline, not a hard cut.
    """
    scenes = template["scenes"]
    target_total = template.get("duration_target") or sum(s["duration"] for s in scenes)
    if target_total <= 0:
        target_total = len(scenes)
    scale = total_duration / target_total
    return [max(0.1, s["duration"] * scale) for s in scenes]


def _pexels_photos(prompt: str, state: dict) -> list[str]:
    """Stock-photo fallback pool so every drama scene stays an IMAGE (owner request).

    Order: photos matching the story's own thumbnail_prompt (on-topic), then a
    generic dramatic-mood query. Both are cache-first inside get_photos, so a
    story costs at most one search + a few downloads once. The result list is
    memoized in `state` for the rest of the reel run (one lookup per video,
    not per scene); a total miss is memoized too so later scenes skip straight
    to their color fallback.
    """
    if not config.DRAMA_PHOTO_FALLBACK_ENABLED:
        return []
    if "photos" not in state:
        from video.pexels_downloader import get_photos
        photos = get_photos(prompt[:80], count=config.DRAMA_ILLUSTRATION_VARIANTS,
                            orientation="portrait")
        if not photos and config.DRAMA_PHOTO_GENERIC_QUERY:
            photos = get_photos(config.DRAMA_PHOTO_GENERIC_QUERY,
                                count=config.DRAMA_ILLUSTRATION_VARIANTS,
                                orientation="portrait")
        state["photos"] = photos
    return state["photos"]


def _resolve_scene_background(scene: dict, width: int, height: int, index: int,
                              thumbnail_prompt: str | None,
                              gen_state: dict | None = None) -> tuple[str, bool]:
    """Resolve a scene's symbolic `background` key to an ffmpeg input source.

    Returns (source, is_lavfi). Resolution order for illustration scenes
    (issue #103 — a Replicate failure used to drop a scene straight to a
    solid color even when the same story had illustrations sitting in cache;
    issue #105 — that cache-reuse tier pinned EVERY scene to the same single
    file, because the thumbnail's variant 0 always exists, `preferred_index %
    1 == 0` for any index, and the Pexels tier below it never got a turn):

    1. generate_illustration() for variant (index % DRAMA_ILLUSTRATION_VARIANTS)
       — a cache hit is free; a live API call otherwise. After the FIRST live
       failure in this reel run (`gen_state`), later scenes skip the API
       entirely: each failed attempt can burn up to the Replicate poll
       timeout, and one hard failure (revoked token, rate limit) predicts the
       next five.
    2. A cached variant of this story's prompt NOT yet used by an earlier
       scene of this run (zero cost) — `gen_state["used_images"]` is the
       per-run dedupe that keeps six scenes from sharing one image.
    3. A Pexels stock photo (prompt-matched, then generic dramatic-mood) not
       yet used this run — every scene stays an IMAGE even when Replicate is
       down (owner request 07/2026).
    4. Only when every available image has been used: rotate over the whole
       image pool (variant-indexed) so repeats spread across DIFFERENT images
       instead of pinning to one file — repeating an image beats a color slab
       (owner request), but video 142's six-identical-scenes must not recur
       whenever more than one image exists.
    5. The scene's declarative `fallback` lavfi key (its designed color
       mood), then _FALLBACK_BACKGROUND as the absolute last resort.
    """
    background_key = scene["background"]
    state = gen_state if gen_state is not None else {}

    lavfi = _lavfi_source(background_key, width, height)
    if lavfi is not None:
        return lavfi, True

    if background_key in ("illustration", "illustration_dark") and thumbnail_prompt:
        variant = index % config.DRAMA_ILLUSTRATION_VARIANTS
        used = state.setdefault("used_images", set())
        if not state.get("generation_failed"):
            illustration = generate_illustration(thumbnail_prompt, index=variant)
            if illustration is not None:
                # Tracked so the fallback tiers below never hand a later
                # scene the image this scene just used (issue #105).
                used.add(illustration)
                return illustration, False
            state["generation_failed"] = True
            logger.warning(
                "Illustration generation failed (scene %d) — remaining scenes "
                "will reuse cached illustrations, stock photos or color "
                "fallbacks this run", index,
            )
        if "cached_pool" not in state:
            state["cached_pool"] = cached_illustration_variants(thumbnail_prompt)
        cached_pool = state["cached_pool"]
        choice = next((p for p in cached_pool if p not in used), None)
        label = "cached illustration"
        if choice is None:
            photos = _pexels_photos(thumbnail_prompt, state)
            choice = next((p for p in photos if p not in used), None)
            label = "Pexels photo fallback"
            if choice is None:
                pool = cached_pool + photos
                if pool:
                    choice = pool[variant % len(pool)]
                    label = "reused image (variety exhausted)"
        if choice is not None:
            used.add(choice)
            logger.info("Scene %d: using %s %s", index, label,
                        os.path.basename(choice))
            return choice, False
        logger.info("No AI illustration available for scene %d — using fallback background", index)

    # Unresolvable symbolic background (e.g. "screen_record" outside the AI
    # track, or illustration unavailable) — the scene's declared fallback
    # color first, then the safe always-available default.
    fallback = _lavfi_source(scene.get("fallback", ""), width, height)
    if fallback is not None:
        return fallback, True
    return _lavfi_source(_FALLBACK_BACKGROUND, width, height), True


def _scene_speaker_intervals(turns, timeline, scene_start, scene_end):
    """Group clipped scene-relative speaking intervals by display name."""
    intervals = {}
    for turn, (start, end) in zip(turns, timeline):
        if str(turn.get("speaker", "")).upper() == NARRATOR_SPEAKER:
            continue  # narrator is not an on-screen character
        start, end = max(start, scene_start), min(end, scene_end)
        if start < end:
            intervals.setdefault(turn["display_name"], []).append(
                (start - scene_start, end - scene_start))
    return intervals


# A clip shorter than its scene is looped only when at least this long (a
# sub-2s clip looping many times reads as a glitch); shorter -> photo fallback.
_MIN_LOOPABLE_CLIP_SECONDS = 2.0


def _clip_is_usable(clip_seconds: float, scene_seconds: float) -> bool:
    """True if the clip covers the scene by trimming or by a safe loop."""
    if clip_seconds <= 0:
        return False
    return clip_seconds >= scene_seconds or clip_seconds >= _MIN_LOOPABLE_CLIP_SECONDS


def _try_clip_segment(query, duration, width, height, seg_path, overlay_png,
                      timed_overlays, fill, clip_ctx) -> bool:
    """Render this scene from a stock clip. False = use the photo path instead.

    Never raises: any failure (budget spent, no match, provider rejection,
    download error, unusable/short media, ffmpeg error) just returns False.
    """
    if not query:
        return False
    remaining = clip_ctx["state"]["remaining"]
    if remaining() <= 0:
        logger.info("Clip time budget spent — scene uses photo")
        return False
    try:
        clip = clip_ctx["finder"](query, clip_ctx["used_ids"], clip_ctx["state"])
        if not clip:
            return False
        if remaining() <= 0:
            logger.info("Clip time budget spent after lookup — scene uses photo")
            return False
        if not _clip_is_usable(clip_ctx["probe"](clip), duration):
            logger.warning("Clip %s too short to cover scene — photo fallback",
                           os.path.basename(clip))
            return False
        left = remaining()
        if left <= 0:
            logger.info("Clip time budget spent before render — scene uses photo")
            return False
        cmd = build_scene_segment_command(
            clip, False, duration, width, height, seg_path,
            overlay_png=overlay_png, fill=fill, darken=True,
            timed_overlays=timed_overlays, is_video=True)
        return _run_ffmpeg(cmd, seg_path, timeout=left) is not None
    except Exception as e:  # noqa: BLE001
        logger.warning("Clip scene failed (%s) — photo fallback", e)
        return False


def build_clip_montage_command(pieces: list[tuple[str, float]], width: int, height: int,
                               output_path: str) -> list[str]:
    """ffmpeg command joining several different clips (path, seconds) into one
    silent, frame-filling video used as a long scene's background."""
    cmd = ["ffmpeg", "-y"]
    chains = []
    for k, (path, seconds) in enumerate(pieces):
        cmd += ["-i", path]
        chains.append(
            f"[{k}:v]trim=duration={seconds:.3f},setpts=PTS-STARTPTS,"
            f"scale={width}:{height}:force_original_aspect_ratio=increase,"
            f"crop={width}:{height},setsar=1,fps={_SCENE_FPS}[v{k}]")
    joined = "".join(f"[v{k}]" for k in range(len(pieces)))
    chains.append(f"{joined}concat=n={len(pieces)}:v=1:a=0[vout]")
    cmd += ["-filter_complex", ";".join(chains), "-map", "[vout]", "-an",
            "-c:v", "libx264", "-preset", "medium", "-crf", "23",
            "-pix_fmt", "yuv420p", output_path]
    return cmd


def _as_phrase_list(value) -> list[str]:
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [v for v in value if isinstance(v, str) and v.strip()]
    return []


def _try_curated_segment(index, scene_type, queries, context, duration, width, height,
                         seg_path, overlay_png, timed_overlays, fill, clip_ctx) -> bool:
    """Curated clip(s) for one scene; fills the report entry. False = photo path."""
    entry = {"scene": index, "type": scene_type, "source": "photo",
             "queries": list(queries), "clips": [], "reason": ""}
    clip_ctx["report"]["scenes"].append(entry)
    remaining = clip_ctx["state"]["remaining"]
    try:
        if not queries:
            entry["reason"] = "no search phrase"
            return False
        outcome = clip_ctx["curator"].curate_scene(queries, context, duration)
        picks = outcome["clips"]
        entry["reason"] = outcome["reason"]
        if not picks:
            return False
        left = remaining()
        if left <= 0:
            entry["reason"] = "time budget spent before render"
            return False
        source = picks[0]["path"]
        if len(picks) > 1:
            pieces, need = [], duration
            for p in picks:
                if need <= 0:
                    break
                seconds = min(p["duration"], need)
                pieces.append((p["path"], seconds))
                need -= seconds
            source = os.path.join(os.path.dirname(seg_path), f"montage_{index}.mp4")
            if _run_ffmpeg(build_clip_montage_command(pieces, width, height, source),
                           source, timeout=left) is None:
                entry["reason"] = "montage render failed"
                return False
            left = remaining()
            if left <= 0:
                entry["reason"] = "time budget spent before render"
                return False
        cmd = build_scene_segment_command(
            source, False, duration, width, height, seg_path,
            overlay_png=overlay_png, fill=fill, darken=True,
            timed_overlays=timed_overlays, is_video=True)
        if _run_ffmpeg(cmd, seg_path, timeout=left) is None:
            entry["reason"] = "clip render failed"
            return False
        entry["source"] = "clip"
        entry["clips"] = [{"id": p["id"], "score": p["score"], "reason": p["reason"]}
                          for p in picks]
        return True
    except Exception as e:  # noqa: BLE001
        logger.warning("Curated clip scene failed (%s) — photo fallback", e)
        entry["reason"] = f"error: {type(e).__name__}"
        return False


def build_drama_scene_reel(
    template: dict,
    total_duration: float,
    width: int,
    height: int,
    tmpdir: str,
    thumbnail_prompt: str | None = None,
    lower_third: dict | None = None,
    fill: bool = True,
    dialogue_turns: list[dict] | None = None,
    dialogue_timeline: list[tuple[float, float]] | None = None,
    scene_queries: list[str | None] | None = None,
    clip_finder=None,
    clock=None,
    probe_duration=None,
    scene_contexts: list[str] | None = None,
    curate_clips: bool = False,
    curator=None,
    report: dict | None = None,
) -> str | None:
    """Render every scene as its own segment and concat them into one reel.

    `scene_queries` (one phrase or None per scene) switches on the clip
    background experiment: each scene tries a stock clip for its own phrase and
    falls back to the normal photo path on any failure. None = unchanged.

    With `curate_clips` (or an injected `curator`) each scene instead gets 0-3
    phrases, candidates are scored from stills against `scene_contexts[i]`, and
    2-3 different passing clips can cover a long scene. `report` (a dict) is
    filled with per-scene outcomes and the real clip-scene count.

    Returns the reel's path, or None on failure.
    """
    clip_ctx = None
    if scene_queries is not None:
        import time as _time
        if clip_finder is None:
            from video.pexels_downloader import find_scene_clip as clip_finder
        if probe_duration is None:
            from video.pexels_downloader import get_video_duration as probe_duration
        clock = clock or _time.monotonic
        start = clock()
        budget = config_drama.DRAMA_BG_VIDEO_TIME_BUDGET_SECONDS
        clip_ctx = {
            "finder": clip_finder, "probe": probe_duration, "clock": clock,
            "used_ids": set(),
            # `remaining` is the one shared deadline: lookup, download, probe
            # and render all stop or fall back once it reaches zero.
            "state": {"downloads": 0,
                      "max_downloads": config_drama.DRAMA_BG_VIDEO_MAX_DOWNLOADS,
                      "remaining": lambda: budget - (clock() - start)},
        }
        if curate_clips or curator is not None:
            if report is None:
                report = {}
            report.setdefault("scenes", [])
            if curator is None:
                from processors.drama_clip_curator import ClipCurator
                curator = ClipCurator(clip_ctx["state"], probe=probe_duration)
            clip_ctx["curator"] = curator
            clip_ctx["report"] = report
    if dialogue_turns and len(dialogue_turns) != len(dialogue_timeline or []):
        logger.error("Dialogue turns and audio timeline are inconsistent")
        return None
    scenes = template["scenes"]
    durations = scaled_scene_durations(template, total_duration)

    # Shared across this run's scenes: after one live Replicate failure the
    # remaining scenes go straight to cache/photo reuse instead of re-hitting
    # the API, and images already given to a scene aren't handed out again
    # while an unused one exists (see _resolve_scene_background).
    gen_state: dict = {}

    segment_paths = []
    scene_t = 0.0
    for i, (scene, duration) in enumerate(zip(scenes, durations)):
        s_start, scene_t = scene_t, scene_t + duration
        overlay_png = None
        timed_overlays = {}
        if dialogue_turns:
            if scene["type"] in DIALOGUE_LOWER_THIRD_SCENES:
                intervals = _scene_speaker_intervals(
                    dialogue_turns, dialogue_timeline, s_start, scene_t)
                for j, (name, ranges) in enumerate(intervals.items()):
                    png = render_lower_third(name, "", width, height,
                                            os.path.join(tmpdir, f"overlay_{i}_{j}.png"))
                    if not png:
                        return None
                    timed_overlays[png] = ranges
        elif scene.get("lower_third") and lower_third and lower_third.get("name"):
            overlay_png = render_lower_third(
                lower_third["name"], lower_third.get("role", ""),
                width, height, os.path.join(tmpdir, f"overlay_{i}.png"),
            )
        if clip_ctx is not None:
            query = scene_queries[i] if i < len(scene_queries) else None
            clip_seg = os.path.join(tmpdir, f"scene_{i}.mp4")
            if "curator" in clip_ctx:
                context = (scene_contexts[i] if scene_contexts and i < len(scene_contexts)
                           else "")
                if _try_curated_segment(i, scene["type"], _as_phrase_list(query),
                                        context or "", duration, width, height,
                                        clip_seg, overlay_png, timed_overlays, fill,
                                        clip_ctx):
                    segment_paths.append(clip_seg)
                    continue
            elif _try_clip_segment(query, duration, width, height, clip_seg,
                                 overlay_png, timed_overlays, fill, clip_ctx):
                segment_paths.append(clip_seg)
                continue
        source, is_lavfi = _resolve_scene_background(scene, width, height, i,
                                                     thumbnail_prompt, gen_state)
        darken = (not is_lavfi) and scene["background"] == "illustration_dark"
        motion = (not is_lavfi) and config.DRAMA_SCENE_MOTION

        seg_path = os.path.join(tmpdir, f"scene_{i}.mp4")
        cmd = build_scene_segment_command(source, is_lavfi, duration, width, height,
                                          seg_path, overlay_png=overlay_png, fill=fill,
                                          motion=motion, zoom_in=(i % 2 == 0),
                                          darken=darken, timed_overlays=timed_overlays)
        rendered = _run_ffmpeg(cmd, seg_path)
        if rendered is None and motion:
            # Ken Burns is a nice-to-have — a zoompan hiccup (odd ffmpeg build,
            # unusual image) must not cost the whole video. Retry static.
            logger.warning("Scene %d motion render failed — retrying static", i)
            cmd = build_scene_segment_command(source, is_lavfi, duration, width,
                                              height, seg_path,
                                              overlay_png=overlay_png, fill=fill,
                                              darken=darken, timed_overlays=timed_overlays)
            rendered = _run_ffmpeg(cmd, seg_path)
        if rendered is None:
            logger.error("Failed to render scene %d (%s) — aborting scene reel",
                         i, scene["type"])
            return None
        segment_paths.append(seg_path)

    if clip_ctx is not None and "report" in clip_ctx:
        from processors.drama_clip_curator import summarize_report
        rep = summarize_report(clip_ctx["report"])
        rep["scoring_cost_usd"] = round(clip_ctx["curator"].spent, 6)
        rep["scoring_calls"] = clip_ctx["curator"].calls
        logger.info("Clip scenes: %d/%d (scoring $%.4f)", rep["clip_scenes"],
                    rep["scenes_total"], rep["scoring_cost_usd"])

    concat_path = os.path.join(tmpdir, "scenes.concat")
    _write_scene_concat_playlist(segment_paths, concat_path)
    reel_path = os.path.join(tmpdir, "scene_reel.mp4")
    if _run_ffmpeg(build_scene_concat_command(concat_path, reel_path), reel_path) is None:
        logger.error("Failed to concatenate scene reel")
        return None
    return reel_path


def compose_drama_video(
    audio_path: str,
    subtitle_path: str | None,
    output_path: str,
    thumbnail_prompt: str | None = None,
    lower_third: dict | None = None,
    video_format: str = "shorts",
    dialogue_turns: list[dict] | None = None,
    dialogue_timeline: list[tuple[float, float]] | None = None,
    scene_queries: list[str | None] | None = None,
    scene_contexts: list[str] | None = None,
    curate_clips: bool = False,
    bg_report: dict | None = None,
) -> str | None:
    """Compose a full Drama video: multi-scene reel + audio + subtitles.

    Falls back to the plain single-background compose (video_composer's
    existing behaviour, no scene reel) if the reel fails to render, so a
    Drama render never produces nothing at all.
    """
    from video.tts_client import get_audio_duration

    if not os.path.exists(audio_path):
        logger.error("Audio file not found: %s", audio_path)
        return None
    audio_duration = get_audio_duration(audio_path)
    if audio_duration <= 0:
        logger.error("Could not determine audio duration")
        return None

    template = load_template("drama", video_format)
    width, height = (1080, 1920) if template["format"] == "9:16" else (1920, 1080)

    with tempfile.TemporaryDirectory() as tmpdir:
        if config.ENABLE_BGM:
            from video.audio_mixer import mix_background_music, pick_music
            music_path = pick_music(config.DRAMA_MUSIC_DIR, preferred_name=template.get("music_track"))
            if music_path:
                # .m4a: the mixer encodes AAC, which an .mp3 muxer rejects.
                mixed_path = os.path.join(tmpdir, "audio_bgm.m4a")
                audio_path = mix_background_music(audio_path, mixed_path, music_path=music_path)

        reel_kwargs = {}
        if scene_queries is not None:
            reel_kwargs["scene_queries"] = scene_queries
            if curate_clips:
                reel_kwargs.update(curate_clips=True, scene_contexts=scene_contexts,
                                   report=bg_report)
        reel = build_drama_scene_reel(
            template, audio_duration, width, height, tmpdir,
            thumbnail_prompt=thumbnail_prompt, lower_third=lower_third,
            fill=True, dialogue_turns=dialogue_turns,
            dialogue_timeline=dialogue_timeline, **reel_kwargs,
        )
        if reel is None:
            if bg_report is not None:  # no scene reel shipped: nothing was a clip scene
                bg_report["scenes"] = []
                bg_report["reel_failed"] = True
            if dialogue_turns:
                return None  # A plain reel would omit required speaker labels.
            logger.warning("Scene reel failed — falling back to plain background compose")
            return compose_video(audio_path, subtitle_path, output_path, video_type="short")

        return compose_video(audio_path, subtitle_path, output_path,
                             video_type="short", bg_video=reel)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("Drama composer ready — call compose_drama_video() with real audio/story data.")
