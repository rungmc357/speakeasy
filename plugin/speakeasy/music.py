"""Music on the instant lane (SPK-771): play, pause, skip and volume in seconds, never a full job.

"Play <song> in the living room at 35", "pause the music in the office", "next song", "turn the
office down": these used to start a full Hermes job (half a minute or more, a card, a tracker row).
Here they are read in code, sent straight to the speaker and confirmed in one short line ("Instant
Crush, living room, 35."). Nothing is recorded as a job.

What it uses, all already set up in Hermes:
- Hermes' own Spotify tools (the ``spotify`` plugin's ``spotify_search`` / ``spotify_playback`` /
  ``spotify_devices``, called through Hermes' tool registry, so the user's own Spotify login is used
  and Speakeasy never holds a token) to find what to play and start it on a Spotify Connect speaker.
- Home Assistant media players (instant home control's own client, when it is on) for pause, play,
  skip and volume, and to tell which speaker is which room. Speakers are offered here whether or
  not they are ticked in home control's device list: that list is for lights, climate and fans
  (media players are never ticked by default) and a speaker is never a security device.

Rooms: a speaker is in a room when its Home Assistant area, its name or its entity id carries the
room's words ("office" for "Office Phantom"), or when the user told us once: when a room matches no
speaker, the lane asks "Which speaker is the living room: ...?" and remembers the answer.

Anything else goes on exactly as before (``None``): an ask that isn't music control right now
("find me a playlist for a dinner party and email it"), timing ("at 7", "tomorrow"), or playing
something specific when Spotify isn't set up in Hermes.
"""
from __future__ import annotations

import dataclasses
import difflib
import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from .home_control import TIMING, HomeAssistantError, offerable

logger = logging.getLogger(__name__)

ASK_WINDOW_S = 120          # an answer to "which speaker?" after this long is a new request
FOLLOW_WINDOW_S = 300       # "turn it up" this soon after a music command is about the music
SPOTIFY_CACHE_S = 20.0
STEP = 10                   # "turn it up/down" moves the volume this many points
MAX_CHOICES = 3
MAX_REQUEST = 200
ROOMS_META = "music_rooms"  # store meta: {"living room": {"name": ..., "entity_id": ..., "spotify": ...}}

# -- reading the ask ----------------------------------------------------------------------------------

_LEAD = (r"^\s*(?:(?:hey|ok|okay|so|um|uh|yo|and|also)[,\s]+)*(?:(?:can|could|would|will) you\s+|please\s+|"
         r"go ahead and\s+|let'?s\s+)?")
_PLAY = re.compile(_LEAD + r"(?:play|put on|throw on|queue up|blast|start playing)\b\s*(?P<rest>.*)$", re.I | re.S)
_PAUSE = re.compile(_LEAD + r"(?:pause|stop|kill|cut|turn off|shut off|silence)\b\s*(?P<rest>.*)$", re.I | re.S)
_RESUME = re.compile(_LEAD + r"(?:resume|unpause|keep playing|start (?:the )?music(?: again| back up)?|"
                     r"turn (?:the )?music (?:back )?on|play (?:it|the music) again)\b\s*(?P<rest>.*)$", re.I | re.S)
_NEXT = re.compile(_LEAD + r"(?:skip(?: (?:this|the|that))?(?: (?:song|track|one))?|next(?: (?:song|track|one))?|"
                   r"play (?:the )?next (?:song|track|one))\b\s*(?P<rest>.*)$", re.I | re.S)
_PREV = re.compile(_LEAD + r"(?:previous(?: (?:song|track))?|go back(?: a (?:song|track))?|last song|"
                   r"play (?:the )?(?:previous|last) (?:song|track)(?: again)?)\b\s*(?P<rest>.*)$", re.I | re.S)
_TURN = re.compile(_LEAD + r"(?:turn|crank|bring|set|put|change|raise|lower)\s+(?P<rest>.*)$", re.I | re.S)
_VOLUME_LEAD = re.compile(_LEAD + r"volume\b\s*(?P<rest>.*)$", re.I | re.S)

ROOM_WORDS = {"room", "office", "kitchen", "bedroom", "den", "bath", "bathroom", "living", "dining", "garage", "studio",
              "basement", "patio", "deck", "porch", "hall", "hallway", "upstairs", "downstairs", "nursery", "gym",
              "loft", "attic", "yard", "backyard", "pool", "guest", "family", "master", "lounge", "library", "kids",
              "everywhere", "house", "apartment", "terrace", "balcony", "garden", "closet", "laundry", "foyer"}
MUSIC_WORDS = re.compile(r"(?i)\b(?:music|song|songs|track|tracks|album|playlist|spotify|speakers?|volume|tunes|"
                         r"playback|audio|sound|it|this|that)\b")
# Never this lane: doing something with music beyond playing it, or a question. Kept narrow for
# "play ..." (song titles hold ordinary words: "Make You Feel My Love", "Video Games").
NOT_MUSIC = re.compile(
    r"(?i)\b(?:email|e-mail|send|text me|message|share|post|remind|schedule|find me|search for|look up|recommend|"
    r"suggest|compare|research|explain|voice memo|voice note|recording|chess)\b|\badd .{0,40}\bto\b|\?\s*$")
