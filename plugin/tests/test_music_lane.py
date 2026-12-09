"""SPK-771: music asks run on the instant lane, never a full Hermes job.

- Play / pause / stop / skip / volume and "play <song|artist|album|genre> in <room>" are read in code
  and sent straight to the speaker: Spotify search + play through Hermes' own Spotify tools, Home
  Assistant for pause, skip and volume. One short line back ("Neon Harbor, office, 35."), no job,
  no card, no tracker row, on Home (typed or a voice message) and on a call.
- A room that matches no speaker gets one question, and the answer is remembered.
- Nothing found, a speaker that's offline, an unknown room: a short reason in the same lane.
- Work that only mentions music ("find me a playlist for a dinner party and email it to Sam") still
  becomes a job.

Speakers, songs and rooms are invented.
"""
from __future__ import annotations

import json
import time

import pytest

from fakes import SDP, FakeLiveWorker, FakeTransport, wait_for
from speakeasy import home_control as H
from speakeasy import music as M


def st(entity_id, name, state="off", **attrs):
    return {"entity_id": entity_id, "state": state, "attributes": {"friendly_name": name, **attrs}}


STATES = [
    st("light.kitchen", "Kitchen Lights", "on"),
    st("media_player.office_speaker", "Office Speaker", "paused", volume_level=0.3, source_list=["Spotify Connect"]),
    st("media_player.soundbar_two", "Soundbar Two", "idle", volume_level=0.2, source_list=["Spotify Connect"]),
    st("media_player.living_room", "Living Room", "off"),   # a TV box with the room's name, no Spotify
    st("media_player.old_dlna", "Old Renderer", "unavailable"),
]
DEVICES = [
    {"id": "dev_office", "name": "Office Speaker", "type": "Speaker", "is_active": False, "volume_percent": 30},
    {"id": "dev_bar", "name": "Soundbar Two", "type": "Speaker", "is_active": False, "volume_percent": 20},
    {"id": "dev_laptop", "name": "Work Laptop", "type": "Computer", "is_active": False, "volume_percent": 100},
]
CATALOG = {
    "neon harbor": {"tracks": [{"name": "Neon Harbor (feat. The Gulls)", "uri": "spotify:track:t1",
                                "artists": [{"name": "Paper Lanterns"}]}]},
    "paper lanterns": {"artists": [{"name": "Paper Lanterns", "uri": "spotify:artist:a1"}],
                       "tracks": [{"name": "Neon Harbor", "uri": "spotify:track:t1", "artists": [{"name": "Paper Lanterns"}]}]},
    "jazz": {"playlists": [None, {"name": "Late Jazz", "uri": "spotify:playlist:p1"}]},
    "lighthouse keeper": {"tracks": [{"name": "Lighthouse Keeper - Single Version", "uri": "spotify:track:t2",
                                      "artists": [{"name": "Ferris Hill"}]}]},
    # A small band named after a famous song: the song is what's meant.
    "harbor lights": {"artists": [{"name": "Harbor Lights", "uri": "spotify:artist:a2"}],
                      "tracks": [{"name": "Harbour Lights", "uri": "spotify:track:t4", "artists": [{"name": "Ferris Hill"}]}]},
}


class FakeHA:
    def __init__(self, states=STATES):
        self._states = [json.loads(json.dumps(s)) for s in states]
        self.calls: list[tuple[str, str, dict]] = []

    def __call__(self, url, token):
        return self

    def states(self):
        return self._states

    def config(self):
        return {"unit_system": {"temperature": "°F"}}

    def call_service(self, domain, service, data):
        self.calls.append((domain, service, data))
        for s in self._states:
            if s["entity_id"] in data.get("entity_id", ()):
                if service == "media_pause":
                    s["state"] = "paused"
                elif service == "media_play":
                    s["state"] = "playing"
                elif service == "volume_set":
                    s["attributes"]["volume_level"] = data["volume_level"]
        return []


class FakeSpotify:
    """Hermes' Spotify tools as the registry answers them: JSON strings, errors as {"error": ...}."""

    def __init__(self, devices=DEVICES, catalog=CATALOG, fail_play=None):
        self.devices, self.catalog, self.fail_play = devices, catalog, fail_play
        self.calls: list[tuple[str, dict]] = []

    def __call__(self, tool, args):
        self.calls.append((tool, dict(args)))
        if tool == "spotify_devices":
            return json.dumps({"devices": self.devices})
        if tool == "spotify_search":
            q = args["query"].lower().split(" artist:")[0]
            hit = self.catalog.get(q, {})
            return json.dumps({f"{k[:-1]}s": {"items": v} for k, v in hit.items()})
        if tool == "spotify_playback":
            if self.fail_play and args["action"] == "play":
                return json.dumps({"error": self.fail_play})
            return json.dumps({"success": True, "action": args["action"]})
        return json.dumps({"error": "Unknown tool"})

    def plays(self):
        return [a for t, a in self.calls if t == "spotify_playback" and a["action"] == "play"]


