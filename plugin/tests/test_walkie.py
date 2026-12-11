"""SPK-706: the walkie route. One push-to-talk clip in, a status and a spoken reply out, for a paired
device with no screen. Everything here is invented: fake transcription, fake coordinator, fake
Hermes runs and fake speech; no real action ever runs."""
from __future__ import annotations

import json
import urllib.error
import urllib.request

import pytest

from fakes import http, locked_db, wait_for
from speakeasy import walkie as W
from test_home_chat import coordinator
from test_voice_notes import heard  # noqa: F401 - the transcription fixture

CLIP = b"fake-push-to-talk-audio"

CHECKOUT = {"kind": "confirm", "type": "checkout", "title": "Cedar planter box", "items": [
    {"name": "Cedar planter box", "quantity": 1}],
    "details": {"merchant": "Example Garden", "address": "Home · Northside", "delivery": "Friday",
                "payment_last4": "4242", "subtotal": "40.00", "tax": "3.20", "shipping": "0.00",
                "total": "43.20", "currency": "USD", "checkout_url": "https://example.com/checkout",
                "total_source": "merchant_final"}}
STAGED = ("The planter box is in the cart and ready to buy.\nSPOKEN: The planter box is ready to buy.\n"
          "```speakeasy-views\n" + json.dumps([CHECKOUT]) + "\n```")


def talk(server, data: bytes = CLIP, *, token: str | bool | None = None, ctype: str = "audio/mp4", **headers: str):
    req = urllib.request.Request(f"{server.base_url}/voice/walkie", data=data, method="POST")
    req.add_header("Content-Type", ctype)
    if token is not False:
        req.add_header("Authorization", f"Bearer {token or server.token}")
    for name, value in headers.items():
        req.add_header("X-Speakeasy-" + name.replace("_", "-"), value)
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def poll(server, turn: str, token: str | None = None):
    return http(server.base_url, "GET", f"/voice/walkie/{turn}", None, token or server.token)