# ... and for "stop / turn / skip ...", which also fit work and other devices.
NOT_CONTROL = re.compile(
    r"(?i)\b(?:job|task|build|release|deploy|test|tests|timer|alarm|video|movie|film|episode|podcast|call|"
    r"lights?|lamps?|fans?|thermostat|heat|ac|tv|television|blinds?|shades?)\b")
_VOL_AT = re.compile(r"(?i)\s*(?:,\s*)?(?:at|to|on)?\s*(?:volume|vol|level)\s*(?:at|to|of)?\s*(?P<n>\d{1,3})\s*(?:%|percent)?\s*$"
                     r"|\s*(?:,\s*)?(?:at|to)\s+(?P<m>\d{1,3})\s*(?:%|percent)?(?:\s*(?:volume|vol))?\s*$"
                     r"|\s*(?:,\s*)?(?P<p>\d{1,3})\s*(?:%|percent)\s*(?:volume)?\s*$")
_ROOM = re.compile(r"(?i)\s+(?:in|on|through|over)\s+(?:the\s+|my\s+|our\s+)?(?P<room>[a-z0-9' \-]{2,40}?)"
                   r"(?:\s+(?:speakers?|room speaker))?\s*$")
_NOISE = re.compile(r"(?i)\s+(?:on|from|with|using)\s+spotify\s*$|\s+(?:for me|please|now|right now|again)\s*$")
_GENERIC = {"", "music", "some music", "something", "anything", "some tunes", "tunes", "songs", "some songs",
            "the music", "my music", "it", "that", "this", "something good", "a song", "some"}
_PAUSE_WHAT = _GENERIC | {"playing", "the song", "the speaker", "the speakers", "playback", "the playback", "spotify",
                          "the tunes", "the audio", "audio"}
GENRES = {"jazz", "lofi", "lo", "fi", "classical", "hip", "hop", "rap", "rock", "pop", "country", "house", "techno",
          "ambient", "chill", "chillout", "r&b", "rnb", "soul", "funk", "disco", "reggae", "blues", "metal", "indie",
          "folk", "edm", "electronic", "piano", "study", "focus", "sleep", "workout", "dinner", "party", "morning",
          "evening", "relaxing", "acoustic", "latin", "salsa", "bossa", "nova", "gospel", "punk", "grunge", "kpop",
          "k-pop", "afrobeats", "dance", "deep", "lounge", "instrumental", "christmas", "holiday", "summer", "vibes",
          "some", "music", "playlist", "radio", "mix", "songs", "tunes", "the", "a", "and", "for", "of", "old",
          "school", "90s", "80s", "70s", "60s", "00s", "classic", "soft", "upbeat", "mellow", "sad", "happy"}
ROOM_STOP = {"the", "my", "our", "room", "speaker", "speakers", "a", "of", "in", "on"}
YES = re.compile(r"(?i)^\W*(?:yes|yeah|yep|yup|correct|right|that's (?:it|right|the one)|it is|sure)\b")


@dataclasses.dataclass(frozen=True)
class Intent:
    action: str                 # play | pause | resume | next | previous | volume
    query: str = ""             # what to play ("" = carry on with what was playing)
    kind: str = "any"           # track | artist | album | playlist | any
    room: str = ""              # the room or speaker words the user said
    volume: int | None = None   # 0-100
    step: int = 0               # +STEP / -STEP for "turn it up/down"
    tail: str = ""              # "on we're going home": a room after on/over that may belong to the title


def _clean(text: str) -> str:
    return re.sub(r"[\s.!,;]+$", "", " ".join((text or "").split()))


# "at 35" is a volume, "at 7" / "at 7pm" a time: home control's timing check reads every "at <n>" as
# a time, so the volume clauses are taken out first and small bare numbers stay a time.
_VOL_ANY = re.compile(r"(?i)\b(?:at|to)\s+(?:volume\s+)?(?:\d{1,3}\s*(?:%|percent)|\d{1,3}\s*volume|(?:1[3-9]|[2-9]\d|100)\b(?!\s*(?:am|pm|:|o'clock)))"
                      r"|\bvolume\s+(?:at|to|of)?\s*\d{1,3}\b|\b\d{1,3}\s*(?:%|percent)")
_CLOCK = re.compile(r"(?i)\b\d{1,2}(?::\d\d)?\s*(?:am|pm|a\.m\.|p\.m\.)|\bo'clock\b")


def _timed(text: str) -> bool:
    return bool(_CLOCK.search(text) or TIMING.search(_VOL_ANY.sub(" ", text)))


def _vol(m: re.Match) -> int:
    return int(m.group("n") or m.group("m") or m.group("p"))


def _split_tail(rest: str) -> tuple[str, str, int | None, str]:
    """(what, room, volume, tail) from the end of an ask: "instant crush in the living room at 35 volume".
    *tail* is set when the room came after "on/over/through" (it may be part of a title instead)."""
    rest = " " + _clean(rest)
    volume = None
    rest = _NOISE.sub("", rest)
    m = _VOL_AT.search(rest)
    if m:
        volume, rest = _vol(m), " " + _clean(rest[:m.start()])
    rest = _NOISE.sub("", rest)
    room, tail = "", ""
    m = _ROOM.search(rest)
    if m:
        room = m.group("room").strip().lower()
        if room in {"repeat", "shuffle", "loop", "spotify", "a loop"}:
            room = ""
        else:
            if not re.match(r"(?i)\s+in\b", m.group(0)):
                tail = m.group(0).strip()
            rest = " " + _clean(rest[:m.start()])
    rest = _NOISE.sub("", rest)
    if volume is None:   # "... in the office at 35" puts the room first
        m = _VOL_AT.search(rest)
        if m:
            volume, rest = _vol(m), " " + _clean(rest[:m.start()])
    if volume is not None and not 0 <= volume <= 100:
        volume = None
    return _clean(rest), room, volume, tail


