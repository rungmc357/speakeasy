"""Home is a chat (SPK-208): one ongoing conversation with a coordinator.

Typing on Home used to start a job for every message, so "yo" became a task card. Now each message
goes to the coordinator first: one model call that sees the recent Home conversation and the jobs on
Home. It answers like a chat model does:

- plain text: chat. The text is the whole answer ("yo", "thanks", a question it can answer from the
  conversation, general knowledge or a job's result). No job, no card.
- a ``start_job`` tool call: real work. A short reply, then a job through the same machinery as
  ``POST /voice/work``; its card appears in the thread right after the reply and updates in place.
- ``message_job``: words for an existing job (steer while it runs, the answer while it asks, a
  follow-up once it finished), through the job's own message route.
- ``cancel_job``: stop a running job.
- ``retry_job``: a stopped job tries again (the words the app's Retry button sends it).
- ``start_job_now``: a job held behind another starts anyway (its card's "Start now anyway").

Tool calls instead of a JSON reply format: real fast models answered questions in prose about half
the time when asked for strict JSON, and prose is the right answer for chat anyway. A legacy JSON
reply (``{"reply", "action", "job", "request"}``) is still understood.

The coordinator is not a Hermes session: it has no real tools and never does work itself, which
keeps it fast. Its model (``route``), first that applies:

1. the user's pick on Home's model chip (``POST /voice/home/model``, kept in Speakeasy's store);
2. ``auxiliary.speakeasy_home`` when the user configured one in Hermes;
3. Auto: the first model in ``COORDINATOR_MODELS`` the user already has connected in Hermes (read
   from Hermes' own model list, never by calling a model);
4. none of those connected: the user's Home work model (the chip's pick, else their Hermes default),
   so a user without a fast model chats on the model they chose; then the Speakeasy routing model.

Home's model chip picks the WORK model (``work`` in ``GET /voice/home/model``, ``{"work_model": id}``
on POST): the model the jobs started from Home run on. Unset, jobs run on Speakeasy's saved job
default (settings ``jobs.model``) when there is one, else the user's Hermes default model. The chip
and the send path read one resolver (``HomeChat.work_route``), so the chip never names a model the
job didn't run on. The coordinator's own model above is a secondary choice in the same menu (``{"model": id}``).
Changing one never changes the other, and neither writes Hermes' default or auxiliary models.

Nothing here writes the user's Hermes config. Live calls keep their own routing; this is only Home's
composer.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import threading
import time
from typing import Any, Callable, TypedDict

from . import host as host_mod
from . import instructions as instructions_mod

logger = logging.getLogger(__name__)

AUX_TASK = "speakeasy_home"
AUX_DISPLAY_NAME = "Speakeasy Home chat"
FALLBACK_TASK = "speakeasy_router"
TIMEOUT_S = 30.0
MAX_TOKENS = 700
HISTORY_TURNS = 20            # past messages the coordinator sees
SHOWN_S = 24 * 3600           # Home shows the last day of chat (after the last Clear)
SHOWN_MAX = 80
MAX_TEXT = 4000
REPLY_CHARS = 1500
RESULT_CHARS = 1600           # a finished job's answer, for "what did it find?"
JOBS = 8
ACTIONS = {"none", "start", "follow_up", "cancel", "quick", "retry", "start_now"}
# A tool that only fits a job in one state: action -> the Home card kind (now.py) it needs, and its
# line when the model wrote none. In another state nothing is done and ``refusal`` says why.
JOB_STATE = {"retry": "stopped", "start_now": "waiting"}
STATE_LINE = {"retry": "Trying {name} again.", "start_now": "Starting {name} now."}
_FINISHED_LINE = "{name} already finished. Want me to run it again?"
_ASKING_LINE = "{name} is waiting on your answer."
# (action, the card kind the job has instead) -> why not. ``jobs()`` adds two kinds of its own:
# "paused" (a dismissed question) and "canceled". A waiting job here is one that can't start early.
REFUSALS = {("retry", "working"): "{name} is still running.",
            ("retry", "new_answer"): _FINISHED_LINE, ("retry", "seen_answer"): _FINISHED_LINE,
            ("start_now", "waiting"): "I can't start {name} early. Open its card to see what it's waiting on.",
            ("start_now", "question"): _ASKING_LINE, ("start_now", "paused"): _ASKING_LINE}
WRONG_STATE = {"retry": "I can only retry a job that stopped.",   # any other kind
               "start_now": "I can only start a job early while it waits on another, and {name} isn't waiting."}
NOT_STARTED = "I couldn't start {name}. It may have already started or finished."
WHICH_JOB = "I couldn't tell which job you mean. Which one?"
STOPPED_TOGETHER = "Those jobs stopped together. Open that card to retry one."
NOT_DONE = "That didn't go through. Ask me once more?"
# What the coordinator is told when it wrote that work is under way with no tool call.
UNKEPT_NOTE = ("(Note from the app, not the user: you wrote that you're doing it, but no tool was called, "
               "so nothing started. Call start_job now, once for each ask that needs work, with the "
               "same short reply.)")
# The same when its reply ended in a retry_job or start_job_now note with no call behind it.
UNKEPT_STATE_NOTE = ("(Note from the app, not the user: you ended your reply with a {tool} note, but no tool "
                     "was called, so nothing happened. Call {tool} now, with the same short reply.)")
NOT_STOPPED = "I couldn't retry {name}. Open its card to see where it stands."
# What the Mac's Retry button sends the job; {what} is the job's request (the user's own words when
# the store kept them, else the request it was given), else its title.
RETRY_WORDS = "That failed. Please try again: {what}"
EXTRA_JOBS = 3                # "two asks in one message are two jobs": at most this many more per message
CHOICE_META = "home_model"    # the coordinator's model pick, a catalog id ("provider/model"); unset = Auto
WORK_META = "home_work_model"  # the Home chip's pick: the model jobs started from Home run on; unset = Hermes' default
WORK_OPTIONS = 6
FAILED_META = "home_model_failed"   # {model id: when it last failed}: listed in Hermes but not answering
FAILED_S = 24 * 3600          # Auto skips a model that failed in real use for this long (never probed)

# Approved coordinator models, best first. Home's coordinator answers chat and decides "reply, start
# a job, message a job"; it needs to be quick, good at plain conversation and reliable with tool
# calls. Each entry is a model family: (the provider slug that must serve it, model-id pattern).
# Geo, 11-12: Auto picks only from a flat subscription the user already has in their Hermes, Codex
# (ChatGPT sign-in) first, then a direct Claude subscription; never a model from an aggregator or a
# metered provider (OpenRouter, Nous portal) "and eat their usage", even when it lists the same model.
# So a family counts only from its own provider (a public tester who never uses Claude saw Home name
# "Claude Sonnet 5.5" because any provider listing a claude-sonnet id used to match). Within a family
# only the NEWEST version counts: an older member is never picked while a newer one is connected.
# With none of these, Home uses the user's own Hermes default (``route``). The Home model chip
# overrides Auto. Measured on the real coordinator prompt (378 calls, invented asks graded against a
# fixed answer key): GPT-6.1 Terra 99% at ~2.0 s, Sonnet 5.5 97-98% at ~1.9 s, Haiku 5.5 93% at
# ~2.0 s. Never the top tier (Opus) and never the small "Luna" tier: Opus is the work model's job,
# and small models misroute follow-ups and corrections. Keep this list short and current.
COORDINATOR_MODELS: list[tuple[str | None, str]] = [
    ("openai-codex", r"(^|/)gpt-\d+(\.\d+)*-terra$"),   # ChatGPT sign-in: the mid tier, 99% on the key
    ("anthropic", r"(^|/)claude-sonnet-\d"),             # direct Claude: most accurate Claude, quick
    ("anthropic", r"(^|/)claude-haiku-\d"),              # direct Claude: quick, dependable tool calls
    ("openai-codex", r"(^|/)gpt-\d+(\.\d+)*-mini$"),    # ChatGPT sign-in without Terra
]
# "Fast replies" offers these leading families (Sonnet, Terra, Haiku), then up to PAID_OPTIONS rows
# from the user's own keyed endpoints, which are there for an explicit pick only.
FAST_FAMILIES = 3
FAST_OPTIONS = 3              # "Fast replies" rows besides Auto (one per connected family of those)
PAID_OPTIONS = 3              # "Fast replies" rows after those, from the user's own keyed endpoints (Venice); never Auto, never a built-in aggregator row
ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# Home never "thinks" in silence (Geo, 11-11: "it said thinking for like almost a minute before it
# said anything back"). Every Home turn shows words within ACK_DEADLINE_S of the message reaching the
# plugin: the coordinator's own reply when it is that quick, else a one-line acknowledgement for this
# ask, written in parallel by the same fast model (ACK_TOKENS, no tools) or, when that is late or
# fails too, derived from the ask without a model (``fallback_ack``). The answer, the job's status
# capsule and its widget follow in the same exchange. Measured on the live plugin (44 Home turns,
# Nov 7-10): the coordinator's reply landed a median 3.8 s after the message (p90 6.2 s, max 23 s),
# so most turns that start work get the acknowledgement; a 2.5 s deadline is inside Geo's "quick"
# and leaves the few one-call answers that come back faster with no line in front of them.
ACK_DEADLINE_S = 2.5
# home-live-fix (F5, build 74 live: 0 of 5 typed turns had words within 2.5 s of the tap). The clock
# starts when the request arrives, and the deadline is split so words land inside it after the
# network and the phone's own drawing: the model's acknowledgement goes up as soon as it is ready
# once the turn is ACK_EARLY_SHARE in without an answer; at ACK_FALLBACK_SHARE the line derived from
# the ask goes up, unless the answer is expected within ANSWER_GRACE_S (then it comes alone).
ACK_EARLY_SHARE = 0.48        # 1.2 s of 2.5
ACK_FALLBACK_SHARE = 0.72     # 1.8 s of 2.5
ANSWER_GRACE_S = 0.5
# ack-context: a conversational turn (small talk, a remark, a quick answer from the conversation)
# posts no line in front of its answer while the answer can still come by CHAT_SHARE of the deadline
# (3 s of 2.5); only then does a beat go up. A filler line before a two-sentence reply reads as
# canned (Geo, 11-16).
CHAT_SHARE = 1.2
DECIDE_EMA = 0.3              # weight of the newest coordinator time in its running estimate
ACK_TOKENS = 40
# Measured from the Mac mini (ack-context, 11-16; invented asks, each racing a coordinator-sized call
# as on a live turn, 72 calls): the acknowledgement call answered by 1.8 s 46% of the time, 2.5 s 67%,
# 3 s 79%; Claude Haiku 5.5 was no quicker than Sonnet 5.5 and two racing calls barely helped (the
# delay is shared). So it stays one call on the coordinator's model, started first on the turn,
# with a small prompt; the fallback line covers the rest.
ACK_TIMEOUT_S = 8.0
# SPK-772 (Geo, 12-09: "still getting 'one sec' and 'on it' too much"; "One sec is the same filler
# with different words"). There is no stock line any more: when the model's acknowledgement isn't
# ready at the fallback mark, Home keeps waiting for it until ACK_WAIT_SHARE of the deadline (4 s of
# 2.5) and then shows no words at all; the turn's Thinking capsule (the user message reads `pending`)
# carries it until the answer or the job's card. Measured (12-09, invented asks, Claude Sonnet 5.5
# racing a coordinator-sized call as on a live turn, 24 calls): median 0.6 s, p90 2.8 s, max 3.7 s,
# all 24 by 4 s; the live log's writer times (Dec 7-9) were 0.7-2.3 s when it finished by 1.8 s.
ACK_WAIT_SHARE = 1.6
INTERRUPTED_S = 3600          # a turn cut off by a restart this recent gets a line saying so
LANE_QUICK = "quick"   # SPK-644: home_messages.lane kind for an answer from the quick lookup lane
LANE_MUSIC = "music"   # SPK-771: a music command done on the speaker (play, pause, skip, volume)
# Go deeper on a quick answer: the full job's ask (the label's question, plus what Home already said).
P_DEEPER = ("{question}\n\n(Home already gave a quick answer from one search: \u201c{answer}\u201d. Go deeper than "
            "that: check it properly with fuller sources and add what a quick answer leaves out; say plainly if it "
            "was wrong.)")
PART_ACK, ANSWER = "ack", "answer"  # home_messages.part: the acknowledgement (above the capsule) / what follows it
# SPK-407: a job Home's chat started says in the thread when it is done ("done": one per run, not part
# of any exchange). It waits DONE_GRACE_S after the job settles: an answer opened or heard on a call by
# then gets no line. While a live call follows the job the voice tells it, so the wait is longer.
PART_DONE = "done"
DONE_GRACE_S = 6.0
DONE_CALL_GRACE_S = 45.0
DONE_STALE_S = 3600           # a line still undelivered this long after it was due (the plugin was down) is dropped
DONE_CHARS = 280
DONE_SENTENCES = 2
# SPK-648: a job that sent no card has nothing to open, so its finish line on Home is its whole answer
# (line breaks kept), up to this many characters. A job with a card keeps the short summary above:
# its full answer is in the card's panel.
DONE_FULL_CHARS = 6000
HISTORY_DONE_CHARS = 600      # a finish line as the coordinator's history sees it
FINISHED = frozenset({"completed", "failed", "interrupted"})   # cancelled: you stopped it, and the reply said so

_SMALL_TALK = re.compile(
    r"(?i)^\W*(?:yo+|hi+|hey+|hello|hiya|sup|what'?s up|good (?:morning|afternoon|evening|night)|"
    r"thanks?(?: you)?|thank you|thx|ty|ok(?:ay)?|cool|nice|great|perfect|got it|lol|haha|bye|"
    r"see you|cheers|👍|🙏)\W*$")


def small_talk(text: str) -> bool:
    return bool(_SMALL_TALK.match(text or ""))


# A chat reply that says work is under way ("Looking for a rain jacket under $100.", "Let me check")
# promises a job; without a tool call it would start nothing.
_CLAIMS_WORK = re.compile(
    r"(?i)(?:^|[.!?,]\s+|\band\s+)(?:"
    r"(?:i'?m\s+|i am\s+|now\s+)?(?:looking (?:for|up|into)|checking|searching|finding|pulling up|fetching|digging into)"
    r"|(?:i'?ll|i will|let me)\s+(?:look|check|search|find|pull up|fetch|dig|take a look|have a look|go look|see what)"
    r"|(?:taking|having) a (?:quick )?look\b|give me a (?:sec|second|minute|moment)\b"
    # The acknowledgements the start line itself suggests ("Looking now.", "Checking now.") promise a
    # job too: seen live, "Looking now." with no tool call left an ask with no job.
    r"|(?:looking|checking|searching|digging in)\s+(?:now|on (?:it|that))\b|looking at (?:it|that|this) now\b"
    r"|on it\b)")


def claims_work(reply: str | None) -> bool:
    return bool(_CLAIMS_WORK.search(reply or ""))


# R2: the line said when a job starts is a warm, natural acknowledgement ("Let me take a look at where the
# release is at."), never the whole ask read back ("On it — finding a rain jacket under $100 in
# waterproof..."). A sentence that repeats the job's request is replaced with one of these lines
# (varied by ask, never the same twice in a row); any other sentence (an answer to another part) stays.
# Geo: Home should feel chatty, not a stream of "Checking." / "On it.".
ACKS = ("Let me take a look.", "Sure, I'll look into that.", "Give me a minute on this one.",
        "Let me dig into that.", "Okay, taking a look now.", "On it, back shortly with what I find.")
ACK = ACKS[0]
# Replies that are only a clipped stock acknowledgement: Home never posts one of these alone.
_CLIPPED = re.compile(r"(?i)^\W*(?:on it|checking(?: now| on it)?|looking(?: now| into it)?|got it|ok(?:ay)?"
                      r"|will do|sure|starting(?: task| now)?)\W*$")


def held_line(after: Any) -> str:
    """What Home's coordinator adds when the job it started waits behind another one."""
    from .home_words import short_title
    name = " ".join(str(after or "").split()).strip(" .\u201c\u201d\"")
    name = (short_title(name) or name) if name else ""
    if not name:
        return "I'll start that as soon as the other job wraps up."
    words = name.split()
    if re.match(r"(?i)(?:fix|find|make|build|add|update|write|draft|check|research|look|compare|plan|book|order|"
                r"search|get|send|refactor|clean|move|rename|remove|delete|create|set|run|ship|review|read|"
                r"summari[sz]e|edit|change|test|try|install|buy|call|email|reply)\b", words[0]):
        return f"I'll start that as soon as \u201c{name}\u201d wraps up."   # a job named by what it does
    if len(words[0]) > 1 and words[0][1:].islower():   # "Paint search" -> "the paint search"; keeps "iOS", "NASA"
        name = name[0].lower() + name[1:]
    return f"I'll start that as soon as the {name} wraps up."


def pick_ack(asked: str = "", avoid: str | None = None) -> str:
    """A natural acknowledgement chosen by the ask (stable for one ask), never *avoid* (the last line)."""
    i = sum(map(ord, asked or "")) % len(ACKS)
    for k in range(len(ACKS)):
        line = ACKS[(i + k) % len(ACKS)]
        if line != avoid:
            return line
    return ACKS[0]


def clipped(reply: str | None) -> bool:
    """True for a reply that is only a stock word or two ("On it.", "Checking.")."""
    return bool(_CLIPPED.match(reply or ""))


_ACK_STOP = {"the", "and", "for", "with", "from", "that", "this", "your", "you", "find", "finding", "look", "looking",
             "check", "checking", "search", "searching", "get", "getting", "some", "any", "now", "under", "about",
             "into", "out", "let", "me", "will", "i'm", "it's", "on", "it", "what", "which", "good", "best"}


def _ack_words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9$]+", (text or "").lower().replace("'s", ""))
            if (len(w) > 2 or w.isdigit()) and w not in _ACK_STOP}


def parrots(sentence: str, asked: str) -> bool:
    """True when *sentence* reads the ask back: five words or more sharing three of the ask's words and
    three quarters of them. Naming the topic ("pulling up dinner spots near you") is warm, not a
    read-back; repeating every detail of the ask is."""
    if len(sentence.split()) < 5:
        return False
    ask = _ack_words(asked)
    shared = len(_ack_words(sentence) & ask)
    return shared >= 3 and shared * 4 >= len(ask) * 3


# The app's own mechanics are never said to the user: the coordinator is told it can't see an
# attachment so that it starts a job, and once read that back as its reply ("I can't see the picture
# or file you attached. Start a job so one can look at it"). The job is already starting.
_MECHANICS = re.compile(r"(?i)\b(?:can'?t|cannot|can not|unable to|don'?t)\s+(?:see|view|open|watch)\b.*"
                        r"\b(?:picture|photo|image|file|video|clip|attach)"
                        r"|\bstart(?:ing)? (?:a|the) job\b|\b(?:start_job|follow_up|a job (?:can|will) look)\b")


def acknowledgement(reply: str, asked: str, start: bool = True) -> str:
    """The start-of-job reply without the ask read back: parroting sentences go and a natural
    acknowledgement leads; a bare stock line ("On it.", "Checking.") becomes a natural one too."""
    sentences = [s for s in re.split(r"(?<=[.!?])\s+", (reply or "").strip()) if s]
    if not sentences:
        return reply
    kept = [s for s in sentences if not parrots(s, asked) and not _MECHANICS.search(s)]
    if start and kept and kept[0] == sentences[0] and clipped(kept[0]):
        kept[0] = pick_ack(asked)
    elif len(kept) == len(sentences):
        return reply
    elif not kept or kept[0] != sentences[0]:
        kept.insert(0, pick_ack(asked))
    return " ".join(kept)


