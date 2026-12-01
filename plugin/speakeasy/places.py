"""Where a messaging-platform chat lives: its channel, thread, topic or person (SPK-642).

A Hermes session's title is the topic of its latest conversation ("Fridge shelf life of tiramisu"),
which says nothing about WHERE the chat is: the Telegram topic "Life admin", the Discord thread
"#research › Q3 plan". Chats lead with that place and keep the title as the smaller line.

Sources, all Hermes' own records, read-only:
- ``sessions.origin_json`` in state.db (``chat_name``, ``chat_topic``, ``chat_type``, ``thread_id``,
  ``parent_chat_id``, ``auto_thread_created``). The NEWEST session of a chat/thread wins, so a renamed
  thread shows its latest name.
- ``config.yaml`` ``platforms.telegram.extra.dm_topics``: the user's fixed Telegram topics by thread id.
- ``channel_directory.json``: the gateway's directory (Discord channel names by id; Telegram topic
  names it learned). Its ``topic <id>`` placeholders are not names.

A chat with no name of its own (a Telegram topic Hermes names after the session, a Discord thread
Hermes auto-named from the title) gets no place name: the apps keep today's title there.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import re
import sqlite3
import threading
import unicodedata
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

PLATFORMS = ("telegram", "discord")
LABELS = {"telegram": "Telegram", "discord": "Discord"}
NAME_CHARS = 80
_PLACEHOLDER = re.compile(r"^topic \d+$", re.I)
_TRUNCATED = re.compile(r"(\.\.\.|…)\s*$")
_GROUP_TYPES = {"group", "supergroup", "channel", "forum"}
_DM_TYPES = {"dm", "private"}


@dataclasses.dataclass(frozen=True)
class Place:
    platform: str
    name: str | None      # what the row leads with ("Life admin", "#research › Q3 plan"); None = keep the title
    detail: str           # the small context line ("Telegram", "Discord · Acme")

    def fields(self) -> dict[str, Any]:
        """The chats API's fields (``platform`` always; the name only when the chat has one)."""
        out: dict[str, Any] = {"platform": self.platform, "place_detail": self.detail}
        if self.name:
            out["place_name"] = self.name
        return out

    @property
    def spoken(self) -> str | None:
        """How the voice says where something went: "Life admin on Telegram"."""
        return f"{self.name} on {LABELS.get(self.platform, self.platform.title())}" if self.name else None


def clean_name(text: Any) -> str:
    """A chat name as shown: one line, without the emoji users put in front of topic names
    (Speakeasy draws its own SF Symbol), clipped."""
    s = " ".join(str(text or "").split())
    while s and (unicodedata.category(s[0]) in {"So", "Sk", "Cf", "Mn", "Cs", "Co"} or s[0] in "\ufe0f\u200d\u20e3 "):
        s = s[1:]
    s = s.strip()
    return s if len(s) <= NAME_CHARS else s[:NAME_CHARS - 1].rstrip() + "…"


def _same(a: str | None, b: str | None) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()
    return bool(norm(a)) and norm(a) == norm(b)


def _discord_parts(chat_name: str) -> tuple[str, str, str]:
    """``Server / #channel / thread name`` → (server, #channel, thread). The thread's own name may
    hold " / "; a bare name (no ``#channel`` part) is the thread's (or channel's) name alone."""
    parts = [p.strip() for p in chat_name.split(" / ")]
    at = next((i for i, p in enumerate(parts) if p.startswith("#")), None)
    if at is None:
        return "", "", chat_name.strip()
    server = " / ".join(parts[:at])
    return server, parts[at], " / ".join(parts[at + 1:])


class Index:
    """Every Telegram/Discord session's place, built once per change of its inputs."""

    def __init__(self, places: dict[str, Place], names: dict[str, str]):
        self.places = places
        self._names = names   # session id → lowercased place name (search)

    def get(self, session_id: str) -> Place | None:
        return self.places.get(session_id)

    def matching(self, q: str, limit: int = 400) -> list[str]:
        """Sessions whose place name holds the query (search finds "life admin" chats)."""
        needle = " ".join(q.lower().split())
        if len(needle) < 2:
            return []
        return [sid for sid, name in self._names.items() if needle in name][:limit]