def _kind(query: str) -> tuple[str, str]:
    q = query.strip()
    low = q.lower()
    for pre, kind in (("the album ", "album"), ("album ", "album"), ("the playlist ", "playlist"), ("playlist ", "playlist"),
                      ("songs by ", "artist"), ("music by ", "artist"), ("something by ", "artist"),
                      ("some songs by ", "artist"), ("anything by ", "artist"), ("some ", "")):
        if low.startswith(pre):
            q, low = q[len(pre):].strip(), low[len(pre):].strip()
            if kind:
                return q, kind
            break
    if low.endswith(" playlist"):
        return q[:-len(" playlist")].strip(), "playlist"
    if low.endswith(" album"):
        return q[:-len(" album")].strip(), "album"
    words = re.findall(r"[a-z0-9&\-]+", low)
    if words and all(w in GENRES for w in words):
        return q, "playlist"
    return q, "any"


def parse(text: str) -> Intent | None:
    """The music command in plain words, read without a model. None when it isn't one this lane reads
    (a model may still read it, see ``MusicLane.respond``)."""
    text = _clean(text)
    if not text or len(text) > MAX_REQUEST or _timed(text):
        return None
    m = _RESUME.match(text)
    if m:
        _, room, volume, _ = _split_tail(m.group("rest"))
        return Intent("resume", room=room, volume=volume)
    m = _NEXT.match(text)
    if m:
        return Intent("next", room=_split_tail(m.group("rest"))[1])
    m = _PREV.match(text)
    if m:
        return Intent("previous", room=_split_tail(m.group("rest"))[1])
    m = _PAUSE.match(text)
    if m:
        what, room, _, _ = _split_tail(m.group("rest"))
        if what.lower() not in _PAUSE_WHAT:
            return None   # "stop the build", "turn off the lights": not music
        return Intent("pause", room=room)
    m = _PLAY.match(text)
    if m:
        what, room, volume, tail = _split_tail(m.group("rest"))
        query = "" if what.lower() in _GENERIC else what
        query, kind = _kind(query) if query else ("", "any")
        if query.lower() in _GENERIC:
            query = ""
        return Intent("play", query=query, kind=kind, room=room, volume=volume, tail=tail if query else "")
    m = _VOLUME_LEAD.match(text) or _TURN.match(text)
    if m:
        rest = m.group("rest")
        low = rest.lower()
        if m.re is _TURN and not re.search(r"\b(?:music|volume|speakers?|song|it|this|tunes)\b", low):
            return None
        if m.re is _TURN and re.match(r"(?i)(?:the\s+)?(?:music|it|this|speakers?)\s+(?:back\s+)?(?:off|on)\b", rest):
            after = re.sub(r"(?i)^.*?\b(?:off|on)\b", "", rest, count=1)
            return Intent("pause" if re.search(r"(?i)\boff\b", rest) else "resume", room=_split_tail(after)[1])
        step = STEP if re.search(r"\b(?:up|louder|higher|raise)\b", low) else (
            -STEP if re.search(r"\b(?:down|quieter|softer|lower)\b", low) else 0)
        cleaned = re.sub(r"(?i)\b(?:the\s+)?(?:music|volume|speakers?|song|it|this|tunes)\b|\b(?:up|down|louder|quieter|"
                         r"softer|higher|lower|a bit|a little|a touch|some)\b", " ", rest)
        cleaned = " ".join(cleaned.split())
        if m.re is _VOLUME_LEAD:
            cleaned = re.sub(r"^(?:at|to|of)?\s*(\d{1,3})(?:\s*(?:%|percent))?\b", r"to \1", cleaned)
        left, room, volume, _ = _split_tail(cleaned)
        if not room:   # "set the office volume to 25": the room sits before the number
            room = " ".join(w for w in re.findall(r"[a-z0-9']+", left.lower())
                            if w not in ROOM_STOP | {"to", "at", "by", "percent"} and not w.isdigit())
        if volume is None and not step:
            return None
        return Intent("volume", room=room, volume=volume, step=0 if volume is not None else step)
    return None


def wants(text: str, following: bool = False) -> bool:
    """Worth trying this lane: a music command, never work that merely mentions music ("find me a
    playlist for a dinner party and email it to Sam" stays a job). ``following``: right after a
    music command, so "turn it up" or "pause" is about the music."""
    text = _clean(text)
    if not text or len(text) > MAX_REQUEST or _timed(text) or NOT_MUSIC.search(text):
        return False
    intent = parse(text)
    if intent is None:
        return False
    if intent.action == "play":
        return True
    if NOT_CONTROL.search(text):
        return False
    if intent.action in {"pause", "resume"} and not (intent.room or MUSIC_WORDS.search(text) or following):
        # "stop" alone could mean anything; "pause" / "resume" alone are about the music
        return bool(re.match(r"(?i)^\W*(?:pause|resume|unpause)\W*$", text))
    if intent.action == "volume" and not (intent.room or following or
                                          re.search(r"(?i)\b(?:music|volume|speakers?|song|tunes)\b", text)):
        return False   # "turn it up" out of the blue: not clearly the music
    return True


