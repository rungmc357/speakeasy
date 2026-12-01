"""SPK-642: Telegram and Discord chats are named for WHERE they live (the Telegram topic, the Discord
"#channel › thread", the person in a DM), not for the session's auto title, which becomes the small
line. Invented servers, channels, topics and people in an invented Hermes home; nothing is routed."""
import json
import sqlite3
import time
from pathlib import Path

from fakes import http
from speakeasy import continuity, places
from speakeasy import history as H
from speakeasy.prompt import builder as P

from test_history import add_msg, make_db

NOW = time.time()
TG_CHAT = "4400112233"


def add_chat(path, sid, source, origin, *, title=None, at=None, parent=None):
    db = sqlite3.connect(path)
    at = NOW - 3600 if at is None else at
    db.execute("INSERT INTO sessions (id, source, title, display_name, chat_type, thread_id, origin_json, "
               "parent_session_id, started_at, message_count, last_activity_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
               (sid, source, title, origin.get("chat_name"), origin.get("chat_type"), origin.get("thread_id"),
                json.dumps({"platform": source, **origin}), parent, at - 60, 1, at))
    db.commit()
    db.close()
    add_msg(path, sid, "user", f"invented words for {sid}", at=at)


def tg_topic(thread, topic=None):
    return {"chat_id": TG_CHAT, "chat_name": "Robin", "user_name": "Robin", "chat_type": "dm",
            "thread_id": thread, "chat_topic": topic}


def dc_thread(chat_id, server, channel, name, *, auto=False, parent="9001"):
    o = {"chat_id": chat_id, "chat_name": f"{server} / {channel} / {name}", "chat_type": "thread",
         "thread_id": chat_id, "parent_chat_id": parent, "user_name": "robin"}
    if auto:
        o.update(auto_thread_created=True, auto_thread_initial_name=name)
    return o


def write_home(home: Path, *, topics=(), directory=None):
    if topics:
        lines = ["platforms:", "  telegram:", "    extra:", "      dm_topics:", f"        - chat_id: {TG_CHAT}",
                 "          topics:"]
        for name, thread in topics:
            lines += [f"            - name: \"{name}\"", f"              thread_id: {thread}"]
        cfg = home / "config.yaml"
        old = cfg.read_text() if cfg.exists() else ""
        cfg.write_text(old.rstrip() + "\n" + "\n".join(lines) + "\n")
    if directory is not None:
        (home / "channel_directory.json").write_text(json.dumps({"updated_at": "x", "platforms": directory}))


def fresh_db(tmp_path):
    path = tmp_path / "state.db"
    make_db(path)
    return path


# -- places.py --------------------------------------------------------------------------------

def test_telegram_topic_named_from_config_with_its_emoji_dropped(tmp_path):
    db = fresh_db(tmp_path)
    write_home(tmp_path, topics=[("\U0001f3e0 Errands & home", 71)])
    add_chat(db, "tg1", "telegram", tg_topic("71"), title="Freezer life of lemon curd")
    p = places.index(db, tmp_path).get("tg1")
    assert p.name == "Errands & home" and p.platform == "telegram" and p.detail == "Telegram"
    assert p.spoken == "Errands & home on Telegram"


def test_telegram_topic_from_the_directory_but_never_its_placeholder(tmp_path):
    db = fresh_db(tmp_path)
    write_home(tmp_path, directory={"telegram": [
        {"id": f"{TG_CHAT}:80", "name": "Robin / \U0001f4da Reading list", "type": "dm", "thread_id": "80"},
        {"id": f"{TG_CHAT}:81", "name": "Robin / topic 81", "type": "dm", "thread_id": "81"}]})
    add_chat(db, "tg80", "telegram", tg_topic("80"), title="Spine-cracking paperbacks")
    add_chat(db, "tg81", "telegram", tg_topic("81"), title="Teapot descaling")
    idx = places.index(db, tmp_path)
    assert idx.get("tg80").name == "Reading list"
    # A topic Hermes names after its session has no name of its own: the app keeps the title.
    assert idx.get("tg81").name is None and idx.get("tg81").platform == "telegram"