_lock = threading.Lock()
_cache: dict[str, tuple[Any, Index]] = {}


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _telegram_topics(hermes_home: Path) -> dict[tuple[str, str], str]:
    """{(chat_id, thread_id): name} from config.yaml's fixed Telegram DM topics."""
    try:
        import yaml
        config = yaml.safe_load((hermes_home / "config.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001 - unreadable config: no fixed topics
        return {}
    out: dict[tuple[str, str], str] = {}
    try:
        extra = ((config.get("platforms") or {}).get("telegram") or {}).get("extra") or {}
        for chat in extra.get("dm_topics") or []:
            for topic in (chat or {}).get("topics") or []:
                if topic.get("thread_id") and topic.get("name"):
                    out[(str(chat.get("chat_id")), str(topic["thread_id"]))] = str(topic["name"])
    except (AttributeError, TypeError):
        return out
    return out


def _directory(hermes_home: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """{platform: {id: entry}} from the gateway's channel directory."""
    try:
        data = json.loads((hermes_home / "channel_directory.json").read_text(encoding="utf-8"))
        platforms = data.get("platforms") if isinstance(data, dict) else None
    except (OSError, ValueError):
        return {}
    out: dict[str, dict[str, dict[str, Any]]] = {}
    for name in PLATFORMS:
        entries = (platforms or {}).get(name) if isinstance(platforms, dict) else None
        out[name] = {str(e.get("id")): e for e in entries or [] if isinstance(e, dict) and e.get("id")}
    return out


def _telegram(origin: dict[str, Any], topics: dict[tuple[str, str], str],
              directory: dict[str, dict[str, Any]]) -> Place:
    chat_id, thread = str(origin.get("chat_id") or ""), str(origin.get("thread_id") or "")
    chat_name = clean_name(origin.get("chat_name") or origin.get("user_name"))
    kind = str(origin.get("chat_type") or "dm").lower()
    topic = ""
    if thread and thread != chat_id:
        topic = topics.get((chat_id, thread), "")
        if not topic:
            entry = directory.get(f"{chat_id}:{thread}") or {}
            raw = str(entry.get("name") or "")
            prefix = f"{origin.get('chat_name') or origin.get('user_name') or chat_id} / "
            raw = raw[len(prefix):] if raw.startswith(prefix) else (raw.split(" / ", 1)[1] if " / " in raw else "")
            topic = "" if _PLACEHOLDER.match(raw.strip()) else raw
        topic = topic or str(origin.get("chat_topic") or "")
    topic = clean_name(topic)
    if kind in _GROUP_TYPES:
        if topic:
            return Place("telegram", topic, f"Telegram · {chat_name}" if chat_name else "Telegram")
        return Place("telegram", chat_name or None, "Telegram")
    if topic:
        return Place("telegram", topic, "Telegram")
    if not thread or thread == chat_id:
        return Place("telegram", chat_name or None, "Telegram · Direct message")
    return Place("telegram", None, "Telegram")   # a topic Hermes names after the session: the title is its name


def _discord(origin: dict[str, Any], directory: dict[str, dict[str, Any]]) -> Place:
    kind = str(origin.get("chat_type") or "").lower()
    name = str(origin.get("chat_name") or "")
    if kind in _DM_TYPES:
        person = clean_name(name or origin.get("user_name"))
        return Place("discord", person or None, "Discord · Direct message")
    server, channel, thread = _discord_parts(name)
    if not channel:
        # A bare name: a thread's own name; its channel comes from the directory by the parent's id.
        parent = directory.get(str(origin.get("parent_chat_id") or "")) or {}
        pname = str(parent.get("name") or "").strip()
        if pname and not pname.isdigit():   # a bare id is the directory not knowing the name
            p_server, p_channel, p_rest = _discord_parts(pname)
            channel = p_channel or "#" + (p_rest or pname).lstrip("#")
            server = server or p_server or str(parent.get("guild") or "")
        if kind != "thread" and not origin.get("thread_id") and not channel:
            channel, thread = ("#" + thread.lstrip("#")) if thread else "", ""
    channel, thread, server = clean_name(channel), clean_name(thread), clean_name(server)
    detail = f"Discord · {server}" if server else "Discord"
    if kind == "thread" or origin.get("thread_id"):
        auto = bool(origin.get("auto_thread_created")) or _same(thread, origin.get("auto_thread_initial_name")) \
            or bool(_TRUNCATED.search(thread))
        if thread and not auto:
            return Place("discord", f"{channel} › {thread}" if channel else thread, detail)
        # Hermes named the thread after the session (its title says it): the place is the channel.
        return Place("discord", channel or None, detail)
    return Place("discord", channel or (thread or None), detail)


def place_of(origin: dict[str, Any], platform: str, hermes_home: Path | None = None, *,
             topics: dict[tuple[str, str], str] | None = None,
             directory: dict[str, dict[str, dict[str, Any]]] | None = None) -> Place | None:
    """The place of one chat from its (newest) origin record."""
    if platform not in PLATFORMS or not isinstance(origin, dict) or not origin.get("chat_id"):
        return None
    if topics is None:
        topics = _telegram_topics(hermes_home) if hermes_home else {}
    if directory is None:
        directory = _directory(hermes_home) if hermes_home else {}
    try:
        if platform == "telegram":
            return _telegram(origin, topics, directory.get("telegram") or {})
        return _discord(origin, directory.get("discord") or {})
    except Exception:  # noqa: BLE001 - an odd record never breaks the chats list
        logger.debug("speakeasy: couldn't name a chat's place", exc_info=True)
        return None


def _key(platform: str, origin: dict[str, Any]) -> tuple[str, str, str]:
    return platform, str(origin.get("chat_id") or ""), str(origin.get("thread_id") or "")


def index(state_db: Path, hermes_home: Path | None = None, db: sqlite3.Connection | None = None) -> Index:
    """Every Telegram/Discord session's place (cached until a session, the config or the directory changes)."""
    home = Path(hermes_home) if hermes_home else Path(state_db).parent
    own = db is None
    if own:
        try:
            db = sqlite3.connect(f"file:{state_db}?mode=ro", uri=True, timeout=2)
        except sqlite3.Error:
            return Index({}, {})
    try:
        marks = ",".join("?" * len(PLATFORMS))
        try:
            stamp = (tuple(db.execute(f"SELECT count(*), max(rowid) FROM sessions WHERE source IN ({marks})",
                                      PLATFORMS).fetchone()),
                     _mtime(home / "config.yaml"), _mtime(home / "channel_directory.json"))
        except sqlite3.Error:
            return Index({}, {})
        key = str(state_db)
        with _lock:
            hit = _cache.get(key)
        if hit and hit[0] == stamp:
            return hit[1]
        cols = {r[1] for r in db.execute("PRAGMA table_info(sessions)")}
        parent = "parent_session_id" if "parent_session_id" in cols else "NULL"
        order = "started_at" if "started_at" in cols else "rowid"
        try:
            rows = db.execute(f"SELECT id, source, origin_json, {parent} FROM sessions WHERE source IN ({marks}) "
                              f"ORDER BY {order}, rowid", PLATFORMS).fetchall()
        except sqlite3.Error:
            return Index({}, {})
        origins: dict[str, tuple[str, dict[str, Any]]] = {}
        newest: dict[tuple[str, str, str], dict[str, Any]] = {}
        for sid, source, raw, par in rows:
            try:
                origin = json.loads(raw) if raw else None
            except ValueError:
                origin = None
            if not isinstance(origin, dict) or not origin.get("chat_id"):
                inherited = origins.get(par) if par else None   # a compression segment: its parent's chat
                if inherited is None:
                    continue
                source, origin = inherited
            origins[sid] = (source, origin)
            newest[_key(source, origin)] = origin   # rows run oldest first: the last one wins
        topics, directory = _telegram_topics(home), _directory(home)
        places: dict[str, Place] = {}
        by_key: dict[tuple[str, str, str], Place | None] = {}
        for sid, (source, origin) in origins.items():
            k = _key(source, origin)
            if k not in by_key:
                by_key[k] = place_of(newest[k], source, topics=topics, directory=directory)
            found = by_key[k]
            if found is not None:
                places[sid] = found
        names = {sid: p.name.lower() for sid, p in places.items() if p.name}
        built = Index(places, names)
        with _lock:
            _cache[key] = (stamp, built)
        return built
    finally:
        if own:
            db.close()


def place_line(entry: dict[str, Any]) -> str | None:
    """One chats-API entry's place as a single line: "Telegram · Life admin"; None without a name."""
    name = entry.get("place_name")
    if not name:
        return None
    platform = LABELS.get(str(entry.get("platform") or ""), str(entry.get("platform") or "").title())
    return f"{platform} · {name}" if platform else str(name)