def lane(ha=None, sp=None, enabled=True, spotify_ready=True, rooms=None, plan=None):
    ha = ha or FakeHA()
    sp = sp if sp is not None else FakeSpotify()
    settings = {"home_control": {"enabled": enabled, "entities": ["light.kitchen"]}}
    home = H.HomeControl(lambda: settings, lambda: ("http://ha.local:8123", "tok"), plan_call=lambda m: None,
                         client_factory=ha)
    box = rooms if rooms is not None else {}
    return M.MusicLane(home, sp, plan_call=plan, rooms_get=lambda: dict(box),
                       rooms_set=lambda r: (box.clear(), box.update(r)), spotify_ready=lambda: spotify_ready), ha, sp, box


# -- routing: which asks take the lane --------------------------------------------------------------

# Invented stand-ins for the four asks that each started a full job.
MUSIC_ASKS = [
    "play neon harbor in the office at 35 volume",
    "Play Lighthouse Keeper in the office.",
    "pause music in office",
    "turn off music in office",
    "skip this song",
    "next track in the office",
    "turn the music down",
    "set the office volume to 25",
    "put on some jazz in the kitchen",
    "play songs by paper lanterns in the den",
    "resume the music",
]
JOB_ASKS = [
    "find me a playlist for a dinner party and email it to Sam",
    "make a playlist of my top songs from this year",
    "what song is this?",
    "play music at 7pm in the office",
    "stop the release build",
    "turn off the kitchen lights",
    "turn the tv volume up",
    "add this song to my gym playlist",
    "stop",
]


@pytest.mark.parametrize("ask", MUSIC_ASKS)
def test_music_asks_take_the_lane(ask):
    assert M.wants(ask), ask


@pytest.mark.parametrize("ask", JOB_ASKS)
def test_other_asks_never_take_it(ask):
    assert not M.wants(ask), ask


def test_the_ask_is_read_in_code():
    assert M.parse("play neon harbor in the living room at 35 volume") == M.Intent(
        "play", query="neon harbor", room="living room", volume=35)
    assert M.parse("turn off music in office") == M.Intent("pause", room="office")
    assert M.parse("put on some jazz in the kitchen, 40%") == M.Intent(
        "play", query="jazz", kind="playlist", room="kitchen", volume=40)
    assert M.parse("set the office volume to 25") == M.Intent("volume", room="office", volume=25)
    assert M.parse("play the album low tide by paper lanterns").kind == "album"
    # "at 7" is a time, "at 35" a volume
    assert not M.wants("play some jazz at 7") and M.wants("play some jazz at 70")


# -- the lane ---------------------------------------------------------------------------------------

def test_play_a_song_in_a_room_with_volume():
    music, ha, sp, _ = lane()
    t0 = time.monotonic()
    reply = music.respond("play neon harbor in the office at 35 volume")
    assert reply.ok and reply.text == "Neon Harbor, office, 35."
    assert sp.plays() == [{"action": "play", "device_id": "dev_office", "uris": ["spotify:track:t1"]}]
    assert ("media_player", "volume_set", {"entity_id": ["media_player.office_speaker"], "volume_level": 0.35}) in ha.calls
    assert time.monotonic() - t0 < 1.0


def test_artist_and_genre_play_from_their_context():
    music, _, sp, _ = lane()
    assert music.respond("play paper lanterns in the office").text == "Paper Lanterns, office."
    assert sp.plays()[-1] == {"action": "play", "device_id": "dev_office", "context_uri": "spotify:artist:a1"}
    assert music.respond("play some jazz in the office").text == "Late Jazz, office."
    assert sp.plays()[-1]["context_uri"] == "spotify:playlist:p1"


def test_a_song_beats_a_band_named_after_it():
    music, _, sp, _ = lane()
    assert music.respond("play harbor lights in the office").text == "Harbour Lights, office."
    assert sp.plays()[-1]["uris"] == ["spotify:track:t4"]