def test_telegram_group_topic_and_dm(tmp_path):
    db = fresh_db(tmp_path)
    add_chat(db, "g1", "telegram", {"chat_id": "-100777", "chat_name": "Allotment crew", "chat_type": "group",
                                    "thread_id": "12", "chat_topic": "Seed swaps"}, title="Bean varieties")
    add_chat(db, "dm1", "telegram", {"chat_id": "5150", "chat_name": "Sam Ortega", "chat_type": "dm"},
             title="Birthday cake order")
    idx = places.index(db, tmp_path)
    assert (idx.get("g1").name, idx.get("g1").detail) == ("Seed swaps", "Telegram · Allotment crew")
    assert (idx.get("dm1").name, idx.get("dm1").detail) == ("Sam Ortega", "Telegram · Direct message")


def test_discord_thread_leads_with_channel_and_thread_and_auto_threads_with_the_channel(tmp_path):
    db = fresh_db(tmp_path)
    add_chat(db, "d1", "discord", dc_thread("501", "Lantern Works", "#research", "Q3 kiln plan"), title="Kiln temps")
    add_chat(db, "d2", "discord", dc_thread("502", "Lantern Works", "#research", "Can you look at the kiln temps",
                                             auto=True), title="Kiln temperature log")
    add_chat(db, "d3", "discord", {"chat_id": "9002", "chat_name": "Lantern Works / #general", "chat_type": "group"},
             title="Lunch order")
    idx = places.index(db, tmp_path)
    assert (idx.get("d1").name, idx.get("d1").detail) == ("#research › Q3 kiln plan", "Discord · Lantern Works")
    # Hermes named an auto-created thread after the session: the place is the channel, the title says the rest.
    assert idx.get("d2").name == "#research"
    assert idx.get("d3").name == "#general"


def test_discord_bare_thread_name_finds_its_channel_in_the_directory(tmp_path):
    db = fresh_db(tmp_path)
    write_home(tmp_path, directory={"discord": [{"id": "9001", "name": "Lantern Works / #research", "type": "group"}]})
    add_chat(db, "d4", "discord", {"chat_id": "504", "chat_name": "Glaze tests", "chat_type": "thread",
                                   "thread_id": "504", "parent_chat_id": "9001"}, title="Cone 6 glazes")
    p = places.index(db, tmp_path).get("d4")
    assert (p.name, p.detail) == ("#research › Glaze tests", "Discord · Lantern Works")


def test_two_threads_with_one_name_stay_apart_by_channel(tmp_path):
    db = fresh_db(tmp_path)
    add_chat(db, "a", "discord", dc_thread("601", "Lantern Works", "#kitchen", "Weekly plan"), title="Soup")
    add_chat(db, "b", "discord", dc_thread("602", "Lantern Works", "#garden", "Weekly plan"), title="Mulch")
    idx = places.index(db, tmp_path)
    assert idx.get("a").name == "#kitchen › Weekly plan" and idx.get("b").name == "#garden › Weekly plan"


def test_a_renamed_thread_shows_its_latest_name_on_every_session(tmp_path):
    db = fresh_db(tmp_path)
    add_chat(db, "old", "discord", dc_thread("701", "Lantern Works", "#build", "Shelf idea"), at=NOW - 9000)
    add_chat(db, "new", "discord", dc_thread("701", "Lantern Works", "#build", "Walnut shelves"), at=NOW - 100)
    idx = places.index(db, tmp_path)
    assert idx.get("old").name == idx.get("new").name == "#build › Walnut shelves"


def test_a_compression_segment_without_an_origin_keeps_its_chats_place(tmp_path):
    db = fresh_db(tmp_path)
    write_home(tmp_path, topics=[("Errands", 71)])
    add_chat(db, "root", "telegram", tg_topic("71"), at=NOW - 9000)
    conn = sqlite3.connect(db)
    conn.execute("INSERT INTO sessions (id, source, title, parent_session_id, started_at, message_count) "
                 "VALUES ('tip', 'telegram', 'Continued', 'root', ?, 1)", (NOW - 100,))
    conn.commit()
    conn.close()
    assert places.index(db, tmp_path).get("tip").name == "Errands"