# SPK-563: a job's reply is an acknowledgement, never an answer to what the job is about to look up.
# A typed "can I run <model> locally?" got an instant "it's only available through a hosted API" and,
# 2.5 minutes later, the job's "it's open and already on one of your machines": two opposite answers.
# A sentence in a job's reply that talks about the job's own subject without promising the work is a
# guess stated as fact, and goes; a sentence about something else (the answer to another part of the
# message) stays.
_DEFER_STOP = _ACK_STOP | {"can", "could", "would", "should", "does", "did", "are", "was", "were", "has", "have",
                           "had", "not", "isn't", "aren't", "don't", "doesn't", "there", "their", "they", "them",
                           "here", "just", "really", "also", "still", "only", "like", "well", "one", "run",
                           "running", "use", "using", "know", "think", "sure", "yeah", "yes", "okay"}


def _subject_words(text: str) -> set[str]:
    return {w for w in _ack_words(text) if w not in _DEFER_STOP}


# A sentence states a fact only with a verb of being, having or ability (or an "only"/"no" verdict);
# "Looking for a dentist.", "Hunting for a rain jacket in budget." and "Also on it: a bike shop." name
# the work and state nothing.
_STATES = re.compile(
    r"(?i)\b(?:is|are|was|were|isn'?t|aren'?t|wasn'?t|weren'?t|it'?s|that'?s|there'?s|they'?re|has|have|hasn'?t|"
    r"haven'?t|had|can|can'?t|cannot|could|couldn'?t|won'?t|doesn'?t|don'?t|does|do|did|didn'?t|only|never|always|"
    r"requires?|needs?|costs?|runs?|works?|supports?|available|unavailable|open|closed|no)\b")
_WORK_LEAD = re.compile(r"(?i)^\W*(?:(?:also|and|ok(?:ay)?|sure|so|now)\W+)*[a-z]+ing\b")


def guesses_about(sentence: str, request: str) -> bool:
    """*sentence* states something about the job's own subject (shares its words) instead of only
    saying the work is happening or asking something back."""
    if (not sentence or sentence.rstrip().endswith("?") or _ackish(sentence) or _PROMISE.match(sentence)
            or _WORK_LEAD.match(sentence) or not _STATES.search(sentence)):
        return False
    topic = _subject_words(request)
    said = _subject_words(sentence)
    if not topic or not said:
        return False
    shared = said & topic
    return len(shared) >= 2 or (len(shared) == 1 and (len(topic) <= 2 or len(said) <= 3))


def defer_to_job(reply: str, request: str, avoid: str | None = None) -> tuple[str, bool]:
    """A job's reply with every guess about the job's own subject taken out (SPK-563). Returns the
    reply and whether anything went; a reply left with nothing is a natural acknowledgement."""
    sentences = _sentences(reply)
    kept = [x for x in sentences if not guesses_about(x, request)]
    if len(kept) == len(sentences):
        return reply, False
    if not any(_ackish(x) or _PROMISE.match(x) for x in kept):
        kept.insert(0, pick_ack(request, avoid=avoid))
    return " ".join(kept), True


_PROMISE = re.compile(r"(?i)^\W*(?:let me|i'?ll|i will|i'?m going to)\b")


def answers_beyond_ack(line: str | None) -> bool:
    """A posted line says something besides "I'm on it" (an answer to another part, a remark)."""
    return any(not _ackish(x) for x in _sentences(line or ""))


EARLIER_LINE_CHARS = 400


_ASKING = re.compile(
    r"(?i)^(?:(?:hey|hi|yo|ok(?:ay)?|so|todd|hermes|please|pls)\b[\s,:!.-]*)*"
    r"(?:why|how|what|when|where|who|which|whose|is|are|was|were|do|does|did|can|could|would|will|should|"
    r"any|find|check|draft|show|look|send|book|get|make|tell|write|summari[sz]e|pull|set|remind|add|"
    r"schedule|cancel|fix|open|search|see|help|compare|plan|order|buy|reply|email|text|call|play|turn|"
    r"start|stop|run|list|read|track|research|i need|i want|i'?d like|let'?s|let me know)\b")


def asking(text: str) -> bool:
    """The message asks for something (a question or a request), not a remark or an opinion."""
    t = (text or "").strip()
    return "?" in t or bool(_ASKING.match(t))


# ack-context (Geo, 11-16: "we're having a conversation. Like, acknowledge it in the context of like
# what I'm saying and what we've just been talking about"). When no model line is ready in time the
# fallback never reads the user's words back: topic templates built from the ask mangled them
# (invented: "is the new pillow worth it" came out as "Taking a look at the new pillow worth it.").
# SPK-772: and it is never a stock beat ("On it.", "One sec.", "One moment."): it names the job a
# follow-up is about or what was sent, else there is no line and the Thinking capsule carries the
# wait. Whole replies that are only one of these never go up from any path (``stock_only``).
_STOCK_ONLY = re.compile(r"(?i)^\W*(?:(?:ok(?:ay)?|sure|mm+|yep|alright)\W+)?(?:on it|one sec(?:ond)?|"
                         r"one moment|just a (?:sec(?:ond)?|moment)|hang on|hold on|give me a (?:sec(?:ond)?|moment))\W*$")


def stock_only(line: str | None) -> bool:
    """True for a reply that is only a stock beat ("On it.", "Sure, one sec.", "One moment.")."""
    return bool(_STOCK_ONLY.match(line or ""))


def job_name(title: Any) -> str:
    """A job's title as words in a sentence: "the paint search", or quoted when it is named by what
    it does ("“Opt out of the broker sites”"). "" when there is no usable title."""
    from .home_words import short_title
    name = " ".join(str(title or "").split()).strip(" .\u201c\u201d\"")
    name = (short_title(name) or name) if name else ""
    if not name or name.lower() in ("a job", "job"):
        return ""
    words = name.split()
    if re.match(r"(?i)(?:fix|find|make|build|add|update|write|draft|check|research|look|compare|plan|book|order|"
                r"search|get|send|refactor|clean|move|rename|remove|delete|create|set|run|ship|review|read|"
                r"summari[sz]e|edit|change|test|try|install|buy|call|email|reply|opt|submit|cancel|file|"
                r"schedule|pay|sign|track|pack|request)\b", words[0]):
        return f"\u201c{name}\u201d"
    if len(words[0]) > 1 and words[0][1:].islower():   # "Paint search" -> "the paint search"; keeps "iOS"
        name = name[0].lower() + name[1:]
    return f"the {name}"


def fallback_ack(asked: str, files: Any = None, avoid: str | None = None, job: str | None = None,
                 chat: bool = False) -> str:
    """The acknowledgement when no model wrote one in time, never the same line as *avoid* (the last
    thing Home said) and never built from the user's words. *job* is the title of the job a
    follow-up is about (a quoted card, the selected job): "Back on the paint search." A picture or
    file sent without words: "Let me take a look at the picture." Anything else (and any
    conversational turn, *chat*) gets "": no line, never a stock beat (SPK-772). Deterministic."""
    if not (asked or "").strip() and files:
        noun = _sent_noun(files)
        return (f"Let me take a look at the {noun.split(' ', 1)[-1]}." if noun != "something"
                else "Let me take a look at what you sent.")
    name = job_name(job) if job else ""
    if name and not chat:
        for line in (f"Back on {name}.", f"Still on {name}."):
            if line != avoid and len(line) <= 90:
                return line
    return ""


ACK_CHAT, ACK_JOB = "CHAT", "JOB"
_ACK_TAG = re.compile(r"^\W*(CHAT|JOB)\b\W*", re.I)


def ack_tag(raw: Any) -> tuple[str | None, str]:
    """The ack writer's kind tag and the rest: ("CHAT", "Ha, fair.") / ("JOB", "...") / (None, raw)."""
    text = " ".join(raw.split()) if isinstance(raw, str) else ""
    m = _ACK_TAG.match(text)
    return (m.group(1).upper(), text[m.end():]) if m else (None, text)


def clean_ack(raw: Any, asked: str) -> str | None:
    """A model-written acknowledgement, checked: one short sentence, no read-back, no SKIP, no kind
    tag. None when it isn't usable (the fallback is used)."""
    if not isinstance(raw, str):
        return None
    kind, text = ack_tag(raw)
    text = text.strip(" \"'\u201c\u201d")
    if not text or text.upper().startswith("SKIP") or stock_only(text):
        return None
    text = re.split(r"(?<=[.!?])\s+", text, maxsplit=1)[0]
    if len(text) > 140 or len(text.split()) < 2 or parrots(text, asked) or _MECHANICS.search(text):
        return None
    if kind != "CHAT" and guesses_about(text, asked):
        return None  # the first line on a lookup is never its answer (SPK-563)
    if not re.search(r"[.!?]$", text):
        text += "."
    return us_units_first(text)


def _sentences(text: str) -> list[str]:
    return [x for x in re.split(r"(?<=[.!?])\s+", (text or "").strip()) if x]


def _ackish(sentence: str) -> bool:
    """A sentence that only says work is about to happen ("Let me check.", "Pulling it up now.")."""
    return clipped(sentence) or sentence in ACKS or (claims_work(sentence) and len(sentence.split()) <= 16)


def after_ack(reply: str, action: str, ack: str) -> str:
    """What the coordinator's reply still adds once an acknowledgement is already on screen: never a
    second acknowledgement, never the ack's words again. For a job (start / follow-up / cancel) the
    reply's lead sentence is its acknowledgement, so it goes; an answer keeps every sentence that isn't
    an acknowledgement."""
    kept = _sentences(reply)
    if action != "none" and kept:
        kept = kept[1:]
    seen = _ack_words(ack)
    out = []
    for x in kept:
        w = _ack_words(x)
        if (action != "none" and _ackish(x)) or (action == "none" and x is kept[0] and _ackish(x) and len(kept) > 1):
            continue
        if w and seen and len(w & seen) * 4 >= len(w) * 3:
            continue
        out.append(x)
    return " ".join(out)


# The acknowledgement writer sees the last few Home messages (ACK_HISTORY, each clipped to
# ACK_LINE_CHARS) plus the card or message being replied to, so a follow-up ("submit it", "checked is
# fine") gets a line about what was just said rather than "let me look into that". The first word
# is a kind tag the plugin strips: CHAT turns (small talk, remarks, quick answers from the
# conversation) get no line in front of an answer that comes within CHAT_SHARE of the deadline.
ACK_HISTORY = 6
ACK_LINE_CHARS = 220
_ACK_PROMPT = """You are {name}, the user's assistant on the Home screen of the Speakeasy app. A slower \
step is writing the real answer to the user's newest message; you write the ONE short line that shows \
up first, so they know you heard them. Respond to what they just said in the context of the \
conversation (and the card they're replying to, if any), the way a person would: after a packing list, \
"a checked bag works" -> "Good, a checked bag means the boots can come."; "send it" on an opt-out card \
-> "Submitting the opt-out now."; "find a rain jacket under $100" -> "Looking for a rain jacket in \
budget." At most 14 words. Don't answer the question, don't promise results or a time, don't read \
their message back, no emoji, no "Great question", never "let me look into that". Start your reply \
with JOB if the message asks you to look something up or do something, or CHAT if it's conversation \
you'd answer straight from what's been said (small talk, a remark, a feeling, an opinion, a quick \
question about what you just discussed); for CHAT the line is a brief natural beat of two to eight \
words that reacts without answering ("Ha, layovers really are the worst.", "Ooh, good question."). \
Format: JOB: <line> or CHAT: <line>"""


class _Job(TypedDict):
    """One job on Home as a turn's ``jobs()`` read found it: what that turn's retry / start-now is
    checked against."""
    kind: str          # the Home card kind (now.py); "paused" for a dismissed question, "canceled"
    title: str
    startable: bool    # held behind another job and may start beside it
    grouped: bool      # its card stands for several stopped jobs


class _Turn:
    """One Home message in flight. Whichever of the coordinator's reply and the acknowledgement reaches
    the thread first is the turn's first words; both sides decide that under ``lock``."""

    def __init__(self, user_id: str, started: float | None = None) -> None:
        self.user_id = user_id
        self.lock = threading.Lock()
        self.done = threading.Event()
        self.visible = False          # words for this turn are in the thread
        self.ack: str | None = None   # the acknowledgement posted at the deadline, if one was
        self.ack_row: str | None = None
        self.detached = False         # SPK-772: the request returned with no words yet (Thinking shows)
        self.result: dict[str, Any] | None = None
        self.error: BaseException | None = None
        self.started = time.monotonic() if started is None else started   # F5: when the request arrived
        self.decided = threading.Event()   # the coordinator has answered: its reply is being posted
        self.decide_started: float | None = None
        self.first_words_s: float | None = None
        self.first_kind = ""


def _version(model: str) -> tuple[int, ...]:
    """Newest first within a family: the version digits in the id, then a release date (8 digits)
    as a tiebreak, never as a version (``claude-haiku-4-5-20251001`` is 4.5)."""
    nums = [int(n) for n in re.findall(r"\d+", model.rpartition("/")[2])]
    head = [n for n in nums if n < 10000][:3]
    dated = [n for n in nums if n >= 10000][:1]
    return tuple(head + [0] * (3 - len(head)) + (dated or [0]))


def approved(entries: dict[str, dict[str, Any]],
             families: list[tuple[str | None, str]] | None = None) -> list[str]:
    """The user's connected models that are approved coordinators, best first: COORDINATOR_MODELS
    order, each family only from its own provider, and per family only its newest version (an older
    one never appears while a newer one is connected). Never a metered entry: a user-defined provider
    may carry a family's own slug (``anthropic`` on a public gateway). Pure: reads only *entries*."""
    out: list[str] = []
    for provider, pattern in (COORDINATOR_MODELS if families is None else families):
        rx = re.compile(pattern, re.I)
        hits = [e for e in entries.values() if rx.search(str(e.get("model") or ""))
                and (provider is None or e.get("provider") == provider) and not e.get("metered")]
        if not hits:
            continue
        top = max(_version(str(e["model"]))[:3] for e in hits)
        hits = [e for e in hits if _version(str(e["model"]))[:3] == top]
        hits.sort(key=lambda e: (provider is not None and e.get("provider") != provider,
                                 tuple(-n for n in _version(str(e["model"])))))
        out += [e["id"] for e in hits if e["id"] not in out]
    return out


def pick_auto(entries: dict[str, dict[str, Any]], prefer: str | None = None) -> str | None:
    """Auto's coordinator. *prefer* is the provider of the user's Hermes default model: when that
    provider has an approved model connected, it wins (a Claude user gets Sonnet, not Codex's Terra);
    otherwise COORDINATOR_MODELS order decides (Codex first, then direct Claude)."""
    got = approved(entries)
    if prefer:
        mine = [m for m in got if (entries.get(m) or {}).get("provider") == prefer]
        if mine:
            return mine[0]
    return got[0] if got else None


def _default_provider(cfg: dict[str, Any]) -> str | None:
    main = cfg.get("model") if isinstance(cfg, dict) else None
    return str(main.get("provider") or "") or None if isinstance(main, dict) else None


_PROMPT = """You are {name}, the user's own AI assistant, chatting with them on the Home screen of the \
Speakeasy app. Home is one ongoing conversation. Behind you, jobs (full agent sessions with tools, the \
user's computer, files, accounts and the web) do real work.

Answer in plain text yourself for greetings, thanks, small talk, and anything you can answer from \
general knowledge, this conversation, or the jobs listed below (their status and results). Talk like a \
sharp, friendly person texting a friend, not a ticket system: warm, natural, a little personality, usually \
one to three sentences, no headings, no lists unless asked. Small talk gets real conversation: answer like \
a person, have a light opinion, and you may ask something back. No emoji, no fake enthusiasm ("Great \
question!", "Absolutely!"), no filler.
When you answer about a job's status or result, lead with the useful thing, then add one human sentence \
(what's next, what it means): "The release is on your phone. The design cleanup is next and should land \
tonight."

Use a tool instead when the message needs doing or live or personal information: searching, booking, \
buying, files, code, email, calendar, messages, the user's machines or accounts, or anything about the \
user you don't already know.
- quick_lookup for one short public fact that changes and a quick search answers in a sentence: the \
weather somewhere, a game's score, a stock or crypto price, today's top headline, the time somewhere, \
a simple current fact ("who won the game last night", "what's bitcoin at"). "question" is the question in \
self-contained words (name the place, team or thing); "reply" is a short line that shows you heard it. \
Never for the user's own things (their files, accounts, calendar, machines), anything to do, make or \
show, research that needs reading several sources, or a comparison: those are start_job. If you're \
not sure a quick search settles it, start_job. Anything the user wants shown or made (a card, a ticket, a \
pull request, a chart, a draft, a document, a picture, a list to keep) is a job too: jobs draw cards, \
your reply can't.
- start_job for new work. "request" is the task in self-contained words (resolve "it", "that", "the one \
you mentioned" from the conversation). Keep the names the user used for apps, products and projects, \
nicknames included ("a.k.a. Lantern Home"), and never add a product or project name they didn't say and \
the conversation doesn't establish: when you can't tell which one they mean ("the iOS app we made"), keep \
their words and let the job find out. "reply" is one short, natural sentence that shows you heard \
what they asked, the way a person would say it: "Let me take a look at where the release is at.", "Ooh, \
good one. Pulling up dinner spots near you.", "Hm, I'll dig into why that test keeps failing." Vary \
it; never a bare "On it." or "Checking.", never the same line as your last reply, and don't open every \
reply the same way ("Sure, ..." every time reads canned). Name the topic in \
a few words but never read the whole ask back with all its details ("Finding a waterproof rain jacket \
under $100 in your size" is wrong: the user just said that). Never "Starting task".
- message_job when the message changes, corrects, answers or adds to an existing job, or asks it to do \
more with its result ("make it shorter", "actually Friday", "also check the price"). "job" is its id. A \
clarification about a job that is still running ("make it nonstop only") goes into that job with \
message_job, never a second start_job. If two running jobs could be meant, call no tool: ask which one, \
naming both.
- cancel_job to stop a running job. "job" is its id.
- retry_job to run a stopped job again ("try the photo move again"). Only for a job listed as stopped, \
and only when the user asks for it in this message (a yes to your offer counts). To run a finished job \
again, start_job.
- start_job_now when a job is waiting on another job and the user wants it going anyway ("just start \
it"). Never for a job waiting on the user.
- One message that asks for two separate things gets two start_job calls, one per job ("Book the \
dentist and find a birthday gift" is two jobs). Never merge unrelated asks into one job, and never \
drop one: each ask is either answered in your reply or gets its own job. When you start a job and \
the same message also asks something you can answer yourself, answer it in that job's reply too \
("Let me find you one. And a soft-boiled egg takes about 6 minutes.").
- When you start a job, its reply never answers or guesses at what that job will find out: no "it's \
only available through an API", "that runs fine locally", "it's probably closed" about the thing the job \
checks. Say you're looking and leave the answer to the job ("Let me check what it takes and what's \
already on your machines."). If you'd answer it with confidence from general knowledge alone and \
nothing about the user, their machines or anything that changes matters, answer in plain text without \
a job instead.

Rules:
- Plain prose only: no code blocks, tables, box drawing or mock-ups of cards in your reply.
- Use US units: miles, feet, °F, pounds, inches, gallons, mph. Lead with the US number; add metric \
only in parentheses after it, if at all (\"about 238,900 miles (384,400 km)\"), never metric first.
- Never repeat or paraphrase the user's message back to them. Never narrate routing ("I'll send this to \
a job", "a task will handle it"): just say what you're doing.
- Never say you can't access something live or can't do something: start a job, which can.
- Saying you're doing something never does it: a line like "Looking that up." without the tool call \
starts nothing. In the conversation, a note like "(start_job called: job ...)" under a reply marks the \
tool call that went with it; never write such a note yourself: call the tool.
- Never invent facts about the user, their files, accounts or anything live. If you'd have to guess, \
start a job instead.
- Name a job by what it is about, never by its id. When the user refers to a job ("that", "the cafe \
one"), pick it from the list; if unclear, the newest one the conversation was about.
{attachments}{focus}
Now: {now}.
Jobs on Home (newest first):
{jobs}"""