def test_pause_and_turn_off_go_to_the_speaker():
    music, ha, sp, _ = lane()
    ha._states[1]["state"] = "playing"
    assert music.respond("pause music in office").text == "Paused in the office."
    assert ha.calls[-1] == ("media_player", "media_pause", {"entity_id": ["media_player.office_speaker"]})
    ha._states[1]["state"] = "playing"
    assert music.respond("turn off music in office").text == "Paused in the office."
    assert ha.calls[-1][1] == "media_pause" and not sp.plays()


def test_pause_with_no_room_pauses_what_is_playing():
    music, ha, _, _ = lane()
    assert music.respond("pause the music").text == "Nothing's playing right now."
    ha._states[2]["state"] = "playing"
    assert music.respond("pause the music").text == "Paused on the Soundbar Two."
    assert ha.calls[-1] == ("media_player", "media_pause", {"entity_id": ["media_player.soundbar_two"]})


def test_volume_steps_from_the_current_level():
    music, ha, _, _ = lane()
    assert music.respond("turn the office volume down").text == "Office at 20."
    assert ha.calls[-1][2]["volume_level"] == 0.2


def test_an_unknown_room_asks_once_and_is_remembered():
    music, ha, sp, rooms = lane()
    asked = music.respond("play neon harbor in the living room at 35")
    # "Living Room" (a TV box with no Spotify) can't play it; the office speaker belongs to the office.
    assert asked.ask is not None and asked.text == "Is the living room speaker the Soundbar Two?"
    assert not sp.plays() and not ha.calls
    done = music.respond("yes", pending=asked.ask)
    assert done.ok and done.text == "Neon Harbor, living room, 35."
    assert sp.plays()[-1]["device_id"] == "dev_bar"
    assert rooms == {"living room": {"name": "Soundbar Two", "entity_id": "media_player.soundbar_two",
                                     "spotify": "Soundbar Two"}}
    # Next time: straight there, and "pause the living room" means that speaker too, not the TV box.
    assert music.respond("play lighthouse keeper in the living room").text == "Lighthouse Keeper, living room."
    ha._states[2]["state"] = "playing"
    assert music.respond("pause the music in the living room").text == "Paused in the living room."
    assert ha.calls[-1][2] == {"entity_id": ["media_player.soundbar_two"]}


def test_choosing_among_several_by_name():
    music, _, sp, _ = lane(sp=FakeSpotify(devices=DEVICES + [
        {"id": "dev_x", "name": "Bookshelf Box", "type": "Speaker", "is_active": False}]))
    asked = music.respond("play neon harbor in the den")
    assert asked.ask is not None and asked.text.startswith("Which speaker is the den:")
    assert music.respond("the soundbar", pending=asked.ask).text == "Neon Harbor, den."
    assert sp.plays()[-1]["device_id"] == "dev_bar"


def test_failures_answer_in_the_lane():
    music, _, _, _ = lane()
    assert music.respond("play velvet nonsense in the office").text == "I couldn't find velvet nonsense on Spotify."
    music, _, _, _ = lane(sp=FakeSpotify(devices=[d for d in DEVICES if d["id"] != "dev_office"]))
    reply = music.respond("play neon harbor in the office")
    assert not reply.ok and "Spotify" in reply.text   # the office speaker isn't in Spotify right now
    music, _, _, _ = lane(sp=FakeSpotify(fail_play="Spotify could not find an active playback device or player session"))
    assert music.respond("play neon harbor in the office").text == "The Office Speaker isn't answering Spotify right now."


def test_without_spotify_a_song_goes_to_hermes_but_pause_still_works():
    music, ha, _, _ = lane(spotify_ready=False)
    assert music.respond("play neon harbor in the office") is None
    ha._states[1]["state"] = "playing"
    assert music.respond("pause music in office").text == "Paused in the office."


def test_off_when_neither_home_assistant_nor_spotify():
    music, _, _, _ = lane(enabled=False, spotify_ready=False)
    assert not music.enabled and music.respond("pause music in office") is None


def test_a_title_with_on_in_it_is_not_a_room():
    cat = dict(CATALOG, **{"hold on we're home": {"tracks": [{"name": "Hold On We're Home", "uri": "spotify:track:t3",
                                                              "artists": [{"name": "Ferris Hill"}]}]}})
    music, _, sp, _ = lane(sp=FakeSpotify(catalog=cat))
    sp.devices = [dict(DEVICES[0], is_active=True)] + DEVICES[1:]
    assert music.respond("play hold on we're home").text == "Hold On We're Home, Office Speaker."


# -- Home: typed and voice messages ------------------------------------------------------------------

@pytest.fixture
def wired(service):
    music, ha, sp, _ = lane()
    service.music = music
    service.rt.music = music
    return music, ha, sp


