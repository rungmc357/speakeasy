"""SPK-645: a Home message that clarifies a running job goes into that job (a steer), not a new one.

The coordinator decides first (``message_job`` for a change to an existing job). This module is the
structural check behind it, so a clarification never starts a duplicate job when the model read it as
new work, and an ambiguous one asks which job instead of guessing:

- Only a message shaped like a change ("make it nonstop only", "actually under $200", "skip the
  hotels") is considered, and only when it is one ask with no pictures. Three asks in one message
  stay three jobs (SPK-172).
- The candidates are this profile's running jobs (each profile has its own store, so the profile
  always matches).
- A job matches when the message (or the coordinator's self-contained rewrite of it) shares its
  topic: a subject word of the job's title or live line, which covers a folder or repo named in both.
  A message with no topic of its own ("make it nonstop only") refers to the job the conversation was
  last about, when that job is running; with no such job, to the only running job.
- One match steers it. Two or more ask which one, naming each.
"""
from __future__ import annotations

import re
from typing import Any

MAX_WORDS = 14   # longer messages are new asks, not a quick change to running work
WHICH_S = 600    # an unanswered "which one?" is forgotten after this long

# Words that say "change what's already under way".
_CHANGE = re.compile(
    r"(?ix)^(?:(?:ok(?:ay)?|oh|ah|actually|also|and|but|please|so|wait|hey|hmm|no|nope|sorry)[,.!]?\s+)*"
    r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
    r"(?:make\s+(?:it|that|them|those|this|these)\b|change\s+(?:it|that|them)\b|switch\s+(?:it|that|them)?\b"
    r"|only\b|just\b|instead\b|rather\b|not\b|no\b|without\b|skip\b|exclude\b|drop\b|leave\s+out\b"
    r"|include\b|keep\s+it\b|nonstop\b|direct\b|cheaper\b|shorter\b|longer\b|earlier\b|later\b"
    r"|under\b|below\b|over\b|above\b|less\s+than\b|more\s+than\b|before\b|after\b|on\s+(?:mon|tues|wednes|thurs|fri|satur|sun)day\b"
    r"|use\b|prefer\b|go\s+with\b|let'?s\s+(?:do|go\s+with)\b|i\s+meant\b|i\s+mean\b|i\s+want\s+(?:it|them)\b)")
_PRONOUN = re.compile(r"(?i)\b(?:it|that|them|those|these|this one|that one)\b")
# A verb that starts work of its own: with one of these and no pronoun, it's a new ask.
_NEW_WORK = re.compile(r"(?i)\b(?:find|book|search|look\s+up|check|send|write|draft|buy|order|remind|schedule|"
                       r"call|email|text|plan|make\s+(?:me|a|an)|create|build|research|compare|get\s+me)\b")
_FILLER = re.compile(
    r"(?ix)^(?:(?:ok(?:ay)?|oh|ah|actually|also|and|but|please|so|wait|hey|hmm|no|nope|sorry)[,.!]?\s+)*"
    r"(?:(?:can|could|would)\s+you\s+)?(?:please\s+)?"
    r"(?:make\s+(?:it|that|them|those|this|these)\s+|change\s+(?:it|that|them)\s+to\s+|switch\s+(?:it|that|them)\s+to\s+"
    r"|let'?s\s+(?:do|go\s+with)\s+|go\s+with\s+|i\s+meant\s+|i\s+mean\s+|i\s+want\s+(?:it|them)\s+|keep\s+it\s+)?")
_STOP = {"a", "an", "the", "and", "or", "in", "on", "for", "to", "of", "at", "by", "with", "it", "that", "them",
         "those", "these", "this", "one", "make", "only", "just", "please", "my", "me", "i", "you", "your", "is",
         "are", "be", "find", "finding", "look", "looking", "up", "get", "check", "checking", "some", "any",
         "from", "about", "into", "out", "do", "can", "could", "would", "should", "now", "also", "actually",
         "job", "task", "work", "working", "still", "started", "starting", "let", "lets", "s", "what", "which"}


def is_change(text: str) -> bool:
    """A short message shaped like a change to work already under way."""
    words = re.findall(r"[\w$']+", text or "")
    if not words or len(words) > MAX_WORDS or "?" in (text or "") and not _PRONOUN.search(text or ""):
        return False
    if not _CHANGE.search(text.strip()):
        return False
    return not (_NEW_WORK.search(text) and not _PRONOUN.search(text))


def change_words(text: str, limit: int = 40) -> str:
    """The change itself, for the card: "make it nonstop only" -> "nonstop only"."""
    said = " ".join(str(text or "").split())
    stripped = _FILLER.sub("", said).strip(" .,!;:")
    short = stripped or said.strip(" .,!;:")
    short = re.sub(r"(?i)[,\s]+please$", "", short)
    if len(short) > limit:
        short = short[: limit - 1].rsplit(" ", 1)[0].rstrip(" ,;:") + "\u2026"
    # Only the keyboard's sentence capital is dropped ("Nonstop only" -> "nonstop only"), never a
    # name's ("switch it to Friday").
    first = re.match(r"[A-Za-z]+", short)
    if said.startswith(short[:1]) and said[:len(short)] == short and first and short[1:2].islower() \
            and first.group(0).lower() not in _NAMES:
        short = short[0].lower() + short[1:]
    return short


_NAMES = {"monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "january", "february",
          "march", "april", "may", "june", "july", "august", "september", "october", "november", "december", "i"}


def subject(text: Any) -> set[str]:
    words = set(re.findall(r"[a-z0-9]+", str(text or "").lower())) - _STOP
    # "flights"/"flight" are one topic.
    return {w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words}


def matches(text: str, request: str | None, running: dict[str, dict[str, str]], last_run: str | None,
            recent: set[str] | None = None) -> list[str]:
    """The running jobs this change is about (run ids, best first); empty when none fits. *last_run*
    is the job the conversation was last about; *recent* every job the last few messages touched."""
    if not running:
        return []
    own = subject(text)
    said = own | subject(request)
    hits = [run for run, job in running.items() if said & subject(f"{job.get('title', '')} {job.get('line', '')}")]
    if len(hits) > 1 and own:
        # The user's own words narrow it down further than the rewrite.
        narrowed = [run for run in hits if own & subject(running[run].get("title", ""))]
        hits = narrowed or hits
    if hits:
        return hits
    if not own or _PRONOUN.search(text or ""):
        # No topic of its own ("make it nonstop only"): the only running job, or the one the
        # conversation was about when no other running job came up just before.
        if len(running) == 1:
            return list(running)
        others = (recent or set()) & set(running) - {last_run}
        if last_run in running and not others:
            return [last_run]
        return list(running)
    return []


def which_line(titles: list[str]) -> str:
    named = [t for t in titles if t][:3]
    if len(named) < 2:
        return "Which job should I change?"
    listed = ", ".join(named[:-1]) + (" or " if len(named) == 2 else ", or ") + named[-1]
    return f"Which one should I change: {listed}?"


def pick_from_answer(text: str, candidates: list[str], titles: dict[str, str]) -> str | None:
    """The job a reply to "which one?" names, by its words or by order ("the first one")."""
    low = (text or "").lower()
    for n, word in enumerate(("first", "second", "third")):
        if re.search(rf"\b{word}\b", low) and n < len(candidates):
            return candidates[n]
    own = subject(text)
    hit = [run for run in candidates if own & subject(titles.get(run, ""))]
    return hit[0] if len(hit) == 1 else None