def test_index_follows_new_sessions_and_config_changes(tmp_path):
    db = fresh_db(tmp_path)
    add_chat(db, "tg1", "telegram", tg_topic("71"), title="Lemon curd")
    assert places.index(db, tmp_path).get("tg1").name is None
    write_home(tmp_path, topics=[("Errands", 71)])
    import os
    os.utime(tmp_path / "config.yaml", (NOW + 5, NOW + 5))
    assert places.index(db, tmp_path).get("tg1").name == "Errands"


# -- the chats API ----------------------------------------------------------------------------

def get(server, path):
    return http(server.base_url, "GET", path, token=server.token)


def seed(service):
    path = Path(service.rt.state_db)
    make_db(path, routed=True)
    write_home(path.parent, topics=[("\U0001f3e0 Errands", 71)])
    add_chat(path, "tg1", "telegram", tg_topic("71"), title="Freezer life of lemon curd", at=NOW - 50)
    add_chat(path, "tg2", "telegram", tg_topic("90"), title="Teapot descaling", at=NOW - 60)
    add_chat(path, "d1", "discord", dc_thread("501", "Lantern Works", "#research", "Q3 kiln plan"),
             title="Kiln temps", at=NOW - 70)
    db = sqlite3.connect(path)
    db.execute("INSERT INTO sessions (id, source, title, started_at, message_count, last_activity_at) "
               "VALUES ('c1', 'cli', 'Fix the lantern build', ?, 1, ?)", (NOW - 200, NOW - 80))
    db.commit()
    db.close()
    add_msg(path, "c1", "user", "the lantern build fails", at=NOW - 80)
    return path


def test_chats_list_carries_place_name_detail_and_platform(server, service):
    seed(service)
    status, body = get(server, "/voice/history")
    assert status == 200, body
    rows = {s["id"]: s for s in body["sessions"]}
    tg1 = rows["tg1"]
    assert tg1["place_name"] == "Errands" and tg1["place_detail"] == "Telegram" and tg1["platform"] == "telegram"
    assert tg1["title"] == "Freezer life of lemon curd"               # the topic, now the small line
    assert tg1["source_label"] == "Telegram · Errands"                # older apps name the place too
    assert "place_name" not in rows["tg2"] and rows["tg2"]["platform"] == "telegram"   # no name: title stays
    assert rows["tg2"]["source_label"] == "Telegram"
    d1 = rows["d1"]
    assert d1["place_name"] == "#research › Q3 kiln plan" and d1["place_detail"] == "Discord · Lantern Works"
    assert not {"place_name", "place_detail", "platform"} & set(rows["c1"])   # not a messaging chat


def test_search_finds_a_chat_by_its_place_name(server, service):
    seed(service)
    _, body = get(server, "/voice/history?q=errands")
    assert [s["id"] for s in body["sessions"]] == ["tg1"]


def test_chat_page_carries_its_place(server, service):
    seed(service)
    status, page = get(server, "/voice/history/tg1")
    assert status == 200, page
    s = page["session"]
    assert s["place_name"] == "Errands" and s["platform"] == "telegram" and s["title"] == "Freezer life of lemon curd"


# -- the voice ---------------------------------------------------------------------------------

def test_continuing_a_chat_names_its_place(tmp_path):
    db = fresh_db(tmp_path)
    write_home(tmp_path, topics=[("Errands", 71)])
    add_chat(db, "tg1", "telegram", tg_topic("71"), title="Freezer life of lemon curd", at=time.time() - 30)
    conv = continuity.conversation_by_session(db, "tg1")
    assert conv.place == "Errands" and conv.spoken == "Errands on Telegram"
    assert conv.where == 'Errands on Telegram ("Freezer life of lemon curd")'
    note = P.continuing_in_note(conv.where, conv.spoken)
    assert "say it went to Errands on Telegram" in note


def test_a_chat_without_a_place_keeps_todays_label():
    conv = continuity.Conversation("s", "telegram", "5", "dm", "9", "", "", "Robin", "Teapot descaling", NOW)
    assert conv.spoken is None and conv.where == 'Telegram "Teapot descaling"'
    assert "never read" in P.continuing_in_note(conv.where, conv.spoken)


def test_place_line():
    assert H.with_place({"source_label": "Discord"}, places.Place("discord", "#ops", "Discord"))["source_label"] == "Discord · #ops"
    assert H.with_place({"source_label": "Telegram"}, None) == {"source_label": "Telegram"}