def test_typed_home_music_never_starts_a_job(server, service, hermes, wired):
    from test_home_chat import coordinator, post
    from test_routing import tasks
    seen = coordinator(service)   # the coordinator is never asked
    _, ha, sp = wired
    asks = ["play neon harbor in the office at 35 volume", "Play Lighthouse Keeper in the office.",
            "pause music in office", "turn off music in office"]
    for n, ask in enumerate(asks):
        t0 = time.monotonic()
        status, body = post(server, {"text": ask, "client_id": f"c_m{n}"})
        took = time.monotonic() - t0
        assert status == 200, body
        assert body["action"] == "none" and body["run_id"] is None, (ask, body)
        assert took < 3.0, (ask, took)
    assert not seen and not hermes.calls and not tasks(server)
    assert [m["text"] for m in service.home_chat.shown() if m["role"] == "assistant"] == [
        "Neon Harbor, office, 35.", "Lighthouse Keeper, office.", "Paused in the office.", "Paused in the office."]
    assert len(sp.plays()) == 2


def test_a_job_that_mentions_music_is_still_a_job(server, service, hermes, wired):
    from test_home_chat import coordinator, post
    coordinator(service, {"tool": "start_job", "text": "", "args": {
        "request": "Find a playlist for a dinner party and email it to Sam", "more_jobs": [],
        "reply": "Let me put together a dinner playlist for Sam."}})
    _, _, sp = wired
    status, body = post(server, {"text": "find me a playlist for a dinner party and email it to Sam", "client_id": "c_j"})
    assert status == 200 and body["action"] == "start" and body["run_id"]
    assert not sp.calls


def test_home_asks_which_speaker_and_takes_the_answer(server, service, hermes, wired):
    from test_home_chat import coordinator, post
    seen = coordinator(service)
    _, _, sp = wired
    body = post(server, {"text": "play neon harbor in the living room", "client_id": "c_a1"})[1]
    assert body["reply"]["text"] == "Is the living room speaker the Soundbar Two?" and body["run_id"] is None
    body = post(server, {"text": "yes", "client_id": "c_a2"})[1]
    assert body["reply"]["text"] == "Neon Harbor, living room." and body["action"] == "none"
    assert not seen and sp.plays()[-1]["device_id"] == "dev_bar"


# -- a call -----------------------------------------------------------------------------------------

def test_in_a_call_a_music_ask_is_spoken_back_with_no_task(home, hermes):
    from speakeasy.service import VoiceService
    workers: list[FakeLiveWorker] = []
    ha, sp = FakeHA(), FakeSpotify()
    svc = VoiceService(home, notifier=None, start_threads=False, codex_factory=FakeTransport,
                       openai_negotiate=lambda key, payload: {"session": {"id": "sess_fake"}, "transport": {"sdp": "v=0\r\n"}},
                       openai_worker=lambda rt, i: workers.append(FakeLiveWorker(rt, i)) or workers[-1],
                       home_plan_call=lambda m: '{"handoff": true}', home_client=ha,
                       music_spotify=(sp, lambda: True))
    svc.settings.patch({"voice": {"provider": "openai"}})
    svc.home_control._creds_fn = lambda: ("http://ha.local:8123", "tok")
    try:
        svc.put_home({"enabled": True})
        created = svc.create_session({"sdp": SDP}, "req_music_1")
        worker = workers[-1]
        worker.delegate("call_music_1", "play neon harbor in the office at 35")
        wait_for(lambda: any("Neon Harbor, office, 35." in str(x) for x in worker.sent), timeout=10)
        assert sp.plays()[-1]["device_id"] == "dev_office"
        assert hermes.calls == []
        feed = svc.interaction(created["interaction_id"]).feed
        assert not [t for t in feed.last.get("tasks") or [] if t["task_id"] == "call_music_1"]
        # The voice says the line back, then a new spoken turn and its handoff.
        worker.feed({"type": "session.output_transcript.delta", "delta": "Neon Harbor, office, 35.",
                     "start_ms": 3000, "end_ms": 3500})
        worker.feed({"type": "session.input_transcript.delta", "delta": "pause the music in the office",
                     "start_ms": 9000, "end_ms": 9500})
        worker.feed({"type": "session.delegation.created", "offset_ms": 9600,
                     "delegation": {"id": "call_music_2", "target": "client"}})
        wait_for(lambda: any("Paused in the office." in str(x) for x in worker.sent), timeout=10)
        assert ha.calls[-1][1] == "media_pause" and hermes.calls == []
    finally:
        svc.close()
        for w in workers:
            w.stop_loop()