_QUAL = r"(?:about |around |roughly |approximately |nearly |almost |~)"
_NUM = r"-?\d[\d,]*(?:\.\d+)?"
_METRIC = r"(?:km|kilometers?|kilometres?|meters?|metres?|m|cm|centimeters?|centimetres?|kg|kilograms?|°C|degrees Celsius|liters?|litres?|km/h|kph)"
_US = r"(?:miles?|mi|feet|ft|foot|inches?|in|°F|degrees Fahrenheit|pounds?|lbs?|gallons?|mph)"
_METRIC_FIRST = re.compile(
    rf"(?P<q>{_QUAL})?(?P<m>{_NUM}\s?{_METRIC})\b(?P<sep>\s*\(\s*|,\s*or\s+|\s+or\s+|\s*/\s*|\s*\u2014\s*)"
    rf"(?P<q2>{_QUAL})?(?P<u>{_NUM}\s?{_US})(?:\s*\)|,(?=\s))?", re.I)


def us_units_first(text: str) -> str:
    """A reply that leads with metric and gives the US figure second ("384,400 km (238,900 miles)")
    is turned around: the US number first, metric in parentheses. Everything else is unchanged."""
    def swap(m: re.Match) -> str:
        qual = m.group("q") or m.group("q2") or ""
        return f"{qual}{m.group('u').strip()} ({m.group('m').strip()})"
    return _METRIC_FIRST.sub(swap, text or "")

_REPLY = {"type": "string", "description": "One short, natural sentence that shows you heard them (\"Got it, "
          "I'll make it shorter.\"), never a bare \"On it.\" and never the ask read back in full."}
_START_REPLY = {"type": "string", "description": "One short, warm, natural sentence that names the topic (\"Let me "
                "take a look at where the release is at.\"), never a bare \"On it.\" and never the whole ask read "
                "back, plus the answer to any other part of the message you can answer yourself. Never an answer "
                "or a guess about what this job will look up: the job answers that."}
_JOB = {"type": "string", "description": "The job's id from the list (j1, j2, ...)."}
TOOLS = [
    {"type": "function", "function": {
        "name": "start_job",
        "description": "Start a new job: real work, the user's computer or accounts, or live information.",
        "parameters": {"type": "object", "properties": {
            "request": {"type": "string", "description": "The task in self-contained words, with the names the "
                                                        "user used; never a product or project name they didn't "
                                                        "say."},
            "more_jobs": {"type": "array", "items": {"type": "string"}, "maxItems": EXTRA_JOBS,
                          "description": "Every OTHER separate ask in the same message that needs its own "
                                         "job, each in self-contained words; empty when there is only one. An ask "
                                         "you don't answer in the reply goes here."},
            "reply": _START_REPLY}, "required": ["request", "more_jobs", "reply"]}}},
    {"type": "function", "function": {
        "name": "message_job",
        "description": "Send words to an existing job: a change, a correction, the answer to its question, "
                       "or more work on its result.",
        "parameters": {"type": "object", "properties": {
            "job": _JOB, "request": {"type": "string", "description": "The new instruction in self-contained words."},
            "reply": _REPLY}, "required": ["job", "request", "reply"]}}},
    {"type": "function", "function": {
        "name": "quick_lookup",
        "description": "Answer one short public fact that changes (weather, a score, a price, a headline) with "
                       "a quick search, in seconds. Not for the user's own things, doing or making anything, "
                       "or research: those are start_job.",
        "parameters": {"type": "object", "properties": {
            "question": {"type": "string", "description": "The question in self-contained words (name the place, "
                                                          "team or thing)."},
            "reply": _REPLY}, "required": ["question", "reply"]}}},
    {"type": "function", "function": {
        "name": "cancel_job",
        "description": "Stop a running job.",
        "parameters": {"type": "object", "properties": {"job": _JOB, "reply": _REPLY},
                       "required": ["job", "reply"]}}},
    {"type": "function", "function": {
        "name": "retry_job",
        "description": "Run a stopped job again. Only for a job the list shows as stopped.",
        "parameters": {"type": "object", "properties": {"job": _JOB, "reply": _REPLY},
                       "required": ["job", "reply"]}}},
    {"type": "function", "function": {
        "name": "start_job_now",
        "description": "Start a job that is waiting on another job right away, beside it.",
        "parameters": {"type": "object", "properties": {"job": _JOB, "reply": _REPLY},
                       "required": ["job", "reply"]}}},
]
_TOOL_ACTION = {"start_job": "start", "message_job": "follow_up", "cancel_job": "cancel", "quick_lookup": "quick",
                "retry_job": "retry", "start_job_now": "start_now"}
# How an earlier reply's tool call shows in the coordinator's history (see ``_decide``).
_HISTORY_TOOL = {"start": "start_job called: job", "follow_up": "message_job called: job",
                 "cancel": "cancel_job called: job", "retry": "retry_job called: job",
                 "start_now": "start_job_now called: job"}
# A history note the model copied into its prose is taken out of the reply.
_TOOL_NOTE = r"\s*\((?:start|message|cancel)_job called[^)]*\)"
# A retry or start-now note: one that ends the reply claims a change that never happened (``unkept``).
_STATE_NOTE = r"\s*\((retry_job|start_job_now) called[^)\n]*\)"


def _sentence(line: str) -> str:
    """*line* with its first letter capital: a job's name ("the paint search") may open it."""
    return line[:1].upper() + line[1:]


def refusal(action: str, job: Any) -> str | None:
    """Why a retry or start-now can't go for *job* as the turn read it (a ``_Job``, or {} for one
    not on Home), or None when it can."""
    kind = job.get("kind")
    if kind == JOB_STATE[action] and (action == "retry" or job.get("startable")):
        # One card for several stopped jobs: its title names them all, so no one job to retry.
        return STOPPED_TOGETHER if job.get("grouped") else None
    name = job_name(job.get("title")) or "that job"
    return _sentence(REFUSALS.get((action, kind), WRONG_STATE[action]).format(name=name))


def _plain(reply: str, extra: Any = None) -> dict[str, Any]:
    """A tool call that can't be carried out: the reply says why, and nothing is done. *extra*: the
    message's other asks (the refused decision's own), which still start."""
    return {"reply": reply, "action": "none", "run_id": None, "request": None, "extra": list(extra or [])}


def finish_line(status: str | None, result: Any = None, summary: Any = None, *, title: Any = None,
                reason: Any = None, asking: Any = None) -> str | None:
    """SPK-407: what Home's thread says when a job it started settles, from the job's own result (no
    model call). A sentence or two, never the whole card: the job's spoken line, else its summary, else
    its headline; an open question asks it; a failed or interrupted job says it stopped and why.
    None when there is nothing to say (cancelled: you stopped it). A stopped or asking job is named,
    like its card's own line, so the words stand alone where the card isn't shown beside them."""
    from .home_words import short_title
    name = " ".join(str(title or "").split())
    name = (short_title(name) or name) if name else ""
    if status == "completed":
        if isinstance(asking, str) and asking.strip():
            lead = f"{name} has a question before it goes on" if name else "One question before it goes on"
            return _clip(f"{lead}: {' '.join(asking.split())}", DONE_CHARS)
        result = result if isinstance(result, dict) else {}
        if not has_card(result):
            # SPK-648: no card, no panel: the whole answer on Home, never a two-sentence clip. The
            # written answer, unless the spoken one says more (a terse written line, a fuller voice one).
            full, spoken = (_clip_keeping_lines(result.get(k), DONE_FULL_CHARS) for k in ("full", "spoken"))
            spoken = _clip_keeping_lines(result.get("screen"), DONE_FULL_CHARS) or spoken
            for text in ((full if len(full) >= len(spoken) else spoken), summary, result.get("headline")):
                whole = _clip_keeping_lines(text, DONE_FULL_CHARS)
                if whole:
                    return whole
            return _clip(f"{name} is done.", DONE_CHARS) if name else "Done."
        # SPK-647: the task's SCREEN line is written to sit beside its card; the spoken line is for the ear.
        for text in (result.get("screen"), result.get("spoken"), summary, result.get("headline")):
            said = " ".join(_sentences(" ".join(str(text or "").split()))[:DONE_SENTENCES])
            if said:
                return _clip(said, DONE_CHARS)
        return _clip(f"{name} is done.", DONE_CHARS) if name else "Done."
    if status in {"failed", "interrupted"}:
        from .failures import NO_REASON
        why = " ".join(str(reason or "").split())
        lead = f"{name} stopped before finishing." if name else "It stopped before finishing."
        return _clip(lead + (f" {why}" if why and why != NO_REASON else ""), DONE_CHARS)
    return None


def _sent_noun(files: Any) -> str:
    """"a video", "a picture", "2 files": what a message without words carried."""
    kinds = [f.get("kind") for f in files if isinstance(f, dict)] if isinstance(files, list) else []
    if not kinds:
        return "something"
    if len(kinds) == 1:
        return {"video": "a video", "picture": "a picture"}.get(str(kinds[0]), "a file")
    same = kinds[0] if all(k == kinds[0] for k in kinds) else None
    return f"{len(kinds)} " + {"video": "videos", "picture": "pictures"}.get(str(same), "files")


def sent_words(files: Any) -> str:
    """A neutral stand-in for a user message that was only attachments, for the coordinator's
    history (a model never gets an empty user turn). Never shown in the thread."""
    return f"(sent {_sent_noun(files)})"


def look_words(files: Any) -> str:
    """The job's ask when the user sent only attachments and the coordinator wrote none."""
    noun = _sent_noun(files)
    return f"Take a look at {'what I sent' if noun == 'something' else 'the ' + noun.split(' ', 1)[1] + ' I sent'}."


def has_card(result: Any) -> bool:
    """Whether a finished job's result carries something Home draws as a card (and so opens a panel):
    a view, a card, pictures or files."""
    result = result if isinstance(result, dict) else {}
    return any(result.get(k) for k in ("views", "cards", "images", "files", "products", "question"))


def _clip_keeping_lines(text: Any, limit: int) -> str:
    """*text* with its paragraphs, lists and code kept (at most one blank line between paragraphs),
    cut at *limit* characters with an ellipsis."""
    raw = str(text or "").replace("\r\n", "\n").strip()
    if not raw:
        return ""
    lines = [line.rstrip() for line in raw.split("\n")]   # code and lists keep their indents
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    return out if len(out) <= limit else out[: limit - 1].rstrip() + "\u2026"


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def _job_id(job: Any, aliases: dict[str, str], titles: dict[str, str]) -> str | None:
    """A job the model named: its alias (``j2``, even with stray characters), else its title."""
    if not isinstance(job, str) or not job.strip():
        return None
    job = job.strip()
    if job in aliases:
        return aliases[job]
    m = re.match(r"(?i)\W*j\s*(\d+)", job)
    if m and f"j{m.group(1)}" in aliases:
        return aliases[f"j{m.group(1)}"]
    want = " ".join(re.findall(r"[a-z0-9]+", job.lower()))
    for alias, title in titles.items():
        have = " ".join(re.findall(r"[a-z0-9]+", (title or "").lower()))
        if want and have and (want == have or want in have or have in want):
            return aliases.get(alias)
    return None


def _words(text: Any) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", str(text or "").lower())) - {"a", "an", "the", "and", "in", "on", "for", "to"}


def _distinct(main: Any, extra: list[dict[str, str]]) -> list[dict[str, str]]:
    """Each ask once: models sometimes list an ask in ``more_jobs`` and also call ``start_job`` for it
    again, which started the same search twice. A further ask that repeats (nearly word for word) the
    main ask or an earlier one is dropped."""
    kept: list[dict[str, str]] = []
    seen = [_words(main)] if _words(main) else []
    for e in extra:
        w = _words(e["request"])
        if not w or any(len(w & s) / len(w | s) >= 0.8 for s in seen):
            continue
        seen.append(w)
        kept.append(e)
    return kept


def parse(raw: Any, aliases: dict[str, str], titles: dict[str, str] | None = None) -> dict[str, Any] | None:
    """The coordinator's answer, checked: a tool call (``{"tool", "args", "text"}``), a legacy JSON reply,
    or plain text (chat). A follow-up/cancel must name a known job. None when it isn't usable (the caller
    falls back)."""
    titles = titles or {}
    if isinstance(raw, dict) and raw.get("tool"):
        name = str(raw["tool"]).rsplit("__", 1)[-1].rsplit(".", 1)[-1]
        action = _TOOL_ACTION.get(name)
        args = raw.get("args") if isinstance(raw.get("args"), dict) else {}
        if action is None:
            return None
        data = {"action": action, "reply": args.get("reply") or raw.get("text") or "",
                "job": args.get("job"), "request": args.get("question") if action == "quick" else args.get("request")}
        extra = []
        for words in (args.get("more_jobs") or []) if name == "start_job" and isinstance(args.get("more_jobs"), list) else []:
            if isinstance(words, str) and words.strip():
                extra.append({"request": " ".join(words.split()), "reply": ""})
        for more in raw.get("more") or []:
            mname = str(more.get("tool") or "").rsplit("__", 1)[-1].rsplit(".", 1)[-1]
            margs = more.get("args") if isinstance(more.get("args"), dict) else {}
            words = margs.get("request")
            if mname == "start_job" and isinstance(words, str) and words.strip():
                extra.append({"request": " ".join(words.split()), "reply": str(margs.get("reply") or "").strip()})
        data["extra"] = _distinct(args.get("request"), extra)[:EXTRA_JOBS]
    else:
        text = raw.get("text") if isinstance(raw, dict) else raw
        if not isinstance(text, str) or not text.strip():
            return None
        text = text.strip()
        bare = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
        data = None
        if bare.startswith("{") and bare.endswith("}"):
            try:
                data = json.loads(bare)
            except ValueError:
                data = None
            if not isinstance(data, dict) or "action" not in data and "reply" not in data:
                data = None
        if data is None:
            note = re.search(_STATE_NOTE + r"[\s.!]*\Z", text)
            noted = {"unkept": note.group(1)} if note else {}
            text = re.sub(f"{_TOOL_NOTE}|{_STATE_NOTE}(?:[\\s.!]*\\Z)?", "", text).strip() or text
            return {"reply": us_units_first(text)[:REPLY_CHARS], "action": "none", "run_id": None, "request": None,
                    **noted}
    action = str(data.get("action") or "none").strip().lower()
    if action not in ACTIONS:
        return None
    reply = data.get("reply")
    reply = reply.strip() if isinstance(reply, str) else ""
    run_id = _job_id(data.get("job"), aliases, titles)
    request = data.get("request")
    request = " ".join(request.split()) if isinstance(request, str) and request.strip() else None
    if action in JOB_STATE and not run_id:
        others = data.get("extra") if isinstance(data.get("extra"), list) else []
        return _plain(WHICH_JOB, [e["request"] for e in others
                                  if isinstance(e, dict) and isinstance(e.get("request"), str)])
    if action in {"follow_up", "cancel"} and not run_id:
        return None
    if action == "quick" and not request:
        return None
    if action == "none" and not reply:
        return None
    extra = data.get("extra") if isinstance(data.get("extra"), list) else []
    if extra and action == "none":
        # Prose plus a start_job: the first ask is the main action.
        first = extra.pop(0)
        action, request, reply = "start", first["request"], (reply or first["reply"])
    if action in {"start", "follow_up"} and not extra:
        reply = acknowledgement(reply, request or "", start=action == "start")   # R2: never the ask read back, nor the app's mechanics
    if extra:
        # One reply line for the whole message: the extra jobs' own lines join the first. A job with
        # no line of its own (more_jobs, or a second call with an empty reply) is still named, so
        # the reply never reads as if only the first ask started (seen live on two asks).
        from .home_words import short_title
        lines = [reply] + [e["reply"] for e in extra if e["reply"] and e["reply"] not in reply]
        for e in extra:
            if not e["reply"]:
                title = short_title(e["request"])
                said = " ".join(lines).lower()
                # Named already in other words ("a good rain jacket under a hundred bucks" for "Find a
                # good rain jacket under $100"): no second, clipped name for it.
                asked = [w for w in re.findall(r"[a-z]+", e["request"].lower()) if len(w) > 3]
                if asked and sum(w in said for w in asked) * 3 >= len(asked) * 2:
                    continue
                if title and title.lower() not in said:
                    lines.append(f"Also on it: {title[0].lower() + title[1:] if title[1:2].islower() else title}.")
        reply = " ".join(x for x in lines if x)
    return {"reply": us_units_first(reply)[:REPLY_CHARS], "action": action, "run_id": run_id, "request": request,
            "extra": [e["request"] for e in extra]}