def audio(server, turn: str, token: str | None = None):
    req = urllib.request.Request(f"{server.base_url}/voice/walkie/{turn}/audio")
    req.add_header("Authorization", f"Bearer {token or server.token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return r.status, r.headers.get("Content-Type"), r.read()
    except urllib.error.HTTPError as e:
        return e.code, None, e.read()


@pytest.fixture
def spoken(service):
    """Hermes' text-to-speech, faked: writes the words as the 'audio' so tests can read them back."""
    said: list[str] = []

    def speak(text, base):
        said.append(text)
        path = base.with_suffix(".mp3")
        path.write_bytes(b"MP3:" + text.encode())
        return path, "audio/mpeg"
    service.walkie.speaker = speak
    return said


def second_device(server, service) -> str:
    code = service.devices.new_pairing_code()
    status, paired = http(server.base_url, "POST", "/voice/pair", {"code": code, "device_name": "Pocket radio"})
    assert status == 201
    return paired["token"]


def settled(server, turn: str, want: str = "done"):
    return wait_for(lambda: (lambda b: b if b["status"] == want else None)(poll(server, turn)[1]), timeout=15)


def test_capability_is_advertised(server):
    assert http(server.base_url, "GET", "/voice/status", None, server.token)[1]["capabilities"]["walkie"] is True


def test_a_short_question_gets_a_spoken_answer(server, service, hermes, heard, spoken):
    heard[1]["text"] = "what's the boiling point of water"
    coordinator(service, {"reply": "Water boils at 212 degrees Fahrenheit at sea level.", "action": "none"})
    status, body = talk(server, Client_Id="wk-q1", Duration="2")
    assert status == 200, body
    assert body["status"] == "done" and body["poll"] is False and body["task_id"] is None
    assert body["say"] == "Water boils at 212 degrees Fahrenheit at sea level."
    assert body["transcript"] == "what's the boiling point of water"
    assert heard[0][0]["bytes"] == CLIP
    code, mime, data = audio(server, body["turn_id"])
    assert code == 200 and mime == "audio/mpeg" and data == b"MP3:" + body["say"].encode()
    assert audio(server, body["turn_id"])[2] == data and spoken == [body["say"]], "spoken once, then kept"
    assert poll(server, body["turn_id"])[1]["say_id"] == body["say_id"]
    assert not hermes.calls, "an answerable question starts no job"
    # It is the same Home conversation the apps show.
    home = http(server.base_url, "GET", "/voice/now?tz=America/New_York", None, server.token)[1]["stream"]["entries"]
    assert any(e.get("text") == "what's the boiling point of water" and e.get("voice") for e in home)


def test_a_long_job_acks_then_its_result_is_polled(server, service, hermes, heard, spoken):
    heard[1]["text"] = "find a hardware store open late near home"
    hermes.hold = True   # the job keeps running until released below
    hermes.responder = lambda prompt, sid: ("Northside Hardware is open until 10 PM.\n"
                                            "SPOKEN: Northside Hardware is open until ten tonight.")
    coordinator(service, {"reply": "Let me find a store that's open late.", "action": "start",
                          "request": "Find a hardware store open late near home"})
    try:
        status, body = talk(server, Client_Id="wk-job1")
        assert status == 200, body
        assert body["status"] == "started" and body["task_id"]
        assert body["say"] == "Let me find a store that's open late." and body["poll"] and body["poll_after_s"] > 0
        assert poll(server, body["turn_id"])[1]["status"] == "started"
    finally:
        for run in list(hermes.runs.values()):
            run["status"] = "completed"
            run["done"].set()
    done = settled(server, body["turn_id"])
    assert done["say"] == "Northside Hardware is open until ten tonight."
    assert done["task_id"] == body["task_id"] and done["poll"] is False
    assert audio(server, body["turn_id"])[2] == b"MP3:" + done["say"].encode()


def test_a_job_with_no_spoken_line_says_its_answer_not_look_at_the_app(server, service, hermes, heard, spoken):
    heard[1]["text"] = "how many seats are in the small theater"
    hermes.responder = lambda prompt, sid: "The small theater has 84 seats."
    coordinator(service, {"reply": "Checking.", "action": "start", "request": "Count the small theater's seats"})
    body = talk(server)[1]
    done = settled(server, body["turn_id"])
    assert "84 seats" in done["say"] and "in the app" not in done["say"]


def _staged_checkout(server, service, hermes, heard, executed):
    def respond(prompt, sid):
        text = prompt if isinstance(prompt, str) else json.dumps(prompt)
        if "speakeasy-receipt" in text:
            executed.append(text)
            sha = text.split('"sha256":"')[1].split('"')[0]
            return ("Bought it.\n```speakeasy-receipt\n" + json.dumps(
                {"sha256": sha, "reference": "EX-1001", "summary": "Order placed for the planter box"}) + "\n```")
        return STAGED
    hermes.responder = respond
    heard[1]["text"] = "buy the cedar planter box"
    coordinator(service, {"reply": "I'll get the planter box ready.", "action": "start", "request": "Buy the cedar planter box"})
    body = talk(server, Client_Id="wk-buy1")[1]
    offered = settled(server, body["turn_id"], "needs_confirmation")
    return body, offered


def test_a_poll_and_spoken_yes_are_not_playback_proof(server, service, hermes, heard, spoken):
    executed: list[str] = []
    body, offered = _staged_checkout(server, service, hermes, heard, executed)
    from speakeasy import confirms as C, confirm_voice as V
    actual = service.store.run_result(body['task_id'])[1]['views'][0]
    assert actual['sha256'] == C.digest(actual), set(actual) - set(C.clean(CHECKOUT))
    assert V.spoken_preview(actual)
    assert offered["confirm"] == {"by_voice": False}
    for term in ("Buy for $43.20", "Cedar planter box", "Example Garden", "4242", "Friday", W.APPROVE_IN_APP):
        assert term in offered["say"], term
    assert "https://" not in offered["say"], "links stay on screen"
    assert not executed, "nothing runs before the yes"
    heard[1]["text"] = "yes"
    status, yes = talk(server, Client_Id="wk-yes1")
    assert status == 200, yes
    assert yes["task_id"] == body["task_id"]
    assert yes['status'] == 'needs_confirmation' and not executed
    # A second yes (or a retry of the same clip) never buys it twice.
    assert talk(server, Client_Id="wk-yes1")[1]["turn_id"] == yes["turn_id"]
    heard[1]["text"] = "yes"
    coordinator(service, {"reply": "Yes to what?", "action": "none"})
    talk(server, Client_Id="wk-yes2")
    assert not executed
    assert poll(server, body["turn_id"])[1]["status"] == "needs_confirmation"


def test_unbound_no_does_not_cancel(server, service, hermes, heard, spoken):
    executed: list[str] = []
    body, _ = _staged_checkout(server, service, hermes, heard, executed)
    heard[1]["text"] = "no, don't buy it"
    no = talk(server)[1]
    assert no["status"] == "needs_confirmation" and no["say"] == W.APPROVE_IN_APP and not executed
    card = service.store.run_result(body["task_id"])[1]["views"][0]
    assert card["state"] == "pending"


def test_a_vague_yes_is_asked_again_and_approves_nothing(server, service, hermes, heard, spoken):
    executed: list[str] = []
    body, _ = _staged_checkout(server, service, hermes, heard, executed)
    heard[1]["text"] = "yes, always"
    again = talk(server)[1]
    assert again["status"] == "needs_confirmation" and again["say"] == W.APPROVE_IN_APP and not executed
    assert service.store.run_result(body["task_id"])[1]["views"][0]["state"] == "pending"


def test_a_yes_after_the_preview_went_stale_approves_nothing(server, service, hermes, heard, spoken, monkeypatch):
    executed: list[str] = []
    body, _ = _staged_checkout(server, service, hermes, heard, executed)
    later = service.walkie.clock() + W.OFFER_S + 5
    monkeypatch.setattr(service.walkie, "clock", lambda: later)
    heard[1]["text"] = "yes"
    coordinator(service, {"reply": "Yes to what?", "action": "none"})
    stale = talk(server)[1]
    assert stale["status"] == "done" and stale["say"] == "Yes to what?" and not executed
    assert service.store.run_result(body["task_id"])[1]["views"][0]["state"] == "pending"
    # Polling again cannot rearm voice consent.
    assert poll(server, body["turn_id"])[1]["status"] == "needs_confirmation"
    heard[1]["text"] = "yes"
    approved = talk(server)[1]
    assert approved['confirm'] == {'by_voice': False} and not executed


def test_a_preview_changed_since_it_was_read_out_is_not_approved(server, service, hermes, heard, spoken):
    executed: list[str] = []
    body, _ = _staged_checkout(server, service, hermes, heard, executed)
    from speakeasy import confirms as C
    key, result = service.store.run_result(body["task_id"])
    raw = json.loads(json.dumps(CHECKOUT))
    raw["details"].update(subtotal="50.00", total="53.20")
    result["views"][0] = C.clean(raw)
    with locked_db(service.store) as db:
        db.execute("UPDATE runs SET result_json=? WHERE idem_key=?", (C.canonical(result), key))
    heard[1]["text"] = "yes"
    got = talk(server)[1]
    assert got["status"] == "error" and "Nothing was approved" in got["say"] and not executed


def test_another_device_cannot_read_or_answer_this_devices_turns(server, service, hermes, heard, spoken):
    executed: list[str] = []
    body, _ = _staged_checkout(server, service, hermes, heard, executed)
    other = second_device(server, service)
    assert poll(server, body["turn_id"], token=other)[0] == 404
    assert audio(server, body["turn_id"], token=other)[0] == 404
    heard[1]["text"] = "yes"
    coordinator(service, {"reply": "Yes to what?", "action": "none"})
    assert talk(server, token=other)[1]["say"] == "Yes to what?" and not executed


def test_a_clip_with_no_words_says_so(server, service, hermes, heard, spoken):
    heard[1]["text"] = None
    status, body = talk(server)
    assert status == 200 and body["status"] == "error" and body["say"] == W.NO_WORDS
    assert not hermes.calls


def test_a_retried_clip_is_heard_once(server, service, hermes, heard, spoken):
    heard[1]["text"] = "what time is it in Denver"
    coordinator(service, {"reply": "It's 3:10 PM in Denver.", "action": "none"})
    first = talk(server, Client_Id="wk-retry")[1]
    again = talk(server, Client_Id="wk-retry")[1]
    assert again["turn_id"] == first["turn_id"] and again["say"] == first["say"]
    assert len(heard[0]) == 1


def test_refusals(server, service, heard):
    assert talk(server, token=False)[0] == 401
    assert talk(server, ctype="image/jpeg")[0] == 415
    assert poll(server, "wk_" + "0" * 20)[0] == 404
    assert http(server.base_url, "GET", "/voice/walkie/wk_" + "0" * 20, None, None)[0] == 401


def test_a_job_with_no_reply_says_its_name_never_a_stock_on_it(server, service, hermes, heard, spoken):
    """SPK-772: a started job whose coordinator wrote no reply is announced by the job's own name,
    never a bare "On it."."""
    heard[1]["text"] = "find a hardware store open late near home"
    hermes.hold = True
    coordinator(service, {"reply": "", "action": "start", "request": "Find a hardware store open late near home"})
    try:
        status, body = talk(server, Client_Id="wk-noreply")
        assert status == 200, body
        assert body["status"] == "started" and body["say"] != "On it."
        assert body["say"] == "" or body["say"].startswith("Working on "), body["say"]
    finally:
        for run in list(hermes.runs.values()):
            run["status"] = "completed"
            run["done"].set()