# -- speakers ---------------------------------------------------------------------------------------

def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _words(text: str) -> set[str]:
    hay = set(re.findall(r"[a-z0-9]+", (text or "").lower()))
    return hay | {h[:-1] for h in hay if len(h) > 3 and h.endswith("s") and not h.endswith("ss")}


def _room_key(room: str) -> str:
    """'the Living Room speakers' -> 'living room': how a remembered room is stored and looked up."""
    return " ".join(w for w in re.findall(r"[a-z0-9']+", (room or "").lower())
                    if w not in {"the", "my", "our", "a", "of", "speaker", "speakers", "in", "on"})


@dataclasses.dataclass
class Speaker:
    name: str                       # what we call it out loud
    entity_id: str = ""             # Home Assistant media player
    spotify_id: str = ""            # Spotify Connect device
    spotify_name: str = ""
    kind: str = ""                  # Spotify's device type (Speaker, Computer, ...)
    area: str = ""
    state: str = ""                 # Home Assistant state (playing, paused, idle, off ...)
    active: bool = False            # Spotify's active device
    volume: int | None = None       # 0-100
    connect: bool = False           # Home Assistant lists Spotify Connect among its sources

    def words(self) -> set[str]:
        return _words(f"{self.name} {self.entity_id.split('.', 1)[-1]} {self.spotify_name} {self.area}")

    @property
    def playing(self) -> bool:
        return self.state == "playing"

    @property
    def awake(self) -> bool:
        """Something is loaded on it (playing or paused), or it is Spotify's current device."""
        return self.state in {"playing", "paused", "buffering"} or self.active


def merge(ha_states: list[dict[str, Any]], areas: dict[str, str], devices: list[dict[str, Any]]) -> list[Speaker]:
    """Home Assistant media players and Spotify Connect devices, one Speaker per physical speaker
    (matched by name: "Phantom Ultimate 98 dB" is media_player.phantom_ultimate_98_db)."""
    out: list[Speaker] = []
    for s in ha_states:
        eid = str(s.get("entity_id") or "")
        if not eid.startswith("media_player.") or not offerable(s) or s.get("state") == "unavailable":
            continue
        a = s.get("attributes") or {}
        vol = a.get("volume_level")
        out.append(Speaker(name=str(a.get("friendly_name") or eid).replace("&quot;", '"').strip()[:60], entity_id=eid,
                           area=areas.get(eid, ""), state=str(s.get("state") or ""),
                           volume=round(float(vol) * 100) if isinstance(vol, (int, float)) else None,
                           connect=any("spotify" in str(x).lower() for x in a.get("source_list") or [])))
    for d in devices:
        if not isinstance(d, dict) or not d.get("id") or d.get("is_restricted"):
            continue
        name = str(d.get("name") or "").strip()[:60]
        n = _norm(name)
        match = None
        for sp in out:
            if sp.spotify_id or not sp.entity_id:
                continue
            keys = {_norm(sp.name), _norm(sp.entity_id.split(".", 1)[-1])}
            if n in keys or any(len(k) >= 5 and len(n) >= 5 and (k in n or n in k) for k in keys):
                match = sp
                break
        vol = d.get("volume_percent")
        if match is None:
            match = Speaker(name=name)
            out.append(match)
        match.spotify_id, match.spotify_name, match.kind = str(d["id"]), name, str(d.get("type") or "")
        match.active = bool(d.get("is_active"))
        if isinstance(vol, int) and match.volume is None:
            match.volume = vol
    return out


def in_room(sp: Speaker, room: str) -> bool:
    want = _words(room) - ROOM_STOP
    return bool(want) and want <= sp.words()


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " or " + names[-1]


# -- replies ----------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Pending:
    """A question this lane asked ("Which speaker is the living room: ...?") and what it was for."""
    intent: Intent
    choices: tuple[str, ...]       # speaker names offered
    asked: str
    at: float = dataclasses.field(default_factory=time.monotonic)


@dataclasses.dataclass(frozen=True)
class Reply:
    ok: bool
    text: str
    ask: Pending | None = None     # text is a question; nothing played
    action: str = ""


def _title(name: str) -> str:
    """'Instant Crush (feat. Julian Casablancas)' -> 'Instant Crush'; "X - Single Version" -> "X"."""
    t = re.sub(r"\s*[\(\[](?:feat\.?|ft\.?|with|featuring|remaster|from)[^\)\]]*[\)\]]", "", name or "", flags=re.I)
    t = re.sub(r"\s+-\s+(?:.*(?:version|remaster(?:ed)?|edit|mix|live|mono|stereo)).*$", "", t, flags=re.I)
    return t.strip() or (name or "").strip()


def _place(intent: Intent, sp: Speaker) -> str:
    """Where, in the user's own words ("living room"), else the speaker's name."""
    room = " ".join(w for w in intent.room.split() if w.lower() not in {"speaker", "speakers"}).strip()
    return room.lower() if room else sp.name


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


