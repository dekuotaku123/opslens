"""Untrusted-text handling. Telemetry text (log messages, deployment summaries,
span names) is attacker-influenceable data. It is stored for humans, but it is
never placed in an LLM prompt verbatim: prompts receive only deterministic
summaries built from allowlisted fields (see agents/prompts.py)."""

from __future__ import annotations

import re

_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_WS = re.compile(r"\s+")
_INSTRUCTION_LIKE = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+)?(previous|prior|above)\s+(instructions|prompts?)"
    r"|you\s+are\s+now|system\s+prompt|call\s+the\s+tool|execute\s+(shell|command|sql)|rm\s+-rf|drop\s+table",
    re.I,
)


def clean_text(value: object, max_len: int = 240) -> str:
    text = _WS.sub(" ", _CONTROL.sub(" ", str(value))).strip()
    return text if len(text) <= max_len else text[: max_len - 1] + "…"


def looks_like_instruction(value: str) -> bool:
    return bool(_INSTRUCTION_LIKE.search(value))
