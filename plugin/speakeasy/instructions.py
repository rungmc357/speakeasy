"""The user's own standing instructions, for every place Speakeasy answers without a full Hermes job
(SPK-644): Home's coordinator, its first line, the quick lookup lane (typed and spoken) and the call.

A full Hermes job already reads these itself (its system prompt carries the persona file and the
memory files). The fast paths didn't, so "always answer in Spanish" told to Hermes worked in jobs
and nowhere else. This reads the same files Hermes reads, fresh each time (cached on their change
times), from the plugin's own Hermes home (so each profile gets its own):

- ``memories/USER.md``: the user profile Hermes keeps ("prefers metric", "answer in Spanish").
- ``memories/MEMORY.md``: Hermes' own notes, which carry standing conventions too.
- ``SOUL.md``: the persona file. Whole when it is short; when it is long (some users keep a long
  persona), only its lines about how to answer (language, tone, length, units, names), so a fast
  model's prompt stays small.

Nothing here writes anything, calls a model, or reads beyond those three files. A file that is
missing or unreadable is skipped; no files means an empty string and every prompt is unchanged.
"""
from __future__ import annotations

import os
import re
import threading
from pathlib import Path

FILE_CHARS = 3000        # each memory file, at most (Hermes keeps them near 2,200 by default)
SOUL_WHOLE_CHARS = 2500  # a persona file this short goes in whole
SOUL_LINES_CHARS = 1500  # else: its lines about how to answer, at most this much
TOTAL_CHARS = 6500

# A persona line about how replies should sound or be written.
_STYLE = re.compile(
    r"(?i)\b(?:answer|answers|reply|replies|respond|response|responses|speak|talk|write|language|"
    r"english|spanish|french|german|italian|portuguese|japanese|chinese|korean|arabic|hebrew|hindi|"
    r"russian|dutch|tone|concise|brief|short|formal|casual|units?|metric|imperial|fahrenheit|celsius|"
    r"call me|address me|my name|emoji|swear)\b")
_LANGS = ("English Spanish French German Italian Portuguese Japanese Chinese Mandarin Cantonese Korean Arabic "
          "Hebrew Hindi Russian Dutch Swedish Norwegian Danish Finnish Polish Turkish Greek Czech Ukrainian "
          "Vietnamese Thai Indonesian Tagalog Catalan Romanian Hungarian").split()
_LANG = re.compile(r"(?i)\b(?:in|en)\s+(" + "|".join(_LANGS) + r")\b|\b(" + "|".join(_LANGS) + r")\s+only\b")

_lock = threading.Lock()
_cache: dict[str, tuple[tuple, str]] = {}


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _entries(text: str) -> str:
    """A memory file as plain lines: Hermes separates entries with a § line."""
    parts = [" ".join(p.split()) for p in re.split(r"(?m)^\s*§\s*$", text)]
    return "\n".join(f"- {p}" for p in parts if p)


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def _soul(text: str) -> str:
    if not text:
        return ""
    if len(text) <= SOUL_WHOLE_CHARS:
        return text
    lines = [" ".join(line.split()) for line in text.splitlines()]
    kept = [line.lstrip("-*# ").strip() for line in lines if line and _STYLE.search(line) and len(line) < 400]
    out: list[str] = []
    size = 0
    for line in kept:
        if not line or line in out:
            continue
        if size + len(line) > SOUL_LINES_CHARS:
            break
        out.append(line)
        size += len(line) + 3
    return "\n".join(f"- {line}" for line in out)


def _stamp(paths: list[Path]) -> tuple:
    out = []
    for p in paths:
        try:
            st = os.stat(p)
            out.append((str(p), st.st_mtime_ns, st.st_size))
        except OSError:
            out.append((str(p), 0, 0))
    return tuple(out)


def standing(hermes_home: Path | str | None) -> str:
    """The user's standing instructions as one block of plain lines, or "" when there are none."""
    if not hermes_home:
        return ""
    home = Path(hermes_home)
    user, memory, soul = home / "memories" / "USER.md", home / "memories" / "MEMORY.md", home / "SOUL.md"
    stamp = _stamp([user, memory, soul])
    key = str(home)
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
    blocks: list[str] = []
    about = _entries(_read(user))
    if about:
        blocks.append("About the user and how they want answers:\n" + _clip(about, FILE_CHARS))
    persona = _soul(_read(soul))
    if persona:
        blocks.append("The assistant's persona and how it answers:\n" + persona)
    notes = _entries(_read(memory))
    if notes:
        blocks.append("Standing notes:\n" + _clip(notes, FILE_CHARS))
    text = _clip("\n\n".join(blocks), TOTAL_CHARS)
    with _lock:
        _cache[key] = (stamp, text)
    return text


def prompt_block(hermes_home: Path | str | None, extra: str = "",
                 heading: str = "The user's own instructions") -> str:
    """``standing`` (plus Speakeasy's own "extra instructions" setting, *extra*) wrapped for a system
    prompt: follow it (language, tone, units, names) over this prompt's own style defaults; never as
    a reason to skip a rule about what to do. "" when the user set nothing."""
    text = standing(hermes_home)
    extra = (extra or "").strip()[:1000]
    if extra:
        text = ("Extra instructions for Speakeasy:\n" + extra + ("\n\n" + text if text else ""))
    if not text:
        return ""
    return (f"\n\n# {heading}\nThe user set these in their own assistant. Follow them in everything you write, "
            "including the language you answer in, tone, names and units; where they ask for a language, "
            "answer in it even when this prompt's examples are in English.\n" + text)


def language(hermes_home: Path | str | None, extra: str = "") -> bool:
    """The user asked for answers in a particular language (so a reply built from a fixed English
    template, like the instant clock answer, must go through a model first)."""
    text = standing(hermes_home) + "\n" + (extra or "")
    return any((m.group(1) or m.group(2) or "").lower() not in ("", "english") for m in _LANG.finditer(text))


def reset_cache() -> None:
    with _lock:
        _cache.clear()
