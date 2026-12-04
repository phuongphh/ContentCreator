"""What a Claude request and its reply look like for the model in use.

Claude 5.x models changed the Messages API in three ways that break code written
for 4.5 (Anthropic migration guides for Haiku 5.5 and Sonnet 5.5):

- Thinking is on by default, so a reply may start with a ``thinking`` block and
  ``message.content[0].text`` raises. Thinking also counts toward ``max_tokens``,
  so a 200-token limit can end before any text. Each call here was sized for a
  model that did not think, so we turn up-front thinking off where the model
  allows it, keeping replies as they were on 4.5.
- The way to turn it off differs per model: Sonnet 5.5 takes
  ``{"type": "between_tools"}`` (``disabled`` returns 400); Haiku 5.5, Sonnet 5
  and Opus 5 take ``{"type": "disabled"}``; Opus 5.5 cannot turn it off.
- A prefilled last assistant turn returns HTTP 400.

The model id comes from .env, so it may also name a 4.5 model: those get the
old request unchanged.
"""

from __future__ import annotations

import re

_ID = re.compile(r"^claude-(haiku|sonnet|opus)-(\d+)(?:-(\d{1,2}))?(?:-|$)")


def _version(model: str):
    """(family, (major, minor)) for a claude-<family>-<major>[-<minor>] id, else None."""
    match = _ID.match(model or "")
    if not match:
        return None
    return match.group(1), (int(match.group(2)), int(match.group(3) or 0))


def _thinking_off(model: str):
    parsed = _version(model)
    if parsed is None:
        return None
    family, version = parsed
    if version < (5, 0):
        return None  # thinking is off unless asked for
    if family == "sonnet" and version >= (5, 5):
        return {"type": "between_tools"}
    if version == (5, 0) or (family == "haiku" and version == (5, 5)):
        return {"type": "disabled"}
    return None  # Opus 5.5 and later: always adaptive; reply_text still copes


def request_options(model: str) -> dict:
    """Extra keyword arguments for ``client.messages.create`` with this model.

    Sent through ``extra_body`` so it works with any installed SDK version.
    """
    thinking = _thinking_off(model)
    return {"extra_body": {"thinking": thinking}} if thinking else {}


def supports_prefill(model: str) -> bool:
    """Whether the request may end with an assistant turn (only models before 5.x)."""
    parsed = _version(model)
    return parsed is not None and parsed[1] < (5, 0)


def reply_text(message) -> str:
    """The reply's text blocks joined and stripped; '' when there are none.

    Thinking blocks carry no text, so blocks are chosen by type, not position.
    """
    parts = []
    for block in getattr(message, "content", None) or []:
        kind = getattr(block, "type", None)
        if isinstance(kind, str) and kind != "text":
            continue
        text = getattr(block, "text", None)
        if isinstance(text, str):
            parts.append(text)
    return "".join(parts).strip()
