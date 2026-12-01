"""Read-backs: "read it out to me" about an answer that already exists (SPK-697).

The user hears a short spoken line when a task finishes; the whole answer is stored. "Read it out",
"read me that", "what did it say", "tell me more" are about that stored answer, so the call reads it
from the store straight away instead of starting a new task (which said "on it", ran for minutes and
came back with another short line). New asks that start with "read" ("read my latest email", "read
the news") are not read-backs: they need work.

Pure functions only; calls.py finds the answer and speaks it.
"""
from __future__ import annotations

import re

READ = "read"      # read the stored answer from its start
MORE = "more"      # carry on from where the last read-back stopped ("tell me more", "go on")

MAX_WORDS = 14     # longer requests are new asks with their own subject
PART_CHARS = 1400  # one part said at a time: about 230 words, under two minutes aloud
LOOKBACK_S = 2 * 3600   # a finished answer this recent can be read back on a new call

# What a read-back can be about: the answer itself, never a new thing to fetch ("my email", "the news").
_THING = (r"(?:it|that|this|them|those|these|that\s+one|this\s+one|(?:the\s+|that\s+|your\s+)(?:whole\s+|full\s+|entire\s+)?"
          r"(?:thing|answer|result|results|summary|report|draft|email\s+draft|reply|response|list|plan|notes|"
          r"findings|breakdown|rest|card|write-?up|recap|options|steps|details|itinerary|agenda|outline))")
_TAIL = r"(?:\s+(?:out|back|aloud|out\s+loud))?(?:\s+(?:to|for)\s+me)?(?:\s+(?:again|please|now|then|in\s+full|all|word\s+for\s+word))*"
_LEAD = (r"^(?:(?:ok(?:ay)?|so|and|yeah|yes|hey|um|uh|alright|well|actually|just|please|now|then)[\s,]+)*"
         r"(?:(?:can|could|would|will)\s+you\s+(?:please\s+|just\s+)?|i\s+(?:want|need|'d\s+like)\s+(?:you\s+)?to\s+|"
         r"go\s+ahead\s+and\s+)?")
_END = r"[\s,.!?]*(?:(?:todd|hermes|please|thanks)[\s,.!?]*)*$"

_READ_RE = re.compile(
    _LEAD + r"(?:"
    rf"read\s+(?:me\s+)?{_THING}{_TAIL}"                       # read it out (to me), read me that, read the summary back
    rf"|read\s+(?:it|that|this|them)\s+(?:all\s+)?(?:out|back|aloud|out\s+loud)(?:\s+(?:to|for)\s+me)?"
    rf"|say\s+{_THING}\s+(?:out\s+loud|aloud|again|in\s+full)"  # say that again, say it out loud
    rf"|(?:(?:let\s+me|i\s+(?:want|'d\s+like)\s+to)\s+hear|go\s+(?:through|over))\s+{_THING}{_TAIL}"  # let me hear it
    rf"|walk\s+me\s+through\s+{_THING}"
    rf"|spell\s+{_THING}\s+out"
    rf"|give\s+me\s+the\s+(?:whole|full|entire)\s+(?:thing|answer|list|report|summary|plan|breakdown|rundown)"
    r"|what\s+(?:did|does)\s+(?:it|that|they|the\s+(?:answer|result|report|draft|card|summary|reply|response|list))\s+say"
    r"|what(?:'s|\s+is)\s+(?:it|that)\s+say(?:ing)?"
    r")" + _END, re.I)

# "Tell me more" is about the answer only when it names nothing new ("tell me more about Lisbon" is new work).
_MORE_RE = re.compile(
    _LEAD + r"(?:"
    r"tell\s+me\s+more(?:\s+about\s+(?:it|that|this|them))?"
    r"|(?:say|give\s+me)\s+more(?:\s+(?:about\s+)?(?:it|that|detail|details))?"
    r"|more\s+detail(?:s)?"
    r"|(?:read|say|tell\s+me|give\s+me)\s+(?:me\s+)?the\s+rest(?:\s+of\s+(?:it|that))?"
    r"|what\s+else\s+(?:did|does)\s+(?:it|that)\s+say"
    r"|(?:go\s+on|keep\s+going|carry\s+on|continue|next\s+part|and\s+then|what\s+else)"
    r")" + _END, re.I)