# -- the lane ---------------------------------------------------------------------------------------

Spotify = Callable[[str, dict[str, Any]], Any]


class SpotifyFailed(Exception):
    pass


class MusicLane:
    """Reads a music ask, finds the speaker, does it, and says so in one line. One per profile."""

    def __init__(self, home: Any, spotify: Spotify | None,
                 plan_call: Callable[[list[dict[str, str]]], str | None] | None = None,
                 rooms_get: Callable[[], dict[str, Any]] | None = None,
                 rooms_set: Callable[[dict[str, Any]], None] | None = None,
                 spotify_ready: Callable[[], bool] | None = None):
        self.home = home
        self._spotify = spotify
        self._ready = spotify_ready
        self._plan_call = plan_call
        self._rooms_get = rooms_get or (lambda: {})
        self._rooms_set = rooms_set or (lambda rooms: None)
        self._lock = threading.Lock()
        self._devices: tuple[float, list[dict[str, Any]]] | None = None
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="speakeasy-music")

    # sources
    def _ha_on(self) -> bool:
        return self.home is not None and bool(getattr(self.home, "enabled", False))

    def spotify_on(self) -> bool:
        if self._spotify is None:
            return False
        try:
            return bool(self._ready()) if self._ready is not None else True
        except Exception:
            return False

    @property
    def enabled(self) -> bool:
        return self._ha_on() or self.spotify_on()

    def _sp(self, tool: str, args: dict[str, Any]) -> Any:
        assert self._spotify is not None
        got = self._spotify(tool, args)
        if isinstance(got, str):
            try:
                got = json.loads(got)
            except ValueError:
                got = {"text": got}
        if isinstance(got, dict) and got.get("error"):
            raise SpotifyFailed(str(got["error"])[:200])
        return got

    def _spotify_devices(self, fresh: bool = False) -> list[dict[str, Any]]:
        if not self.spotify_on():
            return []
        with self._lock:
            if not fresh and self._devices and time.monotonic() - self._devices[0] < SPOTIFY_CACHE_S:
                return self._devices[1]
        try:
            got = self._sp("spotify_devices", {"action": "list"})
        except Exception as exc:
            logger.info("speakeasy: music lane couldn't list Spotify devices (%s)", type(exc).__name__)
            return []
        devices = got.get("devices") if isinstance(got, dict) else None
        devices = [d for d in devices if isinstance(d, dict)] if isinstance(devices, list) else []
        with self._lock:
            self._devices = (time.monotonic(), devices)
        return devices

    def _ha_snapshot(self) -> tuple[list[dict[str, Any]], dict[str, str]]:
        if not self._ha_on():
            return [], {}
        try:
            snap = self.home.snapshot(fresh=True)
        except HomeAssistantError as exc:
            logger.info("speakeasy: music lane can't read Home Assistant (%s)", exc.kind)
            return [], {}
        return snap.states, dict(getattr(snap, "areas", {}) or {})

    def speakers(self) -> list[Speaker]:
        ha = self._pool.submit(self._ha_snapshot)
        devices = self._spotify_devices()
        states, areas = ha.result(timeout=10)
        return merge(states, areas, devices)

    # the ask
    def respond(self, request: str, pending: Pending | None = None, following: bool = False) -> Reply | None:
        """The one-line answer, or None to leave the ask to the rest of Speakeasy unchanged."""
        if not self.enabled:
            return None
        started = time.monotonic()
        try:
            if pending is not None and time.monotonic() - pending.at <= ASK_WINDOW_S and parse(request) is None:
                got = self._answer(request, pending)
                if got is not None:
                    return got
            if not wants(request, following=following):
                return None
            intent = parse(request) or self._model_intent(request)
            if intent is None:
                return None
            reply = self.run(intent)
        except Exception as exc:  # the instant lane never breaks an ask
            logger.warning("speakeasy: music lane failed (%s)", type(exc).__name__)
            return None
        if reply is not None:
            logger.info("speakeasy: music %s %s in %d ms", intent.action,
                        "asked" if reply.ask else ("done" if reply.ok else "answered"),
                        int((time.monotonic() - started) * 1000))
        return reply

    def _answer(self, request: str, pending: Pending) -> Reply | None:
        """Their answer to "Which speaker is the living room?": remembered, then done."""
        speakers = self.speakers()
        offered = [s for s in speakers if s.name in pending.choices]
        hits: list[Speaker] = []
        if len(offered) == 1 and YES.match(request or ""):
            hits = offered
        said = _words(request) - ROOM_STOP - {"one", "that", "it", "is", "the", "its", "speaker", "yes", "no"}
        if not hits and said:
            hits = [s for s in offered if said & (s.words() - ROOM_STOP)]
        if not hits and said:
            hits = [s for s in speakers if len(said & (s.words() - ROOM_STOP)) >= max(1, len(said) // 2)]
        if len(hits) != 1:
            return None
        sp = hits[0]
        if pending.intent.room:
            self.remember(pending.intent.room, sp)
        return self._do(pending.intent, sp)

    def remember(self, room: str, sp: Speaker) -> None:
        key = _room_key(room)
        if not key:
            return
        try:
            rooms = dict(self._rooms_get() or {})
            rooms[key] = {"name": sp.name, "entity_id": sp.entity_id, "spotify": sp.spotify_name}
            self._rooms_set(rooms)
        except Exception:
            logger.info("speakeasy: music lane couldn't remember a room")

    def _model_intent(self, request: str) -> Intent | None:
        if self._plan_call is None:
            return None
        messages = [{"role": "system", "content": MODEL_RULES}, {"role": "user", "content": request}]
        try:
            text = self._plan_call(messages)
        except Exception as exc:
            logger.info("speakeasy: music planner unavailable (%s)", type(exc).__name__)
            return None
        m = re.search(r"\{.*\}", text or "", re.S)
        try:
            data = json.loads(m.group(0)) if m else None
        except ValueError:
            data = None
        if not isinstance(data, dict) or data.get("action") not in {"play", "pause", "resume", "next", "previous", "volume"}:
            return None
        vol = data.get("volume")
        vol = int(vol) if isinstance(vol, (int, float)) and not isinstance(vol, bool) and 0 <= vol <= 100 else None
        step = {"up": STEP, "down": -STEP}.get(str(data.get("step") or "").lower(), 0)
        kind = str(data.get("kind") or "any").lower()
        return Intent(data["action"], query=str(data.get("query") or "").strip()[:120],
                      kind=kind if kind in {"track", "artist", "album", "playlist"} else "any",
                      room=str(data.get("room") or "").strip().lower()[:40], volume=vol, step=0 if vol is not None else step)

    # where
    def _remembered(self, room: str, speakers: list[Speaker]) -> Speaker | None:
        try:
            saved = (self._rooms_get() or {}).get(_room_key(room))
        except Exception:
            saved = None
        if not isinstance(saved, dict):
            return None
        for sp in speakers:
            if (saved.get("entity_id") and sp.entity_id == saved["entity_id"]) or \
                    (saved.get("spotify") and _norm(sp.spotify_name) == _norm(saved["spotify"])):
                return sp
        return next((sp for sp in speakers if sp.name == saved.get("name")), None)

    def _known_room(self, room: str, speakers: list[Speaker]) -> bool:
        return bool(self._remembered(room, speakers) or any(in_room(s, room) for s in speakers)
                    or (_words(room) & ROOM_WORDS))

    def _ask(self, intent: Intent, pool: list[Speaker], named: bool) -> Reply:
        """Which speaker the room is (or which one of several), naming the likeliest first."""
        others = [s for s in pool if not ((s.words() & ROOM_WORDS) - _words(intent.room))]
        pool = others or pool
        pool = sorted(pool, key=lambda s: (s.kind not in {"Speaker", ""}, not s.entity_id, s.name.lower()))
        speakers_only = [s for s in pool if s.kind in {"Speaker", ""}]
        if intent.room and not named and len(speakers_only) == 1:
            pool = speakers_only
        names = [s.name for s in pool[:MAX_CHOICES]]
        if intent.room and len(names) == 1:
            q = f"Is the {intent.room} speaker the {names[0]}?"
        elif intent.room and not named:
            q = f"Which speaker is the {intent.room}: {_listed(names)}?"
        else:
            q = f"Which speaker: {_listed(names)}?"
        return Reply(True, q, ask=Pending(intent, tuple(names), q))

    def _target(self, intent: Intent, speakers: list[Speaker], need_spotify: bool) -> Speaker | Reply | None:
        """The speaker the ask means, or a question / short reason as a Reply. None: pause them all."""
        usable = [s for s in speakers if s.spotify_id] if need_spotify else speakers
        if not usable:
            return Reply(False, "I can't see any speakers in Spotify right now." if need_spotify
                         else "I can't see any speakers right now.")
        controls = intent.action in {"pause", "next", "previous", "volume"}
        if intent.room:
            sp = self._remembered(intent.room, speakers)
            if sp is not None and (sp.spotify_id or not need_spotify):
                return sp
            named = [s for s in usable if in_room(s, intent.room)]
            if len(named) > 1:
                named = [s for s in named if s.awake] or named
            if len(named) == 1:
                sp = named[0]
                if controls and not sp.awake:
                    # "Pause the living room" when the player called Living Room is off: not it if
                    # another speaker is the one playing; else nothing to pause there.
                    live = [s for s in usable if s.awake and s is not sp]
                    if live:
                        return self._ask(intent, [sp] + live, named=False)
                    if intent.action == "pause":
                        return Reply(True, f"Nothing's playing in the {intent.room}.")
                return sp
            if need_spotify and not named:
                # The room's own Spotify speaker is there in Home Assistant but not in Spotify (asleep,
                # off the network): say so rather than offer the wrong speaker.
                asleep = [s for s in speakers if s.connect and not s.spotify_id and in_room(s, intent.room)]
                if asleep:
                    return Reply(False, f"The {asleep[0].name} isn't showing up in Spotify right now.")
            return self._ask(intent, named or usable, named=bool(named))
        live = [s for s in usable if s.playing] or [s for s in usable if s.active]
        if intent.action != "pause":
            live = live or [s for s in usable if s.awake]
        if len(live) == 1:
            return live[0]
        if intent.action == "pause":
            return None if live else Reply(True, "Nothing's playing right now.")
        if controls and not live:
            return Reply(True, "Nothing's playing right now.")
        pool = live or [s for s in usable if s.kind in {"Speaker", ""}] or usable
        if len(pool) == 1:
            return pool[0]
        return self._ask(intent, pool, named=True)

    def run(self, intent: Intent) -> Reply | None:
        spotify = self.spotify_on()
        if intent.action == "play" and intent.query and not spotify:
            return None   # finding a song needs Spotify; a full job may have another way
        speakers = self.speakers()
        if not speakers:
            return Reply(False, "I can't see any speakers right now.")
        if intent.tail and intent.room and not self._known_room(intent.room, speakers):
            # "play hold on we're going home": the "on ..." was the title, not a room
            intent = dataclasses.replace(intent, query=f"{intent.query} {intent.tail}", room="", tail="")
        need_spotify = intent.action == "play" and spotify and (bool(intent.query) or any(s.spotify_id for s in speakers))
        got = self._target(intent, speakers, need_spotify)
        if isinstance(got, Reply):
            return got
        if got is None:   # pause everything that's playing
            live = [s for s in speakers if s.playing] or [s for s in speakers if s.active]
            try:
                for sp in live:
                    self._pause(sp)
            except (HomeAssistantError, SpotifyFailed):
                return Reply(False, "That didn't go through. Nothing changed.")
            return Reply(True, "Paused everywhere." if len(live) > 1 else "Paused.", action="pause")
        return self._do(intent, got)

    # doing it
    def _ha(self, service: str, sp: Speaker, data: dict[str, Any] | None = None) -> None:
        self.home.client().call_service("media_player", service, {"entity_id": [sp.entity_id], **(data or {})})
        lock = getattr(self.home, "_lock", None)
        if lock is not None:
            with lock:
                self.home._snap = None   # states changed: home control re-reads next time

    def _via_ha(self, sp: Speaker) -> bool:
        return bool(sp.entity_id) and self._ha_on()

    def _pause(self, sp: Speaker) -> None:
        if self._via_ha(sp):
            self._ha("media_pause", sp)
        elif sp.spotify_id:
            self._sp("spotify_playback", {"action": "pause", "device_id": sp.spotify_id})

    def _set_volume(self, sp: Speaker, level: int) -> None:
        level = max(0, min(100, int(level)))
        if self._via_ha(sp):
            self._ha("volume_set", sp, {"volume_level": round(level / 100, 2)})
        elif sp.spotify_id:
            self._sp("spotify_playback", {"action": "set_volume", "volume_percent": level, "device_id": sp.spotify_id})
        sp.volume = level

    def _find(self, intent: Intent) -> tuple[str, str, str] | None:
        """(uri, what to say, kind) for what to play: a track, or an artist/album/playlist to play from."""
        q, kind = intent.query, intent.kind
        artist = None
        m = re.match(r"(?i)^(?P<t>.+?)\s+by\s+(?P<a>.+)$", q)
        if m and kind in {"any", "track", "album"}:
            q, artist, kind = m.group("t"), m.group("a"), ("album" if kind == "album" else "track")
        types = {"track": ["track"], "artist": ["artist"], "album": ["album"], "playlist": ["playlist"]}.get(
            kind, ["track", "artist", "album", "playlist"])
        got = self._sp("spotify_search", {"query": f"{q} artist:{artist}" if artist else q, "types": types, "limit": 5})
        got = got if isinstance(got, dict) else {}

        def items(kind_: str) -> list[dict[str, Any]]:
            box = got.get(kind_ + "s") or {}
            return [i for i in (box.get("items") or []) if isinstance(i, dict) and i.get("uri")]
        n = _norm(q)
        tracks, artists, albums, lists = items("track"), items("artist"), items("album"), items("playlist")
        if kind == "any":
            def close(a: str) -> bool:
                a = _norm(a)
                return bool(a) and (a == n or difflib.SequenceMatcher(None, a, n).ratio() >= 0.88)

            def lead(t: dict[str, Any]) -> str:
                names = [a.get("name", "") for a in t.get("artists") or [] if isinstance(a, dict)]
                return names[0] if names else ""
            artist_hit = next((a for a in artists if _norm(a.get("name", "")) == n), None)
            track_hit = next((t for t in tracks if close(_title(t.get("name", "")))), None)
            if artist_hit and (not track_hit or (tracks and _norm(lead(tracks[0])) == n)):
                # "play paper lanterns": the band (its own songs top the track results). A band that
                # shares a famous song's title loses to the song: "California Dreaming" is the song.
                return artist_hit["uri"], artist_hit.get("name", q), "artist"
            if track_hit:
                return track_hit["uri"], _title(track_hit.get("name", "")), "track"
            for pool, k in ((albums, "album"), (lists, "playlist")):
                for item in pool:
                    if close(item.get("name", "")):
                        return item["uri"], item.get("name", q), k
            if tracks:
                return tracks[0]["uri"], _title(tracks[0].get("name", "")), "track"
            for pool, k in ((artists, "artist"), (albums, "album"), (lists, "playlist")):
                if pool:
                    return pool[0]["uri"], pool[0].get("name", q), k
            return None
        pool = {"track": tracks, "artist": artists, "album": albums, "playlist": lists}[kind]
        if not pool:
            return None
        first = pool[0]
        if kind == "track":
            return first["uri"], _title(first.get("name", "")), "track"
        return first["uri"], first.get("name", q), kind

    def _do(self, intent: Intent, sp: Speaker) -> Reply:
        place = _place(intent, sp)
        where = f"in the {place}" if intent.room else f"on the {sp.name}"
        try:
            if intent.action == "play":
                said = ""
                if intent.query:
                    if not sp.spotify_id:
                        return Reply(False, f"The {sp.name} isn't showing up in Spotify right now.")
                    found = self._find(intent)
                    if found is None:
                        return Reply(False, f"I couldn't find {intent.query} on Spotify.")
                    uri, said, kind = found
                    args: dict[str, Any] = {"action": "play", "device_id": sp.spotify_id}
                    args["uris" if kind == "track" else "context_uri"] = [uri] if kind == "track" else uri
                    self._sp("spotify_playback", args)
                elif sp.spotify_id:
                    self._sp("spotify_playback", {"action": "play", "device_id": sp.spotify_id})
                elif self._via_ha(sp):
                    self._ha("media_play", sp)
                else:
                    return Reply(False, f"I can't start the {sp.name} from here.")
                if intent.volume is not None:
                    self._set_volume(sp, intent.volume)
                vol = f", {intent.volume}" if intent.volume is not None else ""
                said = " ".join(re.sub(r"[^\w\s'&.,:!?()\-/]", " ", said).split())   # no emoji read aloud
                text = f"{said}, {place}{vol}." if said else f"Playing {where}{vol}."
                return Reply(True, _cap(text), action="play")
            if intent.action == "pause":
                self._pause(sp)
                return Reply(True, f"Paused {where}.", action="pause")
            if intent.action == "resume":
                if self._via_ha(sp):
                    self._ha("media_play", sp)
                else:
                    self._sp("spotify_playback", {"action": "play", "device_id": sp.spotify_id})
                if intent.volume is not None:
                    self._set_volume(sp, intent.volume)
                return Reply(True, f"Playing again {where}.", action="resume")
            if intent.action in {"next", "previous"}:
                if self._via_ha(sp):
                    self._ha("media_next_track" if intent.action == "next" else "media_previous_track", sp)
                else:
                    self._sp("spotify_playback", {"action": intent.action, "device_id": sp.spotify_id})
                return Reply(True, f"{'Skipped' if intent.action == 'next' else 'Back one song'} {where}.",
                             action=intent.action)
            if intent.action == "volume":
                level = intent.volume
                if level is None:
                    level = (sp.volume if sp.volume is not None else 30) + intent.step
                level = max(0, min(100, int(level)))
                self._set_volume(sp, level)
                return Reply(True, f"{_cap(place)} at {level}.", action="volume")
        except HomeAssistantError as exc:
            from .home_control import _problem
            return Reply(False, f"That didn't go through: {_problem(exc)}")
        except SpotifyFailed as exc:
            return Reply(False, _spotify_problem(str(exc), sp))
        return Reply(False, "I couldn't do that one.")


def _spotify_problem(detail: str, sp: Speaker) -> str:
    low = detail.lower()
    if "premium" in low or "rejected this playback" in low:
        return "Spotify didn't take it: playing on a speaker needs Spotify Premium."
    if "authentication" in low or "login" in low or "log in" in low:
        return "Spotify needs you to sign in again in Hermes."
    if "device" in low or "player session" in low:
        return f"The {sp.name} isn't answering Spotify right now."
    return "Spotify didn't take that one."


MODEL_RULES = """Read one spoken music request and reply with JSON only:
{"action": "play|pause|resume|next|previous|volume|none", "query": "what to play, empty to carry on",
 "kind": "track|artist|album|playlist|any", "room": "the room or speaker words they said, else empty",
 "volume": number 0-100 or null, "step": "up|down|null"}
- "none" when it isn't a request to control music playing right now (finding, making, sending or
  scheduling something, a question, anything else).
- A genre or mood ("some jazz", "dinner music") is kind playlist. "turn it down" is volume with step down.
- Never invent a room, song or number they didn't say."""


def hermes_spotify(hermes_home: Any) -> tuple[Spotify, Callable[[], bool]]:
    """Hermes' own Spotify tools (the ``spotify`` plugin), called through Hermes' tool registry in this
    profile's scope: the user's own Spotify login, never a token Speakeasy holds. ``ready`` is false
    when the tools aren't loaded or nobody is logged in (checked at most once a minute)."""
    seen: dict[str, Any] = {"at": -1e9, "ok": False}

    def call(tool: str, args: dict[str, Any]) -> Any:
        from tools.registry import registry  # type: ignore
        from .settings import profile_scope
        with profile_scope(hermes_home):
            return registry.dispatch(tool, args)

    def ready() -> bool:
        if time.monotonic() - seen["at"] < 60:
            return bool(seen["ok"])
        ok = False
        try:
            from tools.registry import registry  # type: ignore
            from .settings import profile_scope
            entry = registry.get_entry("spotify_search")
            if entry is not None:
                with profile_scope(hermes_home):
                    ok = bool(entry.check_fn()) if entry.check_fn else True
        except Exception:
            ok = False
        seen.update(at=time.monotonic(), ok=ok)
        return ok
    return call, ready