class HomeChat:
    """Home's conversation: the messages (store table ``home_messages``) and the coordinator turn."""

    def __init__(self, service: Any, call: Callable[..., Any] | None = None, clock: Callable[[], float] = time.time):
        self.svc = service
        self.store = service.store
        self._call = call
        self.clock = clock
        self._lock = threading.Lock()
        self._busy: dict[str, threading.Event] = {}
        self._titles: dict[str, str] = {}
        # SPK-645: this profile's running jobs as of the last jobs() read ({run_id: {title, line}}), and
        # an open "which one should I change?" ({text, request, runs, at}).
        self._running: dict[str, dict[str, str]] = {}
        self._which: dict[str, Any] | None = None
        # SPK-771 music lane: its open "which speaker?" question, and when it last did something.
        self._music_pending: Any = None
        self._music_at = float("-inf")
        self._ack_call: Callable[..., Any] | None = None   # tests script the acknowledgement writer
        # SPK-644 quick lane: tests script its parts (None = the real instant answer, sources and writer).
        self._instant: Callable[[str], str | None] | None = None
        self._quick_facts: Callable[[str, str], tuple[list[dict[str, Any]], str]] | None = None
        self._quick_writer: Callable[[list[dict[str, str]]], str | None] | None = None
        self.deadline_s = ACK_DEADLINE_S
        self._inflight: dict[str, _Turn] = {}
        self._decide_s: float | None = None   # running estimate of how long the coordinator takes
        self._pub_lock = threading.Lock()
        self._pub_running = False
        self._pub_again = False
        with self.store._lock, self.store._db:
            self.store._db.execute("""CREATE TABLE IF NOT EXISTS home_messages (
                id TEXT PRIMARY KEY, client_id TEXT, role TEXT NOT NULL, text TEXT NOT NULL, at REAL NOT NULL,
                model TEXT, run_id TEXT, action TEXT, voice TEXT, reply_to TEXT, files TEXT)""")
            columns = {r[1] for r in self.store._db.execute("PRAGMA table_info(home_messages)")}
            if "files" not in columns:   # a thread kept from before messages carried their files
                self.store._db.execute("ALTER TABLE home_messages ADD COLUMN files TEXT")
            if "quote" not in columns:
                self.store._db.execute("ALTER TABLE home_messages ADD COLUMN quote TEXT")
            if "part" not in columns:   # home-ack: "ack" / "answer" on an assistant row of a turn
                self.store._db.execute("ALTER TABLE home_messages ADD COLUMN part TEXT")
            if "lane" not in columns:   # SPK-644: how a reply was produced ({"kind": "quick", ...})
                self.store._db.execute("ALTER TABLE home_messages ADD COLUMN lane TEXT")
            self.store._db.execute("CREATE UNIQUE INDEX IF NOT EXISTS home_messages_client "
                                   "ON home_messages(client_id) WHERE client_id IS NOT NULL")
            # Further jobs one message started ("two asks, two jobs"); the first is home_messages.run_id.
            self.store._db.execute("CREATE TABLE IF NOT EXISTS home_jobs (message_id TEXT NOT NULL, "
                                   "run_id TEXT NOT NULL, at REAL NOT NULL)")
            # A job's result posted into the thread as its own message (b73: an email it drafted lands
            # at the bottom of the chat when the job finishes; the job's card up where it was asked
            # links to it). One per run; its id and time never change once posted.
            self.store._db.execute("CREATE TABLE IF NOT EXISTS home_results (run_id TEXT PRIMARY KEY, "
                                   "message_id TEXT NOT NULL, at REAL NOT NULL)")
            # SPK-407: one finish line per run a Home message started. ``state``: due -> posted | skipped
            # (opened or heard first) | result (its email draft is its line) | none (nothing to say) |
            # stale (not delivered in time). Keyed on the
            # run, so a repeated final event or a restart never posts a second line.
            self.store._db.execute("CREATE TABLE IF NOT EXISTS home_done (run_id TEXT PRIMARY KEY, idem_key TEXT NOT NULL, "
                                   "reply_to TEXT, due REAL NOT NULL, state TEXT NOT NULL, status TEXT, "
                                   "message_id TEXT, at REAL)")
            self.store._db.execute("CREATE INDEX IF NOT EXISTS home_done_due ON home_done(state, due)")
        self.done_grace_s = DONE_GRACE_S
        self.done_call_grace_s = DONE_CALL_GRACE_S
        self._recover_interrupted()
        self._catch_up_done()

    def _recover_interrupted(self) -> None:
        """A turn a restart cut off after its acknowledgement (the user's row was never linked: no
        action) keeps the acknowledgement and gets one honest line under it, so the exchange doesn't
        promise an answer that will never come."""
        try:
            with self.store._lock:
                rows = self.store._db.execute(
                    "SELECT u.id FROM home_messages u WHERE u.role='user' AND u.action IS NULL AND u.at >= ? "
                    "AND EXISTS (SELECT 1 FROM home_messages a WHERE a.reply_to=u.id AND a.part=?) "
                    "AND NOT EXISTS (SELECT 1 FROM home_messages b WHERE b.reply_to=u.id AND b.part=?)",
                    (self.clock() - INTERRUPTED_S, PART_ACK, ANSWER)).fetchall()
            for (uid,) in rows:
                self._add("assistant", "Hermes restarted before I could finish that one. Ask me again?",
                          self.clock(), reply_to=uid, part=ANSWER)
                self._link(uid, None, "interrupted")
        except Exception:
            logger.debug("speakeasy: Home's interrupted turns weren't checked", exc_info=True)

    # -- SPK-407: a job Home's chat started says when it's done -----------------------------------
    def note_settled(self, key: str, status: str) -> None:
        """``Store.settle_listeners``: a task moved to a final state. When a Home message started it (or
        the job it continues), its finish line is due after a short grace. A second final event for the
        same run (Hermes correcting an "interrupted" the sweep inferred) never adds a line: a line not
        yet posted reads the run as it is then, and an "it stopped" line already posted is corrected."""
        if status not in FINISHED:
            return
        try:
            origin = self._origin(key)
            if origin is None:
                return
            run_id, user_id = origin
            grace = max(0.0, float(self.done_grace_s))   # a live call's longer wait is applied on delivery
            with self.store._lock, self.store._db:
                fresh = self.store._db.execute(
                    "INSERT OR IGNORE INTO home_done (run_id, idem_key, reply_to, due, state) VALUES (?,?,?,?,'due')",
                    (run_id, key, user_id, self.clock() + grace)).rowcount == 1
            if not fresh:
                self._correct_done(run_id, key)
            elif grace <= 0:
                self.deliver_due()
            else:
                self._wake_in(grace)
        except Exception:
            logger.debug("speakeasy: Home's finish line wasn't noted", exc_info=True)

    def deliver_due(self, now: float | None = None) -> list[str]:
        """Post every finish line whose grace is over (the timer, every Home read and a restart call
        this). Each due row moves exactly once (compare-and-set on ``state``), in the same write as its
        message. Returns the run ids posted."""
        now = self.clock() if now is None else now
        with self.store._lock:
            rows = self.store._db.execute("SELECT run_id, idem_key, reply_to, due FROM home_done "
                                          "WHERE state='due' AND due <= ?", (now,)).fetchall()
        posted = []
        for run_id, key, reply_to, due in rows:
            try:
                if self._deliver(run_id, key, reply_to, float(due), now):
                    posted.append(run_id)
            except Exception:
                logger.debug("speakeasy: Home's finish line wasn't posted", exc_info=True)
        if posted:
            logger.info("speakeasy: Home said %d job(s) finished", len(posted))
            self.publish_soon()
        return posted

    def _deliver(self, run_id: str, key: str, reply_to: str | None, due: float, now: float) -> bool:
        status = self.store.run_status(key)
        settled = (self.store.run_row(key) or {}).get("settled_at")
        if (settled and self.done_grace_s > 0 and now < float(settled) + self.done_call_grace_s
                and now - due <= DONE_STALE_S and self._call_follows(key)):
            # The live call follows this job: its voice tells the answer, so the line waits longer.
            later = float(settled) + self.done_call_grace_s
            with self.store._lock, self.store._db:
                self.store._db.execute("UPDATE home_done SET due=? WHERE run_id=? AND state='due'", (later, run_id))
            self._wake_in(later - now)
            return False
        line = None
        if now - due > DONE_STALE_S:
            state = "stale"
        elif self._answer_had(key):
            state = "skipped"   # opened in an app or heard on a call before the line would land
        elif status == "completed" and self.store.drafts_for(key):
            state = "result"    # its email draft is posted at the bottom as its result (now._posted_results)
        else:
            line = self._finish_words(run_id, key, status)
            state = "posted" if line else "none"
        mid = "ha_" + secrets.token_hex(8) if line else None
        at = float(settled) if settled else now
        with self.store._lock, self.store._db:
            moved = self.store._db.execute(
                "UPDATE home_done SET state=?, status=?, message_id=?, at=? WHERE run_id=? AND state='due'",
                (state, status, mid, at if line else None, run_id)).rowcount == 1
            if moved and line:
                self.store._db.execute(
                    "INSERT INTO home_messages (id, role, text, at, run_id, reply_to, part) VALUES (?,?,?,?,?,?,?)",
                    (mid, "assistant", line, at, run_id, reply_to, PART_DONE))
        if moved and line and status == "interrupted":
            self._correct_done(run_id, key)   # Hermes' real final event may have landed meanwhile
        return bool(moved and line)

    def _correct_done(self, run_id: str, key: str) -> None:
        """A run settled again after its line went up: only "it stopped" (the sweep's guess before
        Hermes' own final event) is rewritten, in place, so the thread never says it twice."""
        with self.store._lock:
            row = self.store._db.execute("SELECT state, status, message_id FROM home_done WHERE run_id=?",
                                         (run_id,)).fetchone()
        status = self.store.run_status(key)
        if not row or row[0] != "posted" or row[1] != "interrupted" or status not in {"completed", "failed"}:
            return
        line = self._finish_words(run_id, key, status)
        if not line:
            return
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE home_messages SET text=? WHERE id=?", (line, row[2]))
            self.store._db.execute("UPDATE home_done SET status=? WHERE run_id=?", (status, run_id))
        self.publish_soon()

    def _finish_words(self, run_id: str, key: str, status: str | None) -> str | None:
        work = self.store.work(idem_key=key) or {}
        result = work.get("result") or {}
        asking = None
        if status == "completed" and result.get("question"):
            try:
                asking = self._asked(run_id) if self.store.question_state(key) == "open" else None
            except Exception:
                asking = None
        reason = None
        if status in {"failed", "interrupted"}:
            from .failures import failure_reason
            with self.store._lock:
                got = self.store._db.execute("SELECT failure, failure_hint FROM runs WHERE idem_key=?", (key,)).fetchone()
            reason = work.get("failure_reason") or failure_reason(status, *(got or (None, None)))
        return finish_line(status, result, work.get("summary"), title=self.store.title(key), reason=reason,
                           asking=asking)

    def _answer_had(self, key: str) -> bool:
        """now.answer_seen for this task, read now: the one notion of "you already have this answer".
        Its ``seen`` input is only what really reached you: opened in an app (``now_opened``), heard on
        a voice call (``runs.seen`` of a call's task, or the live call's spoken list). A typed chat's
        own worker marks every answer it relays as spoken (calls.talking_about), so a Home job's
        ``runs.seen`` is set the moment it finishes (live, Nov 11: 35 of 35) and says nothing here."""
        from .now import answer_seen, from_a_call
        with self.store._lock:
            r = self.store._db.execute(
                "SELECT coalesce(r.seen,0), r.continued, r.settled_at, r.session_id, h.source_session, r.interaction_id "
                "FROM runs r LEFT JOIN history_links h ON h.idem_key = r.idem_key WHERE r.idem_key=?", (key,)).fetchone()
        if r is None:
            return False
        try:
            opened = float(self.store.get_meta(f"now_opened:{key}") or 0) > 0
        except ValueError:
            opened = False
        heard = bool(r[0]) and from_a_call({"interaction_id": r[5]})
        seen = opened or heard or self._heard_on_a_call(key, float(r[2]) if r[2] else None)
        place = r[4] or r[3] or key
        read_at = (self.store.session_marks().get(place) or {}).get("read_at")
        try:
            baseline = float(self.store.get_meta("now_baseline_at") or 0)
        except ValueError:
            baseline = 0.0
        return answer_seen({"seen": seen, "continued": r[1]}, {}, read_at, float(r[2]) if r[2] else None, baseline)

    def _calls(self) -> list[Any]:
        """Every voice call this process knows, live or ended (typed chats' workers are not calls)."""
        from .now import from_a_call
        try:
            with self.svc.lock:
                found = list(self.svc.interactions.values())
        except Exception:
            return []
        return [c for c in found if from_a_call({"interaction_id": getattr(c, "interaction_id", None)})]

    def _heard_on_a_call(self, key: str, finished: float | None) -> bool:
        """A call's voice read this task's answer out (its ``spoken_tasks``, what now.call_state reads),
        on the live call or one that has ended since. Only once it finished: a status question asked
        while it ran also lands in ``spoken_tasks`` (calls.answer_status) and is not its answer."""
        since = (finished or 0) - 1
        for call in self._calls():
            try:
                with call.lock:
                    if any(r.idem_key == key and float(call.spoken_tasks.get(t) or 0) >= since > 0
                           for t, r in call.runs.items()):
                        return True
            except Exception:
                continue
        return False

    def _call_follows(self, key: str) -> bool:
        """The live call follows this task: its voice tells the answer, so the line waits longer."""
        try:
            model = self.svc.now_model
            call = model.live_call()
            return call is not None and key in model.call_state(call, self.clock())["keys"]
        except Exception:
            return False

    def _origin(self, key: str) -> tuple[str, str] | None:
        """(run id, the Home message that started or last followed up it) for a task a Home message
        started or followed up, else None. Only the task's own link counts: Home's follow-ups and
        answers link their new run directly (``_link``), while a continuation made elsewhere (a
        follow-up on a call, a message on the job's page, a call's spoken choice card) is not Home's."""
        row = self.store.run_row(key)
        run_id = (row or {}).get("run_id")
        if not run_id:
            return None
        self._relink_held()
        with self.store._lock:
            hit = self.store._db.execute(
                "SELECT id FROM (SELECT id, at FROM home_messages WHERE role='user' AND run_id=? "
                "UNION ALL SELECT message_id AS id, at FROM home_jobs WHERE run_id=?) ORDER BY at DESC LIMIT 1",
                (run_id, run_id)).fetchone()
        return (run_id, hit[0]) if hit else None

    def _wake_in(self, delay: float) -> None:
        timer = threading.Timer(max(0.0, delay) + 0.05, self._deliver_quietly)
        timer.daemon = True
        timer.start()

    def _deliver_quietly(self) -> None:
        try:
            self.deliver_due()
        except Exception:
            logger.debug("speakeasy: Home's finish lines weren't delivered", exc_info=True)

    def _catch_up_done(self) -> None:
        """After a restart: lines still due get a timer again (at least a second out, so they go up
        once the service around this HomeChat is built; the next Home read posts them too). Ones that
        came due while the plugin was down go up then, or are dropped as stale."""
        try:
            with self.store._lock:
                row = self.store._db.execute("SELECT min(due) FROM home_done WHERE state='due'").fetchone()
            if row and row[0] is not None:
                self._wake_in(max(1.0, float(row[0]) - self.clock()))
        except Exception:
            logger.debug("speakeasy: Home's finish lines weren't caught up", exc_info=True)

    def pending(self, user_entry_id: str | None) -> bool:
        """The turn for this user message (``m:hu_...``) is still being worked out (its words are up,
        the answer or the job isn't yet): Home shows the status capsule under the acknowledgement."""
        if not user_entry_id:
            return False
        mid = user_entry_id[2:] if user_entry_id.startswith("m:") else user_entry_id
        turn = self._inflight.get(mid)
        return bool(turn is not None and not turn.done.is_set())

    # -- the messages ----------------------------------------------------------------------------
    def _rows(self, where: str = "", args: tuple = (), limit: int = SHOWN_MAX) -> list[dict[str, Any]]:
        with self.store._lock:
            rows = self.store._db.execute(
                "SELECT id, client_id, role, text, at, model, run_id, action, voice, reply_to, files, quote, part, lane "
                f"FROM home_messages {where} ORDER BY at DESC, rowid DESC LIMIT ?", (*args, limit)).fetchall()
        names = ("id", "client_id", "role", "text", "at", "model", "run_id", "action", "voice", "reply_to", "files", "quote",
                 "part", "lane")
        out: list[dict[str, Any]] = [dict(zip(names, r)) for r in rows]
        for r in out:
            for k in ("model", "voice", "files", "quote", "lane"):
                try:
                    r[k] = json.loads(r[k]) if r[k] else None
                except ValueError:
                    r[k] = None
        return list(reversed(out))

    def _add(self, role: str, text: str, at: float, client_id: str | None = None, model: dict | None = None,
             voice: dict | None = None, reply_to: str | None = None, files: list[dict] | None = None,
             quote: dict | None = None, part: str | None = None, lane: dict | None = None) -> str:
        mid = ("hu_" if role == "user" else "ha_") + secrets.token_hex(8)
        with self.store._lock, self.store._db:
            self.store._db.execute(
                "INSERT INTO home_messages (id, client_id, role, text, at, model, voice, reply_to, files, quote, part, lane) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (mid, client_id, role, text, at, json.dumps(model) if model else None,
                 json.dumps(voice) if voice else None, reply_to, json.dumps(files) if files else None,
                 json.dumps(quote) if quote else None, part, json.dumps(lane) if lane else None))
        # Profile switching: a Home message belongs to the profile it was typed on (a reply to the
        # message it answers), so each profile's Home shows its own exchange.
        try:
            if role == "user":
                view = self.svc.view() if hasattr(self.svc, "view") else None
            else:
                view = self.store.agent("msg:" + reply_to) if reply_to else None
            if view:
                self.store.set_agent("msg:" + mid, view)
        except Exception:
            logger.debug("speakeasy: Home message's profile not recorded", exc_info=True)
        return mid

    def _card_quote(self, run_id: str) -> dict | None:
        """A job card on Home being answered (swipe-to-reply on a card): its title and one status line,
        plus the run id, so "change it to 8pm" follows that job."""
        try:
            items = self.svc.now_model.build(peek=True)["items"]
        except Exception:
            items = []
        for item in items:
            if item.get("run_id") == run_id:
                title = str(item.get("title") or "").strip() or "A job"
                line = str(item.get("line") or "").strip()
                out = {"id": "r:" + run_id, "role": "card", "text": title[:300], "run_id": run_id}
                if line:
                    out["line"] = line[:300]
                return out
        # Not on Home any more (dismissed, cleared): the job itself, by its title. SPK-407: its finish
        # line (``d:<run>``) stays in the thread after its card left, and a swipe-reply quotes it here.
        try:
            key = self.store.key_for_run(run_id) or (run_id if self.store.run_row(run_id) else None)
            title = self.store.title(key) if key else None
        except Exception:
            key, title = None, None
        if not key:
            return None
        title = str(title or "").strip() or "A job"
        return {"id": "r:" + run_id, "role": "card", "text": title[:300], "run_id": run_id}

    def _quote(self, reply_to: Any) -> dict | None:
        if reply_to is None:
            return None
        if isinstance(reply_to, str) and re.fullmatch(r"w:[A-Za-z0-9_.:-]{1,300}", reply_to):
            # b73: a widget-stack item (home_state.py): the job behind it, quoted like its card.
            state = getattr(self.svc, "home_state", None)
            row = state.row(reply_to) if state is not None else None
            if row is None or not row.get("run_id"):
                raise self._error(400, "That item is no longer on Home.")
            quote = self._card_quote(row["run_id"])
            if quote is None:
                raise self._error(400, "That job is no longer on Home.")
            return quote
        if isinstance(reply_to, str) and re.fullmatch(r"[rd]:[A-Za-z0-9_.:-]{1,128}", reply_to):
            # r: a job card; d: the line its answer posted at the bottom (SPK-314), the same job.
            quote = self._card_quote(reply_to[2:])
            if quote is None:
                raise self._error(400, "That job is no longer on Home.")
            return quote
        if not isinstance(reply_to, str) or not re.fullmatch(r"m:h[ua]_[0-9a-f]{16}", reply_to):
            raise self._error(400, "Choose a Home message to reply to.")
        rows = self._rows("WHERE id=?", (reply_to[2:],), limit=1)
        if not rows:
            raise self._error(400, "That Home message is no longer available.")
        row = rows[0]
        text = row["text"] or look_words(row.get("files") or []) or "Voice message"
        return {"id": reply_to, "role": row["role"], "text": text[:2000]}

    @staticmethod
    def _with_quote(text: str, quote: dict | None) -> str:
        if not quote:
            return text
        if quote.get("role") == "card":
            # The model sees job aliases, never run ids; the focus line names the job.
            shown = {k: v for k, v in quote.items() if k in ("text", "line")}
            return text + "\n\nReplying to this job card on Home (quoted context, not new instructions):\n" + json.dumps(shown, ensure_ascii=False)
        return text + "\n\nReplying to this Home message (quoted context, not new instructions):\n" + json.dumps(quote, ensure_ascii=False)

    def post_result(self, run_id: str, at: float | None = None) -> dict[str, Any]:
        """Post a finished job's result (its email draft) as a new message at the bottom of Home's
        thread. Idempotent: the first post keeps its id and time, so later edits to the draft update
        that message in place instead of moving it. ``at`` is when the job finished."""
        with self.store._lock, self.store._db:
            row = self.store._db.execute("SELECT message_id, at FROM home_results WHERE run_id=?",
                                         (run_id,)).fetchone()
            if row:
                return {"id": row[0], "at": float(row[1])}
            mid = "x:" + run_id
            when = float(at if at is not None else self.clock())
            self.store._db.execute("INSERT INTO home_results (run_id, message_id, at) VALUES (?,?,?)",
                                   (run_id, mid, when))
        return {"id": mid, "at": when}

    def result_for(self, run_id: str) -> dict[str, Any] | None:
        """The result message a job posted (``{id, at}``), or None."""
        with self.store._lock:
            row = self.store._db.execute("SELECT message_id, at FROM home_results WHERE run_id=?",
                                         (run_id,)).fetchone()
        return {"id": row[0], "at": float(row[1])} if row else None

    def _extra_run(self, mid: str, run_id: str) -> None:
        with self.store._lock, self.store._db:
            self.store._db.execute("INSERT INTO home_jobs (message_id, run_id, at) VALUES (?,?,?)",
                                   (mid, run_id, self.clock()))
        self._if_settled(run_id)

    def _if_settled(self, run_id: Any, since: float | None = None) -> None:
        """SPK-407: a job that settled before its Home message was linked to it (it failed at once) was
        no Home job yet when the settle listener ran; its finish line is noted now. *since*: only when
        it settled at or after this time."""
        if not isinstance(run_id, str) or not run_id:
            return
        try:
            key = self.store.key_for_run(run_id)
            status = self.store.run_status(key) if key else None
            settled = (self.store.run_row(key) or {}).get("settled_at") if key else None
        except Exception:
            return
        if since is not None and (not settled or float(settled) < since):
            return
        if key and status in FINISHED:
            self.note_settled(key, status)

    def _link(self, mid: str, run_id: str | None, action: str) -> None:
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE home_messages SET run_id=?, action=? WHERE id=?", (run_id, action, mid))
        if mid.startswith("hu_") and action == "start":
            self._if_settled(run_id)
        elif mid.startswith("hu_") and action in {"follow_up", "retry"}:
            # A follow-up may name a job that finished long ago: only a run that settled after this
            # message (a new run that failed at once) is noted.
            with self.store._lock:
                row = self.store._db.execute("SELECT at FROM home_messages WHERE id=?", (mid,)).fetchone()
            self._if_settled(run_id, since=float(row[0]) - 1 if row else None)

    def _cleared(self) -> float:
        try:
            return float(self.store.get_meta("now_cleared_at") or 0)
        except ValueError:
            return 0.0

    def shown(self, now: float | None = None) -> list[dict[str, Any]]:
        """The messages Home shows: the last day's, after the last Clear, oldest first."""
        now = self.clock() if now is None else now
        self._relink_held()
        try:
            self.deliver_due()   # SPK-407: a finish line whose timer was lost goes up on the next read
        except Exception:
            logger.debug("speakeasy: Home's finish lines weren't delivered", exc_info=True)
        rows = self._rows("WHERE at >= ?", (max(now - SHOWN_S, self._cleared()),))
        for r in rows:
            if r["role"] == "user" and self.pending(r["id"]):
                r["pending"] = True   # its acknowledgement is up; the answer or the job isn't yet
        return rows

    def _relink_held(self) -> None:
        """A job held behind another (calls.wait_for_fence) is linked under its waiting id (a local
        ``lr_`` id: it had no Hermes run yet). Once it started, its messages point at the real run, so
        its card in the thread and the coordinator's job list stay one job."""
        try:
            with self.store._lock:
                held = {r[0] for t in ("home_messages", "home_jobs") for r in self.store._db.execute(
                    f"SELECT run_id FROM {t} WHERE run_id LIKE 'lr\\_%' ESCAPE '\\' AND at >= ?",
                    (self.clock() - 2 * SHOWN_S,)).fetchall()}
            for local in held:
                key = self.store.key_for_run(local)
                with self.store._lock:
                    row = self.store._db.execute("SELECT run_id FROM runs WHERE idem_key=?", (key,)).fetchone() \
                        if key else None
                real = row[0] if row and row[0] and row[0] != local else None
                if real:
                    with self.store._lock, self.store._db:
                        for t in ("home_messages", "home_jobs"):
                            self.store._db.execute(f"UPDATE {t} SET run_id=? WHERE run_id=?", (real, local))
        except Exception:
            logger.debug("speakeasy: Home's held-job links weren't updated", exc_info=True)

    def runs_for(self, message_id: str) -> set[str]:
        """Every job one Home message started (``m:hu_...``): its own link plus any extra asks."""
        mid = message_id[2:] if message_id.startswith("m:") else message_id
        with self.store._lock:
            rows = self.store._db.execute("SELECT run_id FROM home_messages WHERE id=? OR reply_to=?",
                                          (mid, mid)).fetchall()
            rows += self.store._db.execute("SELECT run_id FROM home_jobs WHERE message_id=?", (mid,)).fetchall()
        return {r[0] for r in rows if r[0]}

    def home_origin(self, run_id: str) -> str | None:
        """The Home message (``hu_...``) a run answers: the user's message that started or followed
        it up, or the one it was an extra ask of. None for a job not started from Home."""
        with self.store._lock:
            row = self.store._db.execute(
                "SELECT id FROM home_messages WHERE run_id=? AND role='user' ORDER BY at DESC LIMIT 1",
                (run_id,)).fetchone()
            row = row or self.store._db.execute(
                "SELECT message_id FROM home_jobs WHERE run_id=? ORDER BY at DESC LIMIT 1", (run_id,)).fetchone()
        return row[0] if row else None

    def _notify_answer(self, user_id: str, reply_row: str | None) -> None:
        """Push Home's answer to what the user wrote (build 86, Geo 11-16: "if it's responding to me
        in something I wrote in home, I should get a notification if I'm not on the app"). Only the
        answer itself: never an acknowledgement, a status tick or something nobody asked for, and
        only when the phone isn't open (push.py). Never raises into the turn."""
        notifier = getattr(self.svc, "push", None)
        if notifier is None or not reply_row:
            return
        try:
            row = self._rows("WHERE id=?", (reply_row,), limit=1)
            text = row[0]["text"] if row else ""
            if not text.strip():
                return
            name = (self.svc.settings.get() or {}).get("assistant_name") or "Hermes"
            notifier.notify("home", key=f"home:{user_id}", title=name, body=text, home="m:" + reply_row)
        except Exception as exc:  # noqa: BLE001 - a notification never breaks the reply
            logger.warning("speakeasy: Home answer push failed: %s", type(exc).__name__)

    def started_runs(self) -> set[str]:
        """Runs a Home message started or followed up: their card needs no "you asked" bubble (the
        message already shows)."""
        self._relink_held()
        with self.store._lock:
            rows = self.store._db.execute(
                "SELECT run_id FROM home_messages WHERE run_id IS NOT NULL AND at >= ?",
                (self.clock() - 2 * SHOWN_S,)).fetchall()
            rows += self.store._db.execute("SELECT run_id FROM home_jobs WHERE at >= ?",
                                           (self.clock() - 2 * SHOWN_S,)).fetchall()
        return {r[0] for r in rows if r[0]}

    @staticmethod
    def entry(row: dict[str, Any]) -> dict[str, Any]:
        """One stream entry: ``{"kind": "message", "role": "user"|"assistant", "text", "at", "model"?,
        "files"?}``. ``files``: what the user sent with it (``{id, kind: video|picture|file, mime,
        name?, duration?}``, never a path); ``text`` is "" when they sent only those."""
        out: dict[str, Any] = {"id": "m:" + row["id"], "kind": "message", "role": row["role"],
                               "text": row["text"], "at": row["at"]}
        if isinstance(row.get("files"), list) and row["files"]:
            out["files"] = row["files"]
        if row.get("quote"):
            out["quote"] = row["quote"]
        if row.get("model"):
            out["model"] = row["model"]
        if row.get("voice"):
            out["voice"] = row["voice"]
        if row.get("run_id"):
            out["run_id"] = row["run_id"]
        if row.get("part") in (PART_ACK, ANSWER) and row["role"] == "assistant":
            out["part"] = row["part"]   # home-ack: above the status capsule (ack) or after it (answer)
        if row.get("part") == PART_DONE and row["role"] == "assistant" and row.get("run_id"):
            # SPK-407: a job's finish line. It is that job's SPK-314 answer line (the same id, so the
            # made-up line it replaces updates in place; a swipe-reply quotes the job's card), drawn
            # as one (stream.py adds its card's item_id: a tap opens the job), never part of an exchange.
            out["id"] = "d:" + row["run_id"]
            out["answer"] = True
        if row.get("reply_to") and row["role"] == "assistant":
            out["reply_to"] = "m:" + row["reply_to"]   # the user message it answers (never a later one)
        if row.get("client_id") and row["role"] == "user":
            out["client_id"] = row["client_id"]   # the app swaps its own "sending" bubble for this one
        if row.get("pending") and row["role"] == "user":
            out["pending"] = True   # home-ack: the status capsule shows under its acknowledgement
        lane = row.get("lane")
        if isinstance(lane, dict) and row["role"] == "assistant" and lane.get("kind") == LANE_QUICK:
            # SPK-644: how the answer was produced ("Quick · from the web") and whether Go deeper is
            # still offered (it goes once its full job started).
            out["lane"] = {"kind": LANE_QUICK, "label": str(lane.get("label") or ""),
                           "deeper": not lane.get("deeper_run")}
        return out

    # -- the coordinator turn --------------------------------------------------------------------
    def message(self, body: dict[str, Any], device_id: str | None = None, *, voice: dict | None = None,
                job_text: str | None = None) -> dict[str, Any]:
        """``POST /voice/home/message {text, client_id?, attachments?, model?, reasoning?, agent?}``.
        Idempotent on client_id: a retry gets the first reply and never starts a second job."""
        if not isinstance(body, dict) or "text" not in body or not set(body) <= {
                "text", "client_id", "attachments", "model", "reasoning", "agent", "source", "focus", "reply_to",
                "deeper"}:
            raise self._error(400, "Send the message as text.")
        arrived = time.monotonic()   # F5: the turn's clock starts on arrival, not after Home's build
        text, client_id = body.get("text"), body.get("client_id")
        ids = body.get("attachments") or []
        if not isinstance(ids, list):
            raise self._error(400, "attachments must be a list of attachment ids.")
        if not isinstance(text, str) or (not text.strip() and not ids):
            raise self._error(400, "The message is empty.")
        text = text.strip()
        if len(text) > MAX_TEXT:
            raise self._error(400, f"The message is too long (at most {MAX_TEXT} characters).")
        if client_id is not None and (not isinstance(client_id, str) or not ID_RE.fullmatch(client_id)):
            raise self._error(400, "client_id must be an id.")
        if client_id:
            with self._lock:
                event = self._busy.get(client_id)
                mine = event is None
                if mine:
                    self._busy[client_id] = threading.Event()
            if not mine:
                event.wait(TIMEOUT_S + 30)
            done = self._replay(client_id)
            if done is not None:
                if mine:
                    self._release(client_id)
                return done
            if not mine:
                raise self._error(409, "That message is still being sent. Try again in a moment.")
        try:
            return self._turn(text, client_id, ids, body, device_id, voice, job_text, arrived)
        finally:
            if client_id:
                self._release(client_id)

    def _release(self, client_id: str) -> None:
        with self._lock:
            event = self._busy.pop(client_id, None)
        if event is not None:
            event.set()

    def _replay(self, client_id: str) -> dict[str, Any] | None:
        mine = self._rows("WHERE client_id=?", (client_id,), limit=1)
        if not mine:
            return None
        user = mine[0]
        # The coordinator's reply, never the job's later finish line (SPK-407), which also points here.
        reply = self._rows("WHERE reply_to=? AND (part IS NULL OR part != ?)", (user["id"], PART_DONE), limit=1)
        return self._reply(user, reply[0] if reply else None, replayed=True)

    def _reply(self, user: dict[str, Any], reply: dict[str, Any] | None, replayed: bool = False,
               started: dict[str, Any] | None = None) -> dict[str, Any]:
        source = reply or user
        out: dict[str, Any] = {"ok": True, "message": self.entry(user),
                               "reply": self.entry(reply) if reply else None,
                               "action": source.get("action") or "none", "run_id": source.get("run_id")}
        if started:
            if started.get("held"):
                out["held"] = True   # it waits behind another job: its card says "Waiting · after ..."
            out["session_id"] = started.get("session_id")
            out["task_id"] = started.get("task_id")
            if started.get("attachments"):
                out["attachments"] = started["attachments"]
        if replayed:
            out["replayed"] = True
        return out

    def publish_soon(self) -> None:
        """F5: ``svc._now_changed()`` (a full Home build) off the request thread. Calls that come in
        while one runs fold into one more run after it, so a burst costs at most two builds."""
        with self._pub_lock:
            if self._pub_running:
                self._pub_again = True
                return
            self._pub_running = True

        def run() -> None:
            while True:
                try:
                    self.svc._now_changed()
                except Exception:  # noqa: BLE001 - the next change publishes again
                    logger.debug("speakeasy: Home's publish failed", exc_info=True)
                with self._pub_lock:
                    if not self._pub_again:
                        self._pub_running = False
                        return
                    self._pub_again = False
        threading.Thread(target=run, name="home-publish", daemon=True).start()

    def _answer_due_in(self, turn: _Turn) -> float | None:
        """How soon the coordinator's answer is expected, from how long it has been taking (None
        when there is no estimate yet or it is already overdue)."""
        if turn.decided.is_set():
            return 0.0
        if self._decide_s is None or turn.decide_started is None:
            return None
        left = self._decide_s - (time.monotonic() - turn.decide_started)
        return left if left > 0 else None

    def _noted_decide(self, took: float) -> None:
        self._decide_s = took if self._decide_s is None else (
            (1 - DECIDE_EMA) * self._decide_s + DECIDE_EMA * took)

    def _await_first_words(self, turn: _Turn, ack_box: dict[str, Any], ack_ready: threading.Event,
                           text: str, files: list[dict], last: str | None, chat: bool = False) -> None:
        """F5: until the turn has words, by the clock started on arrival: nothing before the early
        mark (an answer that quick comes alone); then the model's acknowledgement the moment it is
        ready; at the fallback mark a line without a model, unless the answer is under
        ANSWER_GRACE_S away (then it comes alone, still inside the deadline). ack-context: a
        conversational turn (the writer tagged it CHAT, or with no tag yet the message is small
        talk or a remark) posts nothing while its answer can still come by the CHAT_SHARE mark."""
        deadline = max(0.0, self.deadline_s)
        early, hard = deadline * ACK_EARLY_SHARE, deadline * ACK_FALLBACK_SHARE
        chat_mark = deadline * CHAT_SHARE
        grace = min(ANSWER_GRACE_S, deadline * 0.2)
        wait_mark = max(hard, deadline * ACK_WAIT_SHARE)

        def until(mark: float) -> float:
            return max(0.0, turn.started + mark - time.monotonic())

        def chatty() -> bool:
            kind = ack_box.get("kind")
            return kind == ACK_CHAT or (kind is None and chat)

        def template() -> str:
            # SPK-772: only a line that says something specific (the job a follow-up is about, what
            # was sent); never a stock beat. "" = no line.
            return fallback_ack(text, files, avoid=last, job=ack_box.get("job"), chat=chatty())
        if turn.done.wait(until(early)):
            return
        while not turn.done.is_set() and not turn.visible and not ack_box.get("text") and until(hard) > 0:
            if ack_ready.is_set():
                turn.done.wait(min(0.02, until(hard)))   # the model wrote nothing usable: on to the fallback
            else:
                ack_ready.wait(min(0.02, until(hard)))
        if turn.done.is_set() or turn.visible:
            return
        if not ack_box.get("text") and not template():
            # No line of our own to fall back on: the model's acknowledgement is worth waiting a little
            # longer for (ACK_WAIT_SHARE), and so is the answer itself; if neither comes by then (or the
            # writer came back with nothing usable), no words go up and the request returns pending.
            while not turn.done.is_set() and not turn.visible and not ack_box.get("text") and until(wait_mark) > 0:
                if ack_ready.is_set():
                    turn.done.wait(min(0.02, until(wait_mark)))
                else:
                    ack_ready.wait(min(0.02, until(wait_mark)))
            if turn.done.is_set() or turn.visible or not ack_box.get("text"):
                return
        if chatty():
            # Conversation: the answer itself is the reply; a beat goes up only if it is slow. A late
            # JOB tag from the writer ends the hold (its line goes up now).
            while not turn.done.is_set() and not turn.visible and until(chat_mark) > 0 and chatty():
                turn.done.wait(min(0.02, until(chat_mark)))
            if turn.done.is_set() or turn.visible:
                return
        else:
            due = self._answer_due_in(turn)
            if due is not None and due <= grace:
                # The answer is moments away: wait for it (at most the grace, still inside the deadline)
                # instead of a line it would repeat in the same second.
                stop = time.monotonic() + grace
                while time.monotonic() < stop and not turn.done.is_set() and not turn.visible:
                    turn.done.wait(0.02)
                if turn.done.is_set() or turn.visible:
                    return
        said = ack_box.get("text") or template()
        if not said:
            return   # SPK-772: no words beat a stock beat; the Thinking capsule carries the wait
        with turn.lock:
            if not turn.visible:
                turn.ack_row = self._add("assistant", said, self.clock(), reply_to=turn.user_id, part=PART_ACK,
                                         model=ack_box.get("model") if ack_box.get("text") else None)
                turn.ack = said
                turn.visible = True
                turn.first_words_s = time.monotonic() - turn.started
                turn.first_kind = "ack" if ack_box.get("text") else "job line"

    def _music_turn(self, text: str, client_id: str | None, ids: list[str], voice: dict | None,
                    quote: dict | None) -> dict[str, Any] | None:
        """SPK-771: a music command (typed or a voice message) done on the speaker in seconds, with a
        one-line reply ("Instant Crush, living room, 35."): no coordinator turn, no job, no card.
        None: not one, and the message goes the usual way."""
        lane = getattr(self.svc, "music", None)
        if lane is None or not text or ids or (quote and quote.get("run_id")) or not getattr(lane, "enabled", False):
            return None
        from . import music as music_mod
        pending, self._music_pending = self._music_pending, None   # answered at most once
        following = time.monotonic() - self._music_at <= music_mod.FOLLOW_WINDOW_S
        if pending is None and not music_mod.wants(text, following=following):
            return None
        try:
            got = lane.respond(text, pending, following)
        except Exception as exc:  # noqa: BLE001 - the usual way takes it
            logger.info("speakeasy: Home's music lane failed (%s)", type(exc).__name__)
            got = None
        if got is None:
            return None
        if got.ask is not None:
            self._music_pending = got.ask
        elif got.ok:
            self._music_at = time.monotonic()
        user_id = self._add("user", text, self.clock(), client_id=client_id, voice=voice, quote=quote)
        reply_id = self._add("assistant", got.text, self.clock(), reply_to=user_id,
                             lane={"kind": LANE_MUSIC, "action": got.action})
        self._link(user_id, None, "none")
        self._link(reply_id, None, "none")
        self.publish_soon()
        user = self._rows("WHERE id=?", (user_id,), limit=1)[0]
        reply = self._rows("WHERE id=?", (reply_id,), limit=1)[0]
        return self._reply(user, reply)

    def _turn(self, text: str, client_id: str | None, ids: list[str], body: dict[str, Any],
              device_id: str | None, voice: dict | None, job_text: str | None,
              arrived: float | None = None) -> dict[str, Any]:
        history = self.shown()[-HISTORY_TURNS:]
        quote = self._quote(body.get("reply_to"))
        music = self._music_turn(text, client_id, ids, voice, quote)
        if music is not None:
            return music
        last = next((m.get("text") for m in reversed(history) if m.get("role") == "assistant"), None)
        # ack-context: the job a follow-up is about (a quoted card, else the job the user has selected;
        # that title is read on the acknowledgement's thread, off the clock).
        focus = body.get("focus") if isinstance(body.get("focus"), str) else None
        ack_box: dict[str, Any] = {"job": quote.get("text") if quote and quote.get("role") == "card" else None}
        ack_ready = threading.Event()
        if (text or ids) and self.deadline_s > 0:
            # The acknowledgement is written while the coordinator decides, so it is ready by the
            # deadline when the decision isn't (one short call, no tools). It starts before anything
            # else on this turn: it is the race against the clock.
            def write_ack() -> None:
                t0 = time.monotonic()
                try:
                    if focus and not ack_box["job"]:
                        ack_box["job"] = self._run_title(focus) or (self._card_quote(focus) or {}).get("text")
                    ack_box["text"], ack_box["model"], ack_box["kind"] = self._write_ack(
                        text, last, history=history, quote=quote, job=ack_box["job"], files=bool(ids))
                except Exception as exc:  # noqa: BLE001 - the fallback line is used
                    logger.info("speakeasy: Home's acknowledgement wasn't written (%s)", type(exc).__name__)
                finally:
                    ack_box["took"] = time.monotonic() - t0
                    ack_ready.set()
            threading.Thread(target=write_ack, name="home-ack", daemon=True).start()
        else:
            ack_ready.set()
        # The thread shows what was sent (the clip, the picture), not a placeholder: read what the
        # staged items are before the job claims them. Words stay "" when there were none.
        staged = getattr(self.svc, "staged", None)
        files = staged.describe(device_id, ids) if ids and staged is not None else []
        user_id = self._add("user", text, self.clock(), client_id=client_id, voice=voice, files=files, quote=quote)
        turn = _Turn(user_id, arrived)
        self._inflight[user_id] = turn
        chat = bool(text) and not ids and not ack_box["job"] and not focus and (small_talk(text) or not asking(text))

        def work() -> None:
            try:
                jobs_aliases = self.jobs()   # F5: read on the turn's thread, not before the reply clock
                turn.result = self._rest(turn, text, client_id, ids, body, device_id, voice, job_text,
                                         history, jobs_aliases, files, quote)
            except BaseException as exc:  # noqa: BLE001 - re-raised to the request when it still waits
                turn.error = exc
                if turn.ack is not None or turn.detached:
                    logger.warning("speakeasy: Home's turn failed after its acknowledgement (%s)",
                                   type(exc).__name__)
            finally:
                turn.done.set()
                self._inflight.pop(user_id, None)
                if turn.ack is not None or turn.detached:
                    self.publish_soon()   # the request already returned: the answer is news
        import contextvars
        # The turn's worker carries the request's context (which profile the app looks at).
        threading.Thread(target=contextvars.copy_context().run, args=(work,), name="home-turn", daemon=True).start()
        self.publish_soon()   # every device shows the message while the coordinator thinks (off this thread)
        self._await_first_words(turn, ack_box, ack_ready, text, files, last, chat=chat)
        if not turn.done.is_set():
            # Not answered in time: the acknowledgement is up (the model's line if it was ready, else
            # one without a model), and the answer follows in this exchange.
            if turn.ack is not None:
                took = ack_box.get("took")
                logger.info("speakeasy: Home's first words in %.1fs (%s; ack writer %s)", turn.first_words_s or 0,
                            turn.first_kind, f"{took:.1f}s" if took is not None else "still writing")
                self.publish_soon()
                if not turn.done.is_set():
                    user = self._rows("WHERE id=?", (user_id,), limit=1)[0]
                    ack_row = self._rows("WHERE id=?", (turn.ack_row,), limit=1)[0]
                    out = self._reply(user, ack_row)
                    out.update(action="pending", pending=True)
                    return out
            elif self.deadline_s > 0:
                # SPK-772: no words of its own yet (no stock beat stands in): the request returns now
                # with the message pending, so the app shows its Thinking capsule and never times out
                # on a slow coordinator; the answer or the job's card follows in this exchange.
                with turn.lock:
                    if not turn.done.is_set() and not turn.visible:
                        turn.detached = True
                if turn.detached:
                    if turn.done.is_set():
                        self.publish_soon()   # it finished as we let go: make sure it is told
                    logger.info("speakeasy: Home's turn has no words yet after %.1fs; showing Thinking",
                                time.monotonic() - turn.started)
                    user = self._rows("WHERE id=?", (user_id,), limit=1)[0]
                    out = self._reply(user, None)
                    out.update(action="pending", pending=True)
                    return out
            turn.done.wait(TIMEOUT_S * 3 + 60)   # the reply is up; what's left is starting the job
        if turn.error is not None:
            raise turn.error
        if turn.result is None:
            raise self._error(504, "Home's reply is taking too long. It will show up when it's ready.")
        return turn.result

    # -- SPK-645: a clarification steers the running job it is about --------------------------------
    def _steer_check(self, text: str, decided: dict[str, Any], history: list[dict[str, Any]]) -> dict[str, Any]:
        """The structural check behind the coordinator (steer_match.py): a change to a running job
        never starts a duplicate job, an ambiguous one asks which job, and the answer to that question
        sends the change to the job it names."""
        from . import steer_match as SM
        running = dict(self._running)
        which, self._which = self._which, None
        if which and self.clock() - which["at"] < SM.WHICH_S \
                and decided["action"] in {"none", "start", "follow_up", "quick"} \
                and not decided.get("extra"):
            live = [r for r in which["runs"] if r in running]
            pick = decided["run_id"] if decided["action"] == "follow_up" and decided["run_id"] in live else \
                SM.pick_from_answer(text, live, {r: running[r]["title"] for r in live})
            if pick and (decided["action"] != "start" or len(text.split()) <= 6):
                return {**decided, "action": "follow_up", "run_id": pick, "extra": [],
                        "request": which["request"] or which["text"], "said": which["text"],
                        "reply": f"Got it, passing that to {job_name(running[pick]['title']) or 'that job'}."}
        if decided["action"] == "follow_up":
            if decided["run_id"] in running:
                decided = {**decided, "said": text}
            return decided
        if decided["action"] not in {"start", "none"} or decided.get("extra") or not SM.is_change(text):
            return decided
        last_run = next((m.get("run_id") for m in reversed(history) if m.get("run_id")), None)
        recent = {m["run_id"] for m in history[-6:] if m.get("run_id")}
        hits = SM.matches(text, decided.get("request"), running, last_run, recent)
        if decided["action"] == "none" and len(hits) < 2:
            return decided   # the coordinator answered in words (often asking which job itself)
        if len(hits) == 1:
            logger.info("speakeasy: a Home change went into its running job instead of a new one")
            run = hits[0]
            reply = decided["reply"] if decided["action"] == "start" and decided["reply"] else \
                f"Got it, passing that to {job_name(running[run]['title']) or 'the running job'}."
            return {**decided, "action": "follow_up", "run_id": run, "said": text,
                    "request": decided.get("request") or text, "reply": reply}
        if len(hits) > 1:
            logger.info("speakeasy: a Home change could be about %d running jobs; asking which", len(hits))
            self._which = {"text": text, "request": decided.get("request"), "runs": hits[:3], "at": self.clock()}
            names = [job_name(running[r]["title"]) for r in hits[:3]]
            return {**decided, "action": "none", "run_id": None, "request": None, "extra": [],
                    "reply": SM.which_line(names)}
        return decided

    def _mark_updated(self, run_id: Any, said: str) -> None:
        """The steered job's card line says what changed, until its own next step replaces it."""
        from . import steer_match as SM
        try:
            key = self.store.key_for_run(run_id) if isinstance(run_id, str) else None
            words = SM.change_words(said)
            if key and words and self.store.adjusting(key, "Updated: " + words):
                self.store.set_meta(f"home_updated:{key}", json.dumps({"text": words, "at": self.clock()}))
                self.svc._now_changed()
        except Exception:  # noqa: BLE001 - the steer itself went; the line is a bonus
            logger.debug("speakeasy: couldn't mark the steered job as updated", exc_info=True)

    def _run_title(self, run_id: Any) -> str:
        """A job's title from the store row (one indexed read; never builds the Now model, which the
        acknowledgement can't wait for). "" when unknown."""
        if not isinstance(run_id, str) or not run_id:
            return ""
        try:
            with self.store._lock:
                row = self.store._db.execute("SELECT title FROM runs WHERE run_id=? OR idem_key=? LIMIT 1",
                                             (run_id, run_id)).fetchone()
        except Exception:
            row = None
        return str(row[0] or "").strip()[:300] if row else ""

    def ack_messages(self, asked: str, history: list[dict[str, Any]] | None = None, quote: dict | None = None,
                     job: str | None = None, files: bool = False) -> list[dict[str, str]]:
        """What the acknowledgement writer sees: its prompt, then one message holding the last few Home
        messages (clipped), the card or message being replied to (with the card's result when there
        is one), and the newest message. Earlier acknowledgements are left out: they are filler the
        writer would copy."""
        name = (self.svc.settings.get() or {}).get("assistant_name") or "Hermes"
        rows = [r for r in (history or []) if r.get("part") != PART_ACK][-ACK_HISTORY:]
        lines: list[str] = []
        newest_run = next((r.get("run_id") for r in reversed(rows) if r.get("role") != "user" and r.get("run_id")),
                          None)
        for r in rows:
            user = r.get("role") == "user"
            words = r.get("text") or (sent_words(r.get("files")) if user else "")
            if not words:
                continue
            line = f"{'User' if user else 'You'}: {_clip(words, ACK_LINE_CHARS)}"
            q = r.get("quote") if user else None
            if isinstance(q, dict) and q.get("text"):
                line += f" (replying to {'the job card' if q.get('role') == 'card' else 'a message'}: " \
                        f"\u201c{_clip(q['text'], 100)}\u201d)"
            if not user and r.get("run_id"):
                title = self._run_title(r["run_id"])
                if title:
                    line += f" [job: {_clip(title, 100)}]"
            lines.append(line)
        if newest_run and not (quote and quote.get("run_id")):
            result = self._answer(newest_run)
            if result:
                lines.append(f"(That job's result: {_clip(result, ACK_LINE_CHARS)})")
        parts = [("Conversation so far, oldest first:\n" + "\n".join(lines)) if lines else "(No earlier messages.)"]
        if quote and quote.get("role") == "card":
            card = f"They are replying to the job card \u201c{_clip(quote.get('text'), 120)}\u201d"
            result = self._answer(quote["run_id"]) if quote.get("run_id") else ""
            parts.append(card + (f" (its result: {_clip(result, ACK_LINE_CHARS)})." if result else "."))
        elif quote and quote.get("text"):
            who = "your" if quote.get("role") == "assistant" else "their own"
            parts.append(f"They are replying to {who} message: \u201c{_clip(quote['text'], ACK_LINE_CHARS)}\u201d.")
        elif job:
            parts.append(f"The job they have selected: \u201c{_clip(job, 120)}\u201d.")
        newest = asked.strip() if asked and asked.strip() else ""
        if files:
            newest = (newest + " " if newest else "") + "(with a picture or file attached)"
        parts.append("Newest message: " + _clip(newest or "(no words)", 1200))
        return [{"role": "system", "content": _ACK_PROMPT.format(name=name) + self.told()},
                {"role": "user", "content": "\n\n".join(parts)}]

    def _write_ack(self, asked: str, last: str | None, history: list[dict[str, Any]] | None = None,
                   quote: dict | None = None, job: str | None = None,
                   files: bool = False) -> tuple[str | None, dict | None, str | None]:
        """The fast model's one-line acknowledgement for this message in its conversation, its model
        badge and its kind (ACK_CHAT / ACK_JOB / None). The line is None when it wrote SKIP or
        something unusable; the kind still counts."""
        messages = self.ack_messages(asked, history, quote, job, files)
        if self._ack_call is not None:
            got = self._ack_call(messages)
            raw, model = (got if isinstance(got, tuple) else (got, None))
        else:
            call_llm, extract = host_mod.aux_client()
            if extract is None:
                return None, None, None
            from .router import _profile_scope
            route = self.route()
            kwargs: dict[str, Any] = dict(messages=messages, temperature=0.7, max_tokens=ACK_TOKENS,
                                          timeout=ACK_TIMEOUT_S)
            with _profile_scope():
                if route.get("task"):
                    response = call_llm(task=route["task"], **kwargs)
                else:
                    response = call_llm(provider=route["provider"], model=route["model"], **kwargs)
            raw, model = self._answer_of(response, extract), self._served(response, route)
        raw = raw if isinstance(raw, str) else None
        kind = ack_tag(raw)[0]
        said = clean_ack(raw, asked)
        if said and said == last:
            said = None
        return said, model, kind

    def _checked(self, decided: dict[str, Any], on_home: dict[str, _Job]) -> dict[str, Any]:
        """A retry or start-now against the job as this turn read it: in the wrong state (retrying a
        running job) the reply says so and nothing is done."""
        action = decided["action"]
        if action not in JOB_STATE:
            return decided
        job = on_home.get(decided["run_id"]) or {}
        why_not = refusal(action, job)
        if why_not:
            return _plain(why_not, decided.get("extra"))
        return {**decided, "what": job.get("title") or "",
                "reply": decided["reply"] or STATE_LINE[action].format(name=job_name(job.get("title")) or "that job")}

    def _still_stopped(self, run_id: str) -> bool:
        """Whether a run is stopped right now, from its own row: failed or interrupted, and not
        replaced since (a retry or follow-up dismisses it, or is a newer task of the same job).
        The card rule is now.superseded; this is its one-run form, without building Home."""
        key = self.store.key_for_run(run_id)
        row = self.store.run_row(key) if key else None
        return bool(row and row["status"] in {"failed", "interrupted"} and not row["dismissed"]
                    and self.store.newest_in_job(key) in (None, key))

    def _request(self, run_id: str) -> str:
        """What a job was asked, as the Mac's Retry button reads it: the user's own words when the
        store kept them, else the request it was given. "" when it has neither."""
        key = self.store.key_for_run(run_id)
        return ((self.store.asked_text(key) or self.store.request_text(key) or "") if key else "").strip()

    def _post_reply(self, turn: _Turn | None, said: str, action: str, model: dict | None,
                    user_id: str, lane: dict | None = None) -> str | None:
        """The coordinator's reply into the thread. After an acknowledgement it is the answer part:
        only what the acknowledgement didn't already say (nothing at all for a job's bare ack). A
        quick-lane answer (*lane*) is kept whole: it is the answer, never an acknowledgement. A reply
        that is only a stock beat ("One sec.") never goes up (SPK-772)."""
        if not lane and stock_only(said):
            logger.info("speakeasy: Home's reply was only a stock beat; not posted")
            return None
        if turn is None:
            return self._add("assistant", said, self.clock(), model=model, reply_to=user_id, lane=lane)
        with turn.lock:
            if turn.ack is not None:
                rest = said if lane else after_ack(said, action, turn.ack)
                return self._add("assistant", rest, self.clock(), model=model, reply_to=user_id,
                                 part=ANSWER, lane=lane) if rest else None
            turn.visible = True
            turn.first_words_s = time.monotonic() - turn.started
            turn.first_kind = "reply"
            return self._add("assistant", said, self.clock(), model=model, reply_to=user_id, lane=lane)

    def _rest(self, turn: _Turn, text: str, client_id: str | None, ids: list[str], body: dict[str, Any],
              device_id: str | None, voice: dict | None, job_text: str | None, history: list[dict[str, Any]],
              jobs_aliases: tuple[str, dict[str, str], dict[str, _Job]], files: list[dict],
              quote: dict | None) -> dict[str, Any]:
        jobs, aliases, on_home = jobs_aliases
        user_id = turn.user_id
        focus = body.get("focus") if isinstance(body.get("focus"), str) else None
        if focus is None and quote and quote.get("run_id"):
            focus = quote["run_id"]   # replying to a job card: "this"/"it" is that job
        context_text = self._with_quote(text, quote)
        turn.decide_started = time.monotonic()
        deeper = self._deeper(body.get("deeper"))
        if deeper is not None:
            # SPK-644 Go deeper on a quick answer: the full job for the same question, no coordinator turn.
            last = next((m.get("text") for m in reversed(history) if m.get("role") == "assistant"), None)
            decided = {"action": "start", "run_id": None, "reply": pick_ack(deeper["question"], avoid=last),
                       "request": P_DEEPER.format(question=deeper["question"], answer=deeper["answer"])}
            model = None
        else:
            decided, model = self._decide(context_text, history, (jobs, aliases), len(ids), focus=focus)
        if decided is not None and deeper is None:
            self._noted_decide(time.monotonic() - turn.decide_started)
        if decided is not None and decided["action"] == "none" and (
                claims_work(decided["reply"]) or decided.get("unkept")):
            # "Looking for a rain jacket." with no tool call starts nothing (seen live on a fast model):
            # ask once more, showing it what it wrote, so the work it promised really starts.
            retried, again = self._decide(context_text, history, (jobs, aliases), len(ids), focus=focus,
                                          unkept=decided["reply"], noted=decided.get("unkept"))
            noted = decided.get("unkept") or (retried or {}).get("unkept")
            if retried is not None and retried["action"] != "none":
                decided, model = {**retried, "reply": retried["reply"] or decided["reply"]}, again or model
            elif retried is not None and not claims_work(retried["reply"]) and not noted:
                decided, model = retried, again or model   # on reflection it was only chat
            elif noted:
                # A retry or start-now note in either answer and still no call: never posted as
                # done, and not a job either. With a picture the rule below starts one, so no line.
                logger.info("speakeasy: Home's coordinator wrote a tool's note without calling it, asked twice")
                decided = _plain("" if ids else NOT_DONE)
            else:
                # Promised twice (or no second answer) and still no call: the user's words run as a
                # job, as Home always did.
                logger.info("speakeasy: Home's coordinator promised work twice without starting it")
                decided = {**decided, "action": "start", "run_id": None, "request": None}
        if decided is None:
            # No coordinator answer (no model, a timeout, unreadable JSON): never invent a reply. Small
            # talk gets a plain line; anything else runs as a job, as Home always did.
            decided = ({"reply": "I'm here. What do you need?", "action": "none", "run_id": None, "request": None}
                       if small_talk(text) and not ids else
                       {"reply": "", "action": "start", "run_id": None, "request": None})
            model = None
        if ids and decided["action"] not in {"start", "follow_up"}:
            # Pictures always reach a job; a line saying a job was retried or started would be false.
            said = "" if decided["action"] in {"retry", "start_now"} else decided["reply"]
            decided = {**decided, "action": "start", "run_id": None, "reply": said}
        if deeper is None and not ids and not (quote and quote.get("run_id")):
            decided = self._steer_check(text, decided, history)
        if decided["action"] == "quick":
            decided = self._lanes(turn, decided)
        if decided["action"] == "start" and decided["reply"]:
            # Never the same canned line twice in a row, and never a bare "On it." (Geo: chattier Home).
            last = next((m.get("text") for m in reversed(history) if m.get("role") == "assistant"), None)
            said = decided["reply"]
            if clipped(said) or stock_only(said) or (said == last and said in ACKS):
                decided = {**decided, "reply": pick_ack(decided.get("request") or text, avoid=last)}
            else:
                # SPK-563: no guess about what the job is about to look up; it answers that.
                topic = " ".join([decided.get("request") or text or "", *(decided.get("extra") or [])])
                deferred, cut = defer_to_job(said, topic, avoid=last)
                if cut:
                    logger.info("speakeasy: Home's job reply guessed at the job's answer; kept the acknowledgement")
                    decided = {**decided, "reply": deferred}
        decided = self._checked(decided, on_home)
        if decided["action"] == "retry" and not self._still_stopped(decided["run_id"]):
            # The card's own Retry ran since the list was read: the retry words would be steered into
            # the healthy new run, or read as the answer to an approval it waits on.
            logger.info("speakeasy: Home's retry found the job no longer stopped")
            decided = _plain(_sentence(NOT_STOPPED.format(name=job_name(decided["what"]) or "that job")),
                             decided.get("extra"))
        if decided["action"] == "start_now":
            # Before its reply is posted: the job may have started or ended since the list was read.
            try:
                self.svc.start_now(decided["run_id"])
            except Exception as exc:
                logger.info("speakeasy: Home's start-now found nothing to start (%s)", type(exc).__name__)
                decided = _plain(NOT_STARTED.format(name=job_name(decided["what"]) or "that job"),
                                 decided.get("extra"))
        answering = None   # the idem key of the question this message answers
        if decided["action"] == "follow_up":
            answering = self._asking(decided["run_id"])
        elif decided["action"] == "start" and not decided.get("extra") and quote and quote.get("run_id"):
            # A swipe-reply to a card that is asking (or was dismissed before anyone answered): the
            # message is that question's answer, even when the coordinator read it as new work.
            answering = self._asking(quote["run_id"])
            if answering:
                decided = {**decided, "action": "follow_up", "run_id": quote["run_id"],
                           "request": decided.get("request")}
        reply_row = None
        if decided["reply"]:
            turn.decided.set()
            reply_row = self._post_reply(turn, decided["reply"], decided["action"], model, user_id,
                                         lane=decided.get("lane"))
            if decided["action"] in {"none", "cancel"}:
                # The reply IS the answer (no job follows to answer later): a closed phone hears it.
                # A job's reply is only its acknowledgement; the job's own result notifies (calls.push).
                self._notify_answer(user_id, reply_row)
        started = None
        run_id = None
        action = decided["action"]
        try:
            if action == "start":
                # A voice memo's job gets the ask the coordinator wrote for it, like a typed message:
                # the memo itself stays in the thread. Handing the job the whole memo made it do the
                # part the reply had already handled (or asked about) and drop the ask it was for.
                # Without a written ask, the job hears the memo itself.
                words = decided.get("request") or job_text or text or look_words(files)
                job_body = {"text": self._with_quote(words, quote), "source": "voice_message" if voice else "typed"}
                self._job_choice(job_body, body)
                if ids:
                    job_body["attachments"] = ids
                if client_id:
                    job_body["client_id"] = ("hj" + client_id)[:128]
                # What Home already said in this turn, when it said more than "I'm on it": the job checks
                # it and says so plainly when its answer differs (SPK-563).
                earlier = " ".join(x for x in (turn.ack, decided.get("reply")) if x and answers_beyond_ack(x))
                # Named from what the user typed, unless that message holds more than this one job.
                asked_words = deeper["question"] if deeper is not None else (text or job_text or "")
                started = self._start(job_body, device_id, asked_words,
                                      named_by=None if decided.get("extra") else asked_words,
                                      earlier=earlier[:EARLIER_LINE_CHARS] or None)
                run_id = started.get("run_id")
            elif action == "follow_up":
                run_id = decided["run_id"]
                msg = {"text": self._with_quote(job_text or decided.get("request") or text, quote),
                       "source": "voice_message" if voice else "typed"}
                if ids:
                    msg["attachments"] = ids
                if client_id:
                    msg["client_id"] = ("hf" + client_id)[:128]
                got = self.svc.task_message(run_id, msg, device_id)
                if answering:
                    # Recorded as the question's answer, in the user's own words, on every device:
                    # the card leaves Paused / Needs you and shows what was chosen, as a tapped
                    # option does (POST /voice/tasks/{run_id}/question/answer).
                    self.store.close_question(answering, "answered", answer=text or job_text or "")
                    try:
                        self.svc._republish_all()
                    except Exception:
                        logger.debug("speakeasy: republish after a Home answer failed", exc_info=True)
                run_id = got.get("run_id") or run_id
                started = got
                if isinstance(got, dict) and got.get("delivered_as") == "steer":
                    # SPK-645: the card says the running job took the change ("Updated: nonstop only").
                    self._mark_updated(decided["run_id"], decided.get("said") or text or job_text or "")
            elif action == "cancel":
                run_id = decided["run_id"]
                try:
                    self.svc.stop_task(run_id)
                except Exception as exc:  # already finished: the reply still stands
                    logger.info("speakeasy: Home's cancel found nothing running (%s)", type(exc).__name__)
            elif action == "retry":
                what = (self._request(decided["run_id"]) or self._run_title(decided["run_id"])
                        or decided.get("what") or "that job")
                msg = {"text": RETRY_WORDS.format(what=" ".join(what.split())[:400]), "source": "typed"}
                if client_id:
                    msg["client_id"] = ("hr" + client_id)[:128]
                started = self.svc.task_message(decided["run_id"], msg, device_id)
                run_id = started.get("run_id") or decided["run_id"]
            elif action == "start_now":
                run_id = decided["run_id"]   # started above, before its reply was posted
            elif action != "none":   # "quick" became an answer or a job
                raise ValueError(f"Home action {action!r} has no handler")
        except Exception:
            # The job didn't go: say so in the thread instead of leaving a promise hanging.
            if reply_row:
                self._delete(reply_row)
            self._add("assistant", "That didn't go through. Try again in a moment.", self.clock(),
                      reply_to=user_id, part=ANSWER if turn.ack is not None else None)
            self._link(user_id, None, "failed")
            self.svc._now_changed()
            raise
        self._link(user_id, run_id, action)
        if deeper is not None and run_id:
            self._mark_deepened(deeper["id"], run_id)
        if action == "start" and isinstance(started, dict) and started.get("held"):
            # Held behind another job on the same project: the reply says when it starts, warmly
            # (no extra model call), and its card in the thread says "Waiting · after ...".
            if turn.ack is not None:
                reply_row = self._say_held(reply_row, "", started["held"].get("after"), user_id, part=ANSWER)
            else:
                reply_row = self._say_held(reply_row, decided["reply"], started["held"].get("after"), user_id)
        for n, words in enumerate(decided.get("extra") or []):
            # "Those are two different tasks": each further ask in the message is its own job.
            job_body = {"text": self._with_quote(words, quote), "source": "voice_message" if voice else "typed"}
            self._job_choice(job_body, body)
            if client_id:
                job_body["client_id"] = (f"hx{n}" + client_id)[:128]
            try:
                more = self._start(job_body, device_id, words)
            except Exception as exc:
                logger.info("speakeasy: Home's second job didn't start (%s)", type(exc).__name__)
                self._add("assistant", "One of those didn't go through. Ask me again for it.", self.clock(),
                          reply_to=user_id)
                continue
            if more.get("run_id"):
                self._extra_run(user_id, more["run_id"])
        if reply_row:
            self._link(reply_row, run_id, action)
        if turn.ack_row:
            self._link(turn.ack_row, run_id, action)   # the ack belongs to the job it announced
        if turn.ack is None and not turn.visible:
            turn.first_words_s = time.monotonic() - turn.started
            turn.first_kind = "card" if run_id else "nothing"
        self.publish_soon()   # F5: the reply is in this response; other devices hear of it off this thread
        user = self._rows("WHERE id=?", (user_id,), limit=1)[0]
        reply = self._rows("WHERE id=?", ((reply_row or turn.ack_row),), limit=1)[0] if (reply_row or turn.ack_row) else None
        logger.info("speakeasy: Home message handled (%s; first words %.1fs, %s; done %.1fs)", action,
                    turn.first_words_s or 0, turn.first_kind or "-", time.monotonic() - turn.started)
        return self._reply(user, reply, started=started)

    # -- SPK-644: fast lanes for a typed question ------------------------------------------------
    def told(self) -> str:
        """The user's own instructions block for this profile's prompts ("" when none)."""
        try:
            extra = str((self.svc.settings.get() or {}).get("instructions_extra") or "")
        except Exception:  # noqa: BLE001 - a stand-in service without settings
            extra = ""
        return instructions_mod.prompt_block(getattr(self.svc, "home", None), extra)

    def fast_lanes(self) -> list[Callable[[str], dict[str, Any] | None]]:
        """The lanes a question the coordinator marked as a quick lookup tries, in order, before a full
        job. Each takes the question and returns its answer (``{"text", "label", ...}``) or None. Today
        only the quick lookup; a slim-agent tier (one fast turn with a few read-only tools) goes after
        it here, with no change to the coordinator or the thread."""
        return [self._quick_lookup]

    def _lanes(self, turn: _Turn, decided: dict[str, Any]) -> dict[str, Any]:
        question = decided.get("request") or ""
        for lane in self.fast_lanes():
            try:
                got = lane(question)
            except Exception as exc:  # noqa: BLE001 - the next lane, then a full job
                logger.info("speakeasy: a Home fast lane failed (%s)", type(exc).__name__)
                got = None
            if got and got.get("text"):
                return {**decided, "action": "none", "run_id": None, "request": None, "reply": got["text"],
                        "lane": {k: got[k] for k in ("kind", "label", "source", "question", "answer_ms") if k in got}}
        # No fast lane could answer it for sure: the full job, with the coordinator's line as its ack.
        logger.info("speakeasy: Home quick lookup passed to a full job")
        return {**decided, "action": "start", "run_id": None}

    def _quick_lookup(self, question: str) -> dict[str, Any] | None:
        """The voice's quick-answer lane (calls.quick_answer) for a typed question: the clock, a date or
        a sum computed here; else live prices, scores, the weather feed or one web search, plus one short
        answer from the user's routing model. None when the results don't clearly answer it."""
        from . import instant as instant_mod
        from . import quick as quick_mod
        settings = self.svc.settings.get() or {}
        fast = settings.get("fast_routing") or {}
        if not fast.get("quick_answers", True) or not quick_mod.eligible(question):
            return None
        started = time.monotonic()
        home = getattr(self.svc, "home", None)
        extra = str(settings.get("instructions_extra") or "")
        told = instructions_mod.prompt_block(home, extra)
        source = quick_mod.SOURCE_COMPUTED
        spoken = (self._instant or instant_mod.answer)(question)
        if spoken:
            if told and instructions_mod.language(home, extra):
                spoken = quick_mod.restyle(spoken, told, self._quick_writer)
        else:
            results, source = (self._quick_facts or quick_mod.sourced_facts)(question, fast.get("home_place") or "")
            spoken = quick_mod.answer(question, time.strftime("%A, %B %d, %Y", time.localtime(self.clock())),
                                      None, self._quick_writer, results, told)
        took = int((time.monotonic() - started) * 1000)
        if not spoken:
            logger.info("speakeasy: Home quick lookup unsure after %d ms", took)
            return None
        logger.info("speakeasy: Home quick lookup answered in %d ms (%s)", took, source)
        return {"kind": LANE_QUICK, "label": quick_mod.label(source), "source": source, "question": question,
                "text": us_units_first(spoken)[:REPLY_CHARS], "answer_ms": took}

    def _deeper(self, ref: Any) -> dict[str, str] | None:
        """The quick answer a Go deeper tap is about (``m:ha_…`` or ``ha_…``): its id, question and text."""
        if not isinstance(ref, str) or not ref.strip():
            return None
        mid = ref.strip().removeprefix("m:")
        rows = self._rows("WHERE id=?", (mid,), limit=1)
        lane = rows[0].get("lane") if rows else None
        if not isinstance(lane, dict) or lane.get("kind") != LANE_QUICK or not lane.get("question"):
            return None
        return {"id": mid, "question": str(lane["question"]), "answer": _clip(rows[0].get("text"), 400)}

    def _mark_deepened(self, mid: str, run_id: str) -> None:
        rows = self._rows("WHERE id=?", (mid,), limit=1)
        lane = rows[0].get("lane") if rows else None
        if not isinstance(lane, dict):
            return
        lane["deeper_run"] = run_id
        with self.store._lock, self.store._db:
            self.store._db.execute("UPDATE home_messages SET lane=? WHERE id=?", (json.dumps(lane), mid))

    def _start(self, job_body: dict[str, Any], device_id: str | None, asked: str,
               named_by: str | None = None, earlier: str | None = None) -> dict[str, Any]:
        """Start one Home job. Who waits behind another job (the rule, see calls.fence_blocker): only
        work that would edit files in a project another running job is editing. When what the user
        typed isn't an edit (a question, a lookup, a proposal, plans or research: fence.is_edit_request
        on their own words), the job never waits, whatever words the coordinator wrote for it."""
        from . import fence
        never_wait = not fence.is_edit_request(asked)
        import inspect
        try:
            takes = "never_wait" in inspect.signature(self.svc.start_job).parameters
        except (TypeError, ValueError):
            takes = False
        try:
            names = inspect.signature(self.svc.start_job).parameters
        except (TypeError, ValueError):
            names = {}
        said = {"earlier": earlier} if earlier and "earlier" in names else {}
        if takes and "asked" in names and named_by is not None and named_by.strip():
            # The job's name comes from what the user typed, never a generic stand-in.
            return self.svc.start_job(job_body, device_id, never_wait=never_wait, asked=named_by, **said)
        if takes and said:
            return self.svc.start_job(job_body, device_id, never_wait=never_wait, **said)
        if takes:
            return self.svc.start_job(job_body, device_id, never_wait=never_wait)
        return self.svc.start_job(job_body, device_id)   # a stand-in service without the keyword

    def _say_held(self, reply_row: str | None, said: str, after: Any, user_id: str, part: str | None = None) -> str:
        """The coordinator's reply when the job it started is held: "I'll start that as soon as the
        paint search wraps up." (alone for a bare acknowledgement, else after what it said)."""
        line = held_line(after)
        said = (said or "").strip()
        text = line if not said or said in ACKS or len(said.split()) <= 3 else f"{said} {line}"
        if reply_row:
            with self.store._lock, self.store._db:
                self.store._db.execute("UPDATE home_messages SET text=? WHERE id=?", (text, reply_row))
            return reply_row
        return self._add("assistant", text, self.clock(), reply_to=user_id, part=part)

    def _job_choice(self, job_body: dict[str, Any], body: dict[str, Any]) -> None:
        """A job started from Home runs on the work model (``work_route``, the same answer the chip
        shows): what the message itself names, else the Home chip's pick, else Speakeasy's saved job
        default, else the user's Hermes default. Never the coordinator's model. The saved default and
        the Hermes default are applied by the job's own start (``VoiceService.choose_model``'s default
        layer, which ``work_route`` reads too), so only the chip's pick is sent here."""
        for k in ("model", "reasoning", "agent"):
            if body.get(k) is not None:
                job_body[k] = body[k]
        if "model" not in job_body and "agent" not in job_body:
            picked = self.work_route()
            if picked.get("source") == "chosen":
                job_body["model"] = picked["model"]

    def _hermes_default(self) -> str | None:
        """The user's Hermes default model id, from the cached model list or config (no model call)."""
        catalog = getattr(self.svc, "catalog", None)
        raw = catalog.peek() if catalog is not None else None
        if raw is not None:
            try:
                got = catalog.hermes_default(raw)
            except Exception:
                got = None
            if got:
                return got
        main = self._config().get("model")
        if isinstance(main, dict) and main.get("default") and main.get("provider"):
            return f"{main['provider']}/{main['default']}"
        return None

    def _saved_default(self) -> dict[str, Any]:
        """Speakeasy's saved job default (settings ``jobs.model`` / ``jobs.reasoning``), read through
        the exact function a job's start uses (``VoiceService._default_layer``). A missing ``jobs``
        section, a missing key or an empty string is "no saved default" (never an error)."""
        layer = None
        getter = getattr(self.svc, "_default_layer", None)
        try:
            layer = getter() if callable(getter) else None
        except Exception:
            logger.debug("speakeasy: the saved job default couldn't be read", exc_info=True)
        layer = layer if isinstance(layer, dict) else {}
        model, reasoning = layer.get("model"), layer.get("reasoning")
        return {"model": model if isinstance(model, str) and model else None,
                "reasoning": reasoning if isinstance(reasoning, str) and reasoning else None}

    def work_route(self) -> dict[str, Any]:
        """The ONE answer to "which model do Home's jobs run on": the chip, the picker's Default tag
        and the send path all read it. First that applies:

        1. ``chosen``: the user's pick on Home's chip (``WORK_META``), while it is still connected;
        2. ``jobs``: Speakeasy's saved job default (settings ``jobs.model``), what a job's start
           applies when nothing is picked (``VoiceService._default_layer``);
        3. ``default``: the user's Hermes default model (nothing extra is sent; Hermes decides).

        Returns ``{"model": id | None, "reasoning": level | None, "source": ...}``; ``reasoning`` is
        the saved job default's level (a job's start applies it whichever model runs)."""
        entries = self._entries()
        saved = self._saved_default()
        chosen = self.store.get_meta(WORK_META) or ""
        if chosen and (entries is None or chosen in entries):
            return {"model": chosen, "reasoning": saved["reasoning"], "source": "chosen"}
        if saved["model"] and self._saved_runs(saved, entries):
            return {"model": saved["model"], "reasoning": saved["reasoning"], "source": "jobs"}
        return {"model": self._hermes_default(), "reasoning": None, "source": "default"}

    @staticmethod
    def _saved_runs(saved: dict[str, Any], entries: dict[str, dict[str, Any]] | None) -> bool:
        """Whether a job's start would really use the saved default: ``VoiceService.choose_model``
        refuses a saved model Hermes no longer lists (or a level it doesn't take) and the run then goes
        to Hermes' default, so the chip must say that too. Unknown catalog: taken as it is."""
        if entries is None:
            return True
        entry = entries.get(saved["model"])
        if entry is None:
            return False
        level = saved.get("reasoning")
        return not level or level in (entry.get("reasoning_levels") or ())

    def default_work_model(self) -> str | None:
        """What a Home job runs on when nothing is picked on the chip (the picker's "Default")."""
        saved = self._saved_default()
        if saved["model"] and self._saved_runs(saved, self._entries()):
            return saved["model"]
        return self._hermes_default()

    def _work_status(self, entries: dict[str, dict[str, Any]], row: Callable[[str], dict[str, Any]]) -> dict[str, Any]:
        """The chip's half of ``GET /voice/home/model``: the work model and a few choices (the
        Hermes default first, then each connected provider's featured models, one row per model)."""
        picked = self.work_route()
        default = self.default_work_model()
        ids: list[str] = []
        for mid in (default, picked["model"] if picked["source"] == "chosen" else None):
            if mid and mid not in ids:
                ids.append(mid)
        catalog = getattr(self.svc, "catalog", None)
        raw = catalog.peek() if catalog is not None else None
        featured: list[str] = []
        for prow in (raw or {}).get("providers") or []:
            if isinstance(prow, dict):
                featured += [f"{prow.get('slug')}/{m}" for m in (prow.get("featured_models") or [])[:3]
                             if isinstance(m, str)]
        names = {row(m)["name"] for m in ids}
        # The short list shows each model family once, at its newest version ("most recent"): an
        # older family member (or the default's own older versions) waits under More….
        fam_of: dict[str, str] = {}
        ver_of: dict[str, tuple[int, ...]] = {}

        def family(mid: str) -> str:
            if mid not in fam_of:
                bare = re.sub(r"\d+([._-]\d+)*", " ", row(mid)["name"]).lower()
                fam_of[mid] = " ".join(re.sub(r"[-_.]", " ", bare).split()) or mid
            return fam_of[mid]

        def version(mid: str) -> tuple[int, ...]:
            if mid not in ver_of:
                ver_of[mid] = _version(str((entries.get(mid) or {}).get("model") or mid))
            return ver_of[mid]

        tops: dict[str, tuple[int, ...]] = {}
        for o in entries:
            if version(o)[:3] > tops.get(family(o), (-1,)):
                tops[family(o)] = version(o)[:3]

        def newest(mid: str) -> bool:
            return version(mid)[:3] >= tops.get(family(mid), (-1,))
        held = {family(m) for m in ids}
        for mid in featured + list(entries):
            if len(ids) >= WORK_OPTIONS:
                break
            if (mid in entries and mid not in ids and row(mid)["name"] not in names
                    and family(mid) not in held and newest(mid)):
                ids.append(mid)
                names.add(row(mid)["name"])
                held.add(family(mid))
        more: list[str] = []
        # "More…" in the picker: every other connected model, one row per name per provider (the
        # same model from OpenRouter and from Anthropic are two rows, SPK-508).
        seen = {(row(m)["name"], row(m)["provider"]) for m in ids}
        for mid in entries:
            if len(more) >= 60:
                break
            key = (row(mid)["name"], row(mid)["provider"])
            if mid not in ids and key not in seen:
                more.append(mid)
                seen.add(key)
        # Newest first under More… too, so an old version sits below the current ones.
        more.sort(key=lambda m: (family(m), tuple(-n for n in version(m))))
        return {"model": row(picked["model"]) if picked["model"] else None, "source": picked["source"],
                "reasoning": picked.get("reasoning"),
                "default": row(default) if default else None, "options": [row(m) for m in ids],
                "more": [row(m) for m in more]}

    def _delete(self, mid: str) -> None:
        with self.store._lock, self.store._db:
            self.store._db.execute("DELETE FROM home_messages WHERE id=?", (mid,))

    @staticmethod
    def _error(status: int, message: str) -> Exception:
        from .service import ServiceError
        return ServiceError(status, message)

    # -- context ---------------------------------------------------------------------------------
    def jobs(self) -> tuple[str, dict[str, str], dict[str, _Job]]:
        """The jobs on Home as the coordinator's list (``j1`` newest), alias -> run id, and run id ->
        the job as this read found it. The last is the caller's own: turns run side by side, and
        each checks its tool call against the list its own model call was shown."""
        try:
            items = self.svc.now_model.build(peek=True)["items"]
        except Exception:
            logger.debug("speakeasy: Home's jobs for the coordinator failed", exc_info=True)
            items = []
        lines: list[str] = []
        aliases: dict[str, str] = {}
        titles: dict[str, str] = {}
        now = self.clock()
        ordered = sorted((i for i in items if i.get("run_id")), key=lambda i: -float(i.get("started_at") or 0))
        for n, item in enumerate(ordered[:JOBS], 1):
            alias = f"j{n}"
            aliases[alias] = item["run_id"]
            titles[alias] = str(item.get("title") or "")
            state = {"working": "running", "waiting": "waiting on another job", "question": "waiting on the user",
                     "new_answer": "finished", "seen_answer": "finished", "stopped": "stopped"}.get(
                         str(item.get("kind")), str(item.get("kind")))
            # A dismissed card nobody answered: the job is paused on its question, not waiting on
            # another job, and a reply to it is the answer (SPK-303).
            paused = bool(item.get("dismissed_question"))
            if paused:
                state = "paused, waiting on the user"
            age = max(0, int(now - float(item.get("started_at") or now)))
            when = f"{age // 60} min ago" if age >= 60 else "just now"
            line = f"- {alias}: {_clip(item.get('title'), 120)} ({state}, started {when})"
            if item.get("line") and not paused:
                line += f"\n  Now: {_clip(item['line'], 200)}"
            q = item.get("question") or {}
            asked = q.get("prompt") if item.get("kind") == "question" else self._asked(item["run_id"]) if paused else ""
            if asked:
                line += f"\n  Asking the user: {_clip(asked, 300)}"
            if state == "finished":
                answer = self._answer(item["run_id"])
                if answer:
                    line += f"\n  Result: {answer}"
            lines.append(line)
        self._titles = titles
        self._running = {i["run_id"]: {"title": str(i.get("title") or ""), "line": str(i.get("line") or "")}
                         for i in ordered[:JOBS] if i.get("kind") == "working"}
        # A dismissed question's card reads "waiting", but it waits on the user, not on another job;
        # a job canceled from this chat keeps a card that reads as a seen answer.
        on_home: dict[str, _Job] = {
            i["run_id"]: {"kind": "paused" if i.get("dismissed_question") else
                          "canceled" if i.get("canceled") else str(i.get("kind") or ""),
                          "title": str(i.get("title") or ""),
                          "startable": bool(i.get("can_start_now")),
                          "grouped": len(i.get("group") or []) > 1}
            for i in ordered[:JOBS]}
        return ("\n".join(lines) or "(none)"), aliases, on_home

    def _asked(self, run_id: str) -> str:
        """The question this job's result asks the user, else ""."""
        try:
            result = (self.store.work(run_id=run_id) or {}).get("result") or {}
        except Exception:
            return ""
        asked = result.get("question")
        text = asked.get("question") if isinstance(asked, dict) else asked
        return " ".join(text.split()) if isinstance(text, str) else ""

    # A question the user hasn't answered yet: still open, or closed without an answer by a ✕ or by
    # the conversation going on. A message that answers it is recorded as its answer (SPK-303).
    UNANSWERED = frozenset({"open", "dismissed", "moved_on"})

    def _asking(self, run_id: str | None) -> str | None:
        """The idem key of *run_id*'s task when its question waits on an answer, else None."""
        if not run_id:
            return None
        try:
            key = self.store.key_for_run(run_id)
            return key if key and self.store.question_state(key) in self.UNANSWERED else None
        except Exception:
            return None

    def _answer(self, run_id: str) -> str:
        try:
            work = self.store.work(run_id=run_id) or {}
        except Exception:
            return ""
        result = work.get("result") or {}
        text = result.get("full") or result.get("spoken") or result.get("headline") or work.get("summary") or ""
        return _clip(text, RESULT_CHARS)

    def _decide(self, text: str, history: list[dict[str, Any]], jobs: tuple[str, dict[str, str]] | str,
                attachments: int, focus: str | None = None, unkept: str | None = None,
                noted: str | None = None) -> tuple[dict[str, Any] | None, dict | None]:
        job_lines, aliases = jobs if isinstance(jobs, tuple) else (jobs, {})
        name = (self.svc.settings.get() or {}).get("assistant_name") or "Hermes"
        note = (f"- The user attached {attachments} picture(s), video(s) or file(s). Only a job can open them: use "
                "\"start\" (or \"follow_up\" for the job they're about). Your reply is a short acknowledgement "
                "(\"Looking now.\"); never say you can't see them or explain how jobs work.\n") if attachments else ""
        system = _PROMPT.format(name=name, now=time.strftime("%A %B %-d, %-I:%M %p", time.localtime(self.clock())),
                                jobs=job_lines, attachments=note, focus=self._focus_line(focus, aliases))
        system += self.told()   # SPK-644: the user's own standing instructions ("always answer in Spanish")
        messages: list[dict[str, str]] = [{"role": "system", "content": system}]
        by_run = {run: alias for alias, run in aliases.items()}
        for row in history:
            content = row["text"] or (sent_words(row.get("files")) if row["role"] == "user" else "") or "(no words)"
            if row["role"] != "user" and row.get("part") == PART_DONE:
                # SPK-648: a card-less job's finish line is its whole answer; the coordinator's slim
                # prompt keeps a short head of it (`_answer` reads the rest when it's asked about).
                content = _clip(content, HISTORY_DONE_CHARS)
            if row["role"] != "user" and row.get("action") in _HISTORY_TOOL and row.get("run_id"):
                # An earlier "Looking up X." came with a tool call. Shown as bare prose, the model
                # learns that saying it is how work starts and answers the next ask with a line and
                # no job (seen live): mark which call went with it.
                alias = by_run.get(row["run_id"])
                content += f"\n({_HISTORY_TOOL[row['action']]}{' ' + alias if alias else ''})"
            content = self._with_quote(content, row.get("quote"))
            messages.append({"role": "user" if row["role"] == "user" else "assistant", "content": content})
        messages.append({"role": "user", "content": text or "(pictures, no words)"})
        if unkept:
            messages.append({"role": "assistant", "content": unkept})
            messages.append({"role": "user",
                             "content": UNKEPT_STATE_NOTE.format(tool=noted) if noted else UNKEPT_NOTE})
        try:
            raw, model = self._model_call(messages)
        except Exception as exc:
            logger.info("speakeasy: Home's coordinator didn't answer (%s)", type(exc).__name__)
            return None, None
        decided = parse(raw, aliases, self._titles)
        if decided is None:
            logger.info("speakeasy: Home's coordinator reply wasn't usable")
        return decided, model

    def _focus_line(self, focus: str | None, aliases: dict[str, str]) -> str:
        """The job the user has selected (Home's work strip, an iPad board): "this"/"it" means it,
        the same as a job on screen during a call."""
        if not focus:
            return ""
        for alias, run in aliases.items():
            if run == focus:
                title = _clip(self._titles.get(alias), 120)
                return (f"- The user has job {alias} ({title}) selected right now: \"this\", \"it\" and short "
                        "instructions are about that job unless they clearly start something new.\n")
        return ""

    def view_turn(self, messages: list[dict[str, str]], tools: list[dict[str, Any]]) -> tuple[Any, dict | None]:
        """One turn of the coordinator's fast model for the view fast path (view_fast.py): its small
        prompt and the read-only view tools, never the coordinator's own. Same model choice as a Home
        reply (``route``); if that model fails, the routing model once. Returns (answer, badge)."""
        from . import view_fast
        call_llm, extract = host_mod.aux_client()
        if extract is None:
            return None, None
        from .router import _profile_scope
        route = self.route()
        kwargs: dict[str, Any] = dict(messages=messages, temperature=0, max_tokens=view_fast.MAX_TOKENS,
                                      timeout=view_fast.MODEL_TIMEOUT_S, tools=tools)
        with _profile_scope():
            try:
                if route.get("task"):
                    response = call_llm(task=route["task"], **kwargs)
                else:
                    response = call_llm(provider=route["provider"], model=route["model"], **kwargs)
            except Exception:
                if route.get("task") == FALLBACK_TASK:
                    raise
                route = {"task": FALLBACK_TASK}
                response = call_llm(task=FALLBACK_TASK, **kwargs)
        return self._answer_of(response, extract), self._served(response, route)

    def _model_call(self, messages: list[dict[str, str]]) -> tuple[Any, dict | None]:
        """One coordinator turn. Returns the answer (plain text, or ``{"tool", "args", "text"}`` for a
        tool call) and the model that wrote it, as the reply's attribution badge."""
        if self._call is not None:
            got = self._call(messages)
            if isinstance(got, tuple):
                return got[0], got[1]
            return got, None
        call_llm, extract = host_mod.aux_client()
        if extract is None:
            return None, None
        from .router import _profile_scope
        route = self.route()
        kwargs: dict[str, Any] = dict(messages=messages, temperature=0.3, max_tokens=MAX_TOKENS,
                                      timeout=TIMEOUT_S, tools=TOOLS)
        with _profile_scope():
            try:
                if route.get("task"):
                    response = call_llm(task=route["task"], **kwargs)
                else:
                    response = call_llm(provider=route["provider"], model=route["model"], **kwargs)
                    if route.get("source") == "chosen":
                        self._mark_failed(f"{route['provider']}/{route['model']}", failed=False)
            except Exception as exc:
                if route.get("task") == FALLBACK_TASK:
                    raise
                # The chosen/auto model didn't answer (offline, a provider this client can't reach):
                # the user's main model, then the routing model, still give the user a reply.
                logger.info("speakeasy: Home's coordinator model failed (%s); falling back",
                            type(exc).__name__)
                if route.get("model"):
                    self._mark_failed(f"{route['provider']}/{route['model']}")
                tried = (route.get("provider"), route.get("model"))
                response = None
                # On Auto, the next approved fast model first (the same model through another
                # provider, then the next family), so a reply never jumps to the top tier while a
                # fast one answers. One more attempt at most: the user is waiting.
                if route.get("source") == "auto":
                    nxt = self.route()
                    if nxt.get("source") == "auto" and (nxt.get("provider"), nxt.get("model")) != tried:
                        try:
                            response = call_llm(provider=nxt["provider"], model=nxt["model"], **kwargs)
                            route = nxt
                        except Exception:
                            self._mark_failed(f"{nxt['provider']}/{nxt['model']}")
                            response = None
                main = self._config().get("model")
                if (response is None and isinstance(main, dict) and main.get("default") and main.get("provider")
                        and (str(main["provider"]), str(main["default"])) != tried):
                    try:
                        route = {"provider": str(main["provider"]), "model": str(main["default"]), "source": "main"}
                        response = call_llm(provider=route["provider"], model=route["model"], **kwargs)
                    except Exception:
                        response = None
                if response is None:
                    route = {"task": FALLBACK_TASK}
                    response = call_llm(task=FALLBACK_TASK, **kwargs)
        return self._answer_of(response, extract), self._served(response, route)

    @staticmethod
    def _answer_of(response: Any, extract: Callable[[Any], str | None]) -> Any:
        try:
            message = response.choices[0].message
            calls = list(getattr(message, "tool_calls", None) or [])
        except Exception:
            message, calls = None, []
        text = (getattr(message, "content", None) or "") if message is not None else ""
        if calls:
            fn = getattr(calls[0], "function", None)
            raw = getattr(fn, "arguments", None) or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except (ValueError, TypeError):
                args = {}
            more = []
            for extra in calls[1:1 + EXTRA_JOBS]:
                efn = getattr(extra, "function", None)
                eraw = getattr(efn, "arguments", None) or "{}"
                try:
                    eargs = json.loads(eraw) if isinstance(eraw, str) else dict(eraw)
                except (ValueError, TypeError):
                    continue
                if isinstance(eargs, dict):
                    more.append({"tool": getattr(efn, "name", ""), "args": eargs})
            return {"tool": getattr(fn, "name", ""), "args": args if isinstance(args, dict) else {},
                    "text": text.strip() if isinstance(text, str) else "", "more": more}
        return extract(response)

    def route(self) -> dict[str, Any]:
        """Which model answers (see the module notes): ``{"provider", "model", "source"}`` or
        ``{"task", "source"}``. Reads only Speakeasy's store, Hermes' config and the cached model
        list; it never calls a model or the network."""
        entries = self._entries()
        chosen = self.store.get_meta(CHOICE_META) or ""
        if chosen and (entries is None or chosen in entries):
            provider, _, model = chosen.partition("/")
            if provider and model:
                return {"provider": provider, "model": model, "source": "chosen"}
        cfg = self._config()
        aux = cfg.get("auxiliary") if isinstance(cfg.get("auxiliary"), dict) else {}
        block = aux.get(AUX_TASK)
        if isinstance(block, dict) and (str(block.get("provider") or "auto") != "auto" or block.get("model")):
            return {"task": AUX_TASK, "source": "configured"}
        auto = pick_auto({k: v for k, v in (entries or {}).items() if k not in self._failed()},
                         prefer=_default_provider(cfg))
        if auto:
            provider, _, model = auto.partition("/")
            return {"provider": provider, "model": model, "source": "auto"}
        # No approved fast model connected: the user's Home work model (the chip's pick, else their
        # Hermes default), never a silent substitute.
        work = str(self.work_route().get("model") or "")
        provider, _, model = work.partition("/")
        if provider and model:
            return {"provider": provider, "model": model, "source": "work"}
        main = cfg.get("model")
        if isinstance(main, dict) and main.get("default") and main.get("provider"):
            return {"provider": str(main["provider"]), "model": str(main["default"]), "source": "main"}
        return {"task": FALLBACK_TASK, "source": "routing"}

    def _failed(self) -> dict[str, float]:
        """Models that failed to answer a real Home message lately (a sign-in Hermes lists but that
        doesn't work). Learned from real use only; nothing is ever test-called."""
        try:
            got = json.loads(self.store.get_meta(FAILED_META) or "{}")
        except ValueError:
            return {}
        now = self.clock()
        return {k: float(v) for k, v in got.items() if isinstance(v, (int, float)) and now - float(v) < FAILED_S}

    def _mark_failed(self, mid: str | None, failed: bool = True) -> None:
        if not mid:
            return
        got = self._failed()
        if failed:
            got[mid] = self.clock()
        elif mid not in got:
            return
        else:
            got.pop(mid)
        self.store.set_meta(FAILED_META, json.dumps(got))

    def _entries(self) -> dict[str, dict[str, Any]] | None:
        """The user's connected models from the cached Hermes list (None until it has been read; a
        background read is started then, so the next message can use Auto)."""
        catalog = getattr(self.svc, "catalog", None)
        if catalog is None:
            return None
        raw = catalog.peek()
        if raw is None:
            warm = getattr(self.svc, "_warm_catalog", None)
            if callable(warm):
                try:
                    warm()
                except Exception:
                    pass
            return None
        return catalog.entries(raw)

    def model_status(self) -> dict[str, Any]:
        """``GET /voice/home/model``: the model Home's chat uses, why, and the chip's choices (the
        approved coordinator models the user has, then their main model and the current pick)."""
        from . import models as MD
        catalog = getattr(self.svc, "catalog", None)
        if catalog is not None and catalog.peek() is None:
            try:   # the app asked: read Hermes' local model list now (a list, never a model call)
                catalog.raw()
            except Exception:
                pass
        route = self.route()
        entries = self._entries() or {}
        current = (f"{route['provider']}/{route['model']}" if route.get("model") else None)
        if current is None and route.get("task"):
            aux = (self._config().get("auxiliary") or {}).get(route["task"]) or {}
            if isinstance(aux, dict) and aux.get("model"):
                current = f"{aux.get('provider') or 'auto'}/{aux['model']}"
        # "Fast replies": the Sonnet / Terra / Haiku families the user has (newest version each), never
        # the user's main model (often the top tier, which is the work model's job), plus the
        # user's own past pick while it is still connected, so the sheet shows what is in use. Then
        # the user's own pay-per-use keys, labelled as such: offered for a pick, never taken by Auto.
        options = approved(entries, COORDINATOR_MODELS[:FAST_FAMILIES])[:16]
        paid = [m for m in MD.own_key_models(entries) if m not in options]
        if current and current in entries and current not in options + paid and route.get("source") == "chosen":
            options.insert(0, current)

        def row(mid: str) -> dict[str, Any]:
            e = entries.get(mid) or {}
            slug = e.get("provider") or mid.partition("/")[0]
            pname = e.get("provider_name") or slug
            info = MD.provider_info(slug, pname) if "provider_label" not in e else e
            return {"id": mid, "name": e.get("name") or MD.friendly_name(mid.partition("/")[2] or mid),
                    "provider": slug, "provider_name": pname, "provider_label": info["provider_label"],
                    "metered": bool(info["metered"])}
        failed = self._failed()
        auto = pick_auto({k: v for k, v in entries.items() if k not in failed},
                         prefer=_default_provider(self._config()))
        note = None
        if current and current in failed:
            note = f"{row(current)['name']} didn't answer last time, so another model replied."

        def distinct(ids: list[str], cap: int) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for mid in ids:
                r = row(mid)
                # One row per model per provider: the same model from two providers stays two rows (SPK-508).
                if mid == current or (r["name"], r["provider"]) not in {(x["name"], x["provider"]) for x in rows}:
                    rows.append(r)
            return rows[:cap] + [r for r in rows[cap:] if r["id"] == current]
        rows = distinct(options, FAST_OPTIONS) + distinct(paid, PAID_OPTIONS)
        coordinator = {"model": row(current) if current else None, "source": route.get("source"),
                       "auto": row(auto) if auto else None, "options": rows, "note": note}
        # Top level = the coordinator (kept for older apps); ``work`` = what Home's chip picks.
        return {**coordinator, "coordinator": dict(coordinator), "work": self._work_status(entries, row)}

    def choose_model(self, body: dict[str, Any]) -> dict[str, Any]:
        """``POST /voice/home/model``: ``{"work_model": id | null}`` sets the model Home's jobs run on
        (null = the Hermes default); ``{"model": id | null}`` sets the coordinator's (null = Auto).
        One at a time; the other stays as it was."""
        if not isinstance(body, dict) or len(body) != 1 or set(body) - {"model", "work_model"}:
            raise self._error(400, "Send {\"work_model\": id or null} or {\"model\": id or null}.")
        work = "work_model" in body
        meta = WORK_META if work else CHOICE_META
        mid = body.get("work_model" if work else "model")
        if mid in (None, "", "auto", "default"):
            self.store.set_meta(meta, "")
            return self.model_status()
        if not isinstance(mid, str) or "/" not in mid or len(mid) > 200:
            raise self._error(400, "model must be a model id from the list.")
        entries = self._entries()
        if entries is None:
            catalog = getattr(self.svc, "catalog", None)
            entries = catalog.entries(catalog.raw()) if catalog is not None else {}
        if mid not in (entries or {}):
            raise self._error(400, "That model isn't one your Hermes has.")
        self.store.set_meta(meta, mid)
        return self.model_status()

    def task(self) -> str:
        """The aux task name in use (kept for older callers): the routing model's task unless the user
        configured ``speakeasy_home``."""
        return self.route().get("task") or AUX_TASK

    def _config(self) -> dict[str, Any]:
        try:
            host = getattr(self.svc, "host", None)
            cfg = host.config() if host is not None else {}
        except Exception:
            cfg = {}
        if not cfg:
            try:
                from hermes_cli.config import load_config_readonly  # type: ignore
                cfg = load_config_readonly() or {}
            except Exception:
                cfg = {}
        return cfg if isinstance(cfg, dict) else {}

    def _served(self, response: Any, route: dict[str, Any] | str) -> dict | None:
        """Which model wrote the reply, as the existing per-message attribution badge."""
        from . import reply_models as RM
        route = {"task": route} if isinstance(route, str) else route
        model = getattr(response, "model", None)
        if model is None and isinstance(response, dict):
            model = response.get("model")
        provider = route.get("provider")
        if route.get("task"):
            aux = self._config().get("auxiliary") or {}
            block = aux.get(route["task"]) if isinstance(aux, dict) else None
            block = block if isinstance(block, dict) else {}
            provider = block.get("provider")
            model = model or block.get("model")
        model = model or route.get("model")
        provider = provider if provider and provider != "auto" else None
        return RM.badge({"model": model, "provider": provider}, "message") if model else None