# Bare "go on" / "keep going": the user may mean the task. Only a read-back already under way takes them.
_ONLY_WHILE_READING = re.compile(r"(?i)^[\s,.]*(?:ok(?:ay)?[\s,]+|yeah[\s,]+|yes[\s,]+)?"
                                 r"(?:go\s+on|keep\s+going|carry\s+on|continue|next\s+part|and\s+then|what\s+else)\W*$")


def ask_kind(request: str | None, reading: bool = False) -> str | None:
    """READ, MORE or None for the user's words. ``reading``: a read-back on this call has more left, so
    a bare "go on" / "keep going" continues it (without one, those words are about the work)."""
    text = " ".join(str(request or "").split()).replace("\u2019", "'")
    if not text or len(text.split()) > MAX_WORDS:
        return None
    if _READ_RE.match(text):
        return READ
    if _MORE_RE.match(text):
        if _ONLY_WHILE_READING.match(text) and not reading:
            return None
        return MORE
    return None


def speakable(full: str | None) -> str:
    """The stored answer as something to say: markdown gone, each list item a sentence, and nothing
    that is never said aloud (commands, code, file paths, links, secret-looking lines)."""
    from .text import HOME_PATH_RE, OPAQUE_RE, SENSITIVE_TEXT_RE, URL_RE, looks_like_command
    text = str(full or "").replace("\r\n", "\n")
    command_note = "There's a command for you on screen, ready to copy."
    text = re.sub(r"```.*?(?:```|$)", "\n" + command_note + "\n", text, flags=re.S)
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)                 # pictures
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)              # links keep their words
    out: list[str] = []
    said_command = False
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or re.fullmatch(r"[-*_=|: ]{3,}", line):
            continue
        if line.startswith("|"):                                       # a table row: its cells, in order
            line = ", ".join(c.strip() for c in line.strip("|").split("|") if c.strip())
        if line == command_note or looks_like_command(line.lstrip("$ ")):
            if not said_command:
                out.append(command_note)
                said_command = True
            continue
        if SENSITIVE_TEXT_RE.search(line) or line.startswith(("MEDIA:", "[redacted]")):
            continue
        line = re.sub(r"^#{1,6}\s*", "", line)
        line = re.sub(r"^(?:[-*+\u2022]|\d{1,2}[.)])\s+", "", line)
        line = re.sub(r"`([^`]*)`", lambda m: "" if HOME_PATH_RE.search(m.group(1)) or "/" in m.group(1)
                      else m.group(1), line)
        line = re.sub(r"(\*\*|__|\*|_)(\S(?:.*?\S)?)\1", r"\2", line)
        line = URL_RE.sub("", line)
        line = re.sub(r"(?<![\w/])(?:~|/(?:Users|home|private|var|tmp|opt|etc))/\S*", "", line)
        line = OPAQUE_RE.sub("", line)
        line = re.sub(r"\(\s*\)", "", line)
        line = re.sub(r"\s{2,}", " ", line).strip(" ,;:-")
        if len(re.findall(r"[A-Za-z]{2,}", line)) < 1:
            continue
        if line[-1] not in ".!?:":
            line += "."
        out.append(line)
    return " ".join(out).strip()


def parts(script: str, size: int = PART_CHARS) -> list[str]:
    """``script`` in parts of whole sentences, each under ``size`` characters (one said at a time)."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", script.strip()) if s]
    out: list[str] = []
    for sentence in sentences:
        while len(sentence) > size:   # one huge sentence: cut at the last clause break that fits
            cut = max(sentence.rfind(", ", 0, size), sentence.rfind("; ", 0, size), sentence.rfind(" ", 0, size))
            out.append(sentence[:cut].rstrip(" ,;") + ".")
            sentence = sentence[cut:].lstrip(" ,;")
        if out and len(out[-1]) + 1 + len(sentence) <= size:
            out[-1] += " " + sentence
        else:
            out.append(sentence)
    return out
