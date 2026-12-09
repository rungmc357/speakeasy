# Speakeasy server API

The Speakeasy server runs inside the Hermes gateway as the `voice` platform plugin. It binds
`127.0.0.1` only (default port `8795`, set by `gateway.platforms.voice.extra.port`). To reach it
from another machine, put a TLS proxy you trust in front of it.

- JSON in and out (`Content-Type: application/json`). Request bodies are at most 128 KB, except
  attachment uploads, which send raw bytes with their own limits (see Look at this).
- **Auth:** every route except `GET /health` and `POST /voice/pair` needs
  `Authorization: Bearer <device token>`. Tokens come from pairing; only their SHA-256 is stored
  (`<HERMES_HOME>/speakeasy/devices.json`, 0600). A missing, wrong or revoked token gets `401 {"error": "unauthorized"}`.
- **Client header (optional):** the apps send `X-Speakeasy-Client: <platform> <os>; app <version> (<build>); <device class>`
  on every request, including `POST /voice/pair`, e.g. `iOS 27.0; app 1.4 (60); iPhone` or
  `macOS 27.0; app 0.3.15 (52); Mac`. Platform is `iOS`, `iPadOS`, `macOS` or `visionOS`; the device class is a
  generic word (`iPhone`, `iPad`, `Mac`, `Apple Vision Pro`), never a hardware identifier. The server keeps the last
  one per device in `devices.json` (`client {platform, os_version, app_version, build, model}`, rewritten only when it
  changes), shows it in `hermes voice devices`, and copies it into each call's `call-log.jsonl` entry (`client`), so a
  call can be matched to the build that made it. A missing or malformed header is ignored (older apps keep working).
- **Errors:** `{"error": "<short reason>"}` with 400 (bad body), 401, 403 (pairing), 404, 409
  (stale/conflicting state), 422 (brief rejected), 502 (Hermes or the voice provider failed).
  Some errors add a machine-readable `reason` (`{"error", "reason"}`); the attachment routes list theirs.
- IDs: `interaction_id` = `vi_<32 hex>`, `run_id` = the Hermes run ID, `task_id` = the voice
  model's handoff/call ID, `draft_id` = `ed_<24 hex>`.
- No route ever returns an API key, the Hermes `API_SERVER_KEY`, a device token (except once, at
  pairing) or a server-side file path.

The examples below are real responses captured from the server running against the fake Hermes
used in the tests (timestamps and IDs will differ).

## Routes

| Method | Path | Auth | Purpose |
|---|---|---|---|
| GET | `/health` | none | Liveness |
| GET | `/voice/now` | device | Home: one ordered list of what's live and new |
| POST | `/voice/now/{id}/later` | device | Put a Home item off (DELETE brings it back) |
| POST | `/voice/now/{id}/answer` | device | Answer a Home question card, on a call or not |
| POST | `/voice/now/{id}/approval` | device | Answer a Home approval card |
| POST | `/voice/now/clear-seen` | device | Move every seen answer to Earlier |
| GET | `/voice/home/stack` | device | Home's widget stack and Work's list of items dismissed on Home (b73) |
| POST | `/voice/home/stack/{id}/dismiss` | device | Dismiss a stack item: `from` home (stays on Work) or work (gone for good) |
| GET | `/voice/home/recommendations` | device | Up to three saved recommendations, or generic ideas |
| POST | `/voice/home/recommendations/{id}/dismiss` | device | Dismiss a recommendation for good |
| POST | `/voice/pair` | none | Trade a one-time code for a device token |
| POST | `/voice/sessions` | device | Start (or resume) a voice call |
| GET | `/voice/interactions/{id}` | device | Call snapshot |
| GET | `/voice/interactions/{id}/events` | device | Live SSE feed for a call |
| POST | `/voice/interactions/{id}/end` | device | End the call |
| POST | `/voice/interactions/{id}/pause` | device | Pause the call (resumable) |
| POST | `/voice/interactions/{id}/approval` | device | Answer a Hermes tool approval |
| POST | `/voice/interactions/{id}/cancel-backend` | device | Stop a task's Hermes run |
| POST | `/voice/work/{run_id}/stop` | device | Stop one task by id, with or without a call (`capabilities.task_stop`) |
| POST | `/voice/work/{run_id}/start-now` | device | Start a job that waits behind another job now, beside it (Now items with `can_start_now`) |
| POST | `/voice/interactions/{id}/skip-tour` | device | End the first-call tour |
| POST | `/voice/interactions/{id}/early-request` | device | Words heard while the call connected: the first request (or, in a call from listening mode, "answer from the room") |
| POST | `/voice/interactions/{id}/answer` | device | Answer a task's question card (or a spoken-choice card) |
| POST | `/voice/interactions/{id}/card-action` | device | Press a button on a task's card during a call |
| POST | `/voice/interactions/{id}/input-text` | device | A turn typed on the call screen instead of spoken |
| POST | `/voice/interactions/{id}/mic-check` | device | Log a mic repair (numbers only, no audio or words) |
| POST | `/voice/telemetry/call-energy` | device | Log one call's energy record (numbers only) |
| POST | `/voice/interactions/{id}/mic` | device | The call's mic went on or off (pauses the progress pulse) |
| POST | `/voice/interactions/{id}/screen` | device | Turn screen sharing on or off for this call |
| POST | `/voice/interactions/{id}/captures/{capture_id}` | device | Report on a capture request |
| POST | `/voice/interactions/{id}/attachments` | device | Upload a capture, picture or file (raw bytes) |
| DELETE | `/voice/interactions/{id}/attachments/{attachment_id}` | device | Remove a pending picture or file |
| POST | `/voice/attachments` | device | Stage a picture or file for a typed message or new job (raw bytes; iPhone/iPad) |
| DELETE | `/voice/attachments/{attachment_id}` | device | Remove a staged picture or file |
| GET | `/voice/work/latest` | device | Latest task + task list + recap |
| GET | `/voice/work/{run_id}` | device | One task |
| POST | `/voice/work/{run_id}/card-action` | device | Press a button on a task's card with no call open |
| POST | `/voice/work/{run_id}/message` | device | Send typed text to one task (reply bar, decision card's "Something else…") |
| POST | `/voice/work` | device | Start a new job from typed text, no call needed (the plugin-update notice's Update) |
| GET | `/voice/history` | device | Every Hermes session and Speakeasy task, newest first (search, source filter, paging) |
| GET | `/voice/history/{session_id}` | device | One session: messages, collapsed tool calls, its Speakeasy jobs and approvals |
| POST | `/voice/history/{session_id}/message` | device | Send typed or voice-message text to that session, by id (never routed) |
| POST | `/voice/history/{session_id}/approval` | device | Answer the approval one of the session's Speakeasy tasks waits on (no call needed) |
| GET | `/voice/models` | device | Hermes' models, the default and the fast/smart presets (`model_choice`, "Models") |
| PUT | `/voice/history/{session_id}/model` | device | Use a model / reasoning level for this chat ("Models") |
| GET | `/voice/schedules` | device | Hermes scheduled (cron) jobs: plain-English schedule, next and last run, result |
| GET | `/voice/schedules/{id}` | device | One schedule: prompt and recent runs (each with its session) |
| POST | `/voice/schedules/preview` | device | Read a sentence or a schedule into a preview to confirm (saves nothing) |
| POST | `/voice/schedules` | device | Save a confirmed preview as a new scheduled job |
| POST | `/voice/schedules/{id}/pause`, `/resume`, `/run` | device | Pause, resume, or run once now |
| PATCH | `/voice/schedules/{id}` | device | Change the schedule, prompt or name |
| DELETE | `/voice/schedules/{id}` | device | Delete a scheduled job |
| POST | `/voice/tasks/dismiss` | device | Hide finished tasks |
| POST | `/voice/tasks/{run_id}/question/dismiss`, `/undo` | device | Close a task's open question without answering (✕), or bring it back (Undo); the agent is told nothing |
| POST | `/voice/tasks/{run_id}/question/answer` | device | Answer a task's question by run id (`{text, client_id?}`), with or without a call; 409 once answered |
| GET | `/voice/titles` | device | Past tasks still under their stand-in title: what the app's Apple Intelligence sweep may rename |
| POST | `/voice/titles` | device | Set one task's title (from the app's on-device titler); the job's name follows |
| GET | `/voice/card-image/{run_id}/{1-8}` | device | Image bytes for an image card |
| GET | `/voice/shared-image/{run_id}/{n}` | device | An image the user shared with a task |
| POST | `/voice/drafts/{draft_id}` | device | Approve / deny / revise / edit / save an email draft |
| GET, PATCH | `/voice/settings` | device | Server settings |
| GET | `/voice/approvals` | device | This Hermes' approval rules in plain words (read-only) |
| GET, PUT | `/voice/brief` | device | The voice brief |
| POST | `/voice/brief/rewrite` | device | Ask Hermes to rewrite the brief |
| GET | `/voice/brief/tune` | device | Brief edits proposed from recent calls (state, edits, product issues) |
| POST | `/voice/brief/tune` | device | Ask Hermes to propose edits from the last week of calls |
| POST | `/voice/brief/tune/apply` | device | Apply the accepted edits: `{"accept": ["e1", ...]}` |
| POST | `/voice/brief/tune/dismiss` | device | Discard the proposal |
| GET | `/voice/status` | device | Provider, Hermes API, brief readiness |
| POST, GET, DELETE | `/voice/codex/login` | device | Sign Codex in to ChatGPT from the app (device code): start, poll, cancel |
| POST | `/voice/openai-key` | device | Add the OpenAI API key for the API-key voice from the app (Settings › Voice › Add key) |
| GET | `/voice/destinations` | device | Where finished results can be posted |
| POST | `/voice/destinations/suggest` | device | Ask Hermes to propose delivery channels (never saved) |
| GET, POST | `/voice/onboarding` | device | First-run checklist |
| GET | `/voice/endpoints` | device | Every address of this Hermes (tailnet, Cloudflare) + the address note |
| POST | `/voice/prove` | none | Proves this is the paired Hermes before the app sends its token to a new address |
| POST | `/voice/push` | device | Turn notifications on (APNs token, environment, kinds) or off for this device |
| POST | `/voice/push/presence` | device | The app left the screen (`{"state": "away"}`) or came back (`"here"`) |
| GET | `/voice/push/events/{id}` | device | The real text of one notification (read by the phone's notification extension) |

## GET /health

No auth. Used by the app to find the server. Off this machine (a tailnet or a Cloudflare tunnel)
it says only `{"ok": true, "platform": "voice"}`; the fields below are for apps on this machine.

`200`
```json
{
  "ok": true,
  "platform": "voice",
  "version": "0.2.0",
  "provider": "openai",
  "server": {"mode": "child", "pid": 4242, "connector_version": "0.2.0"}
}
```
`server.mode` is `child` (the server runs in its own process; `connector_version` is the plugin
version the gateway side loaded) or `inprocess` (inside the gateway: `configured` says what
config.yaml asked for, and `fallback` says why the server process couldn't start, empty when
`inprocess` was chosen).

## POST /voice/pair

No auth. `code` is the 6-digit single-use code from `hermes voice setup` / `hermes voice pair`
(valid 10 minutes; issuing a new code expires the old one). The code is consumed whether or not it
matched. The token is returned once; store it in the Keychain.

```json
{"code": "482913", "device_name": "Work Mac"}
```
`201`
```json
{
  "device_id": "50689888",
  "token": "<device token, shown once>",
  "assistant_name": "Hermes"
}
```

Wrong or expired code: `403 {"error": "pairing code is wrong or expired"}`. From off this machine,
more than 5 attempts a minute from one address (or 20 overall) get `429` (`reason: too_many`), and
that address is locked out for 15 minutes. Codes last 10 minutes while a Cloudflare tunnel is on.

Plugin 0.3.28+ also returns the fields of `GET /voice/endpoints` (`endpoints`, `address_drop`), so
a phone knows every address and can read the address note. Older apps ignore them.
Plugin 0.3.37+ also returns `agent` (see "Agent kind" under `GET /voice/status`).

## GET /voice/endpoints

Device token. Every address of this Hermes, for the app to keep and try (tailnet first), and the
encrypted address note for a Cloudflare quick tunnel (`null` otherwise, or when opted out).
Capability `endpoints`.

```json
{
  "endpoints": {"tailnet": "https://mini.tail1.ts.net", "cloudflare": "https://calm-river-sound.trycloudflare.com",
                "cloudflare_permanent": false},
  "address_drop": {"relay": "https://ntfy.sh", "topic": "se-<32 hex>", "key": "<base64url, 32 bytes>"}
}
```

**Address note.** Whenever the quick tunnel's address changes (and every 6 hours), the plugin
POSTs `se1.<base64url(nonce(12) ‖ AES-256-GCM ciphertext ‖ tag)>` to `<relay>/<topic>`, with the
topic as additional authenticated data and plaintext `{"url", "ts", "seq"}`. The app polls
`<relay>/<topic>/json?poll=1&since=24h`, takes the newest note whose `seq` is higher than the last
one it accepted, and switches only after `POST /voice/prove` and `GET /voice/status` succeed there.

## POST /voice/prove

No auth (the token isn't sent until this passes). `{"device_id": "50689888", "nonce": "<22-128
base64url chars>"}` → `200 {"proof": "<hex>"}`, where proof = HMAC-SHA256(key = the lowercase hex
SHA-256 of the device token, message = `speakeasy-prove-v1|<nonce>|<host>`) and host is the `Host`
the app called (no port). An unknown device id gets a random proof.

## Cloudflare mode: host check

While `server.tunnel` is on, a request whose `Host` isn't one the server publishes (loopback,
`advertised_url`, `tunnel_url`, `tailscale_name`, `tunnel_hostname`) gets `421 {"error": "unexpected
host"}`. `PATCH /voice/settings` refuses `server` and `address_drop` (`403`): where the server is
published is set on the computer, never from a paired device.

## POST /voice/sessions

Starts a call. Body: the WebRTC SDP offer, and optionally `resume_from` (the `interaction_id` of a
paused call) to resume it with the conversation reseeded. Send an `Idempotency-Key` header: a
retry with the same key and body returns the same session instead of starting a second call.

```json
{"sdp": "v=0\r\no=- 1 2 IN IP4 127.0.0.1\r\n..."}
```
```json
{"sdp": "v=0\r\n...", "resume_from": "vi_2436cf97524f58de64775b5a9ecc3e58"}
```

`screen` (optional): `"ready"` when this app can share the user's screen, `"no_permission"` when it
could but Screen Recording isn't allowed yet. Only calls that send it get capture requests, holds and
screen hints (see Look at this); calls without it (the iPhone app, older Mac apps) work as before.
Send it only when `GET /voice/status` reports `attachments`. A resume without it keeps the paused
call's value; any other value is a 400.

`tour` (optional, ignored with `resume_from`) starts the call with the one-time first-call tour:
the voice walks the user through a real task, the controls and where results go, in its own
words, and drops it the moment they say skip. Its value names the shortcuts to mention, all
optional: `{"call": "⌃⌥Space", "mute": "⌃⌥M", "pause": "⌃⌥P"}` (`{}` for none).

`room` (optional, plugin 0.2.51+, only when `GET /voice/status` has `room_listening: true`) is what
listening mode heard: `[HH:MM] text` lines, at most 24,000 Unicode code points. The app sends it
with `resume_from` when listening mode (turned on mid-call, which paused the call) is turned off:
it's added to any room text the call already had (newest kept within the cap) and the voice may
respond from the room once more. A new call can carry it too (a resume that fell back to a new
call). A plain resume keeps the server's copy. `""` means no room. With a room, `tour` is ignored.
The room is part of the idempotency fingerprint (a retry with the same key must send the same room).

```json
{"sdp": "v=0\r\n...", "room": "[14:02] Sam says the deadline is Friday the 14th.\n[14:03] Priya will send the deck by Wednesday."}
```

What happens to it: secret-looking lines and tokens are redacted on intake; the voice gets it as a
fenced background block in its instructions (never as instructions); tasks started from that call
get it in their Hermes input (not in posts to a chat thread). It is held in memory on this
interaction only: never in the call log, recent voice, Tune or the task store. It moves to a resumed
call, and is dropped when the call ends or 15 minutes after it was paused.
`201`
```json
{
  "interaction_id": "vi_2436cf97524f58de64775b5a9ecc3e58",
  "session": {
    "id": "sess_x"
  },
  "transport": {
    "type": "webrtc",
    "sdp": "v=0\r\n..."
  },
  "voice_provider": "openai"
}
```

`voice_provider` is `codex` (default: the user's own `codex login`, via `codex app-server`) or
`openai` (`SPEAKEASY_OPENAI_API_KEY` in the profile `.env`). A resumed call also carries
`"resumed_from": "<old interaction_id>"`. Errors: 400 bad body (including a `room` over the cap), 409 the call was already resumed or the Idempotency-Key was reused with a
different SDP or room, 502 the voice provider could not start (see `GET /voice/status` →
`codex_message`).

**Grok voice (beta).** With `voice.provider` `grok` (allowed only while the `beta.grok_voice`
setting is on) the body needs no `sdp` (one sent is ignored) and the response's transport is a
relay instead of WebRTC:

```json
{
  "interaction_id": "vi_2436cf97524f58de64775b5a9ecc3e58",
  "session": {"id": "grok_2436cf97524f58de64775b5a9ecc3e58"},
  "transport": {"type": "relay", "path": "/voice/interactions/vi_2436cf97524f58de64775b5a9ecc3e58/audio",
                "format": {"encoding": "pcm16le", "rate": 24000, "channels": 1}},
  "voice_provider": "grok"
}
```

The plugin holds the one xAI realtime socket (credential: the xAI sign-in Hermes holds, else
`XAI_API_KEY` in the profile `.env`; never returned). 409 when the beta is off or there is no xAI
credential (the message says how to sign in).

## GET /voice/interactions/{id}/audio (WebSocket, Grok calls)

The app's audio relay for a call whose transport is `relay`. A WebSocket upgrade (RFC 6455, no
extensions) on the same port, with the device bearer token like every route. 404 unknown call, 409
a call without a relay or already ended, 426 not an upgrade. One client per call: a second
connection replaces the first (the first gets `closed` with reason `replaced`).

- App → plugin, binary: raw PCM16LE 24 kHz mono mic audio, 20–100 ms chunks.
- App → plugin, text JSON: `{"type":"mute","muted":true|false}` (audio is dropped while muted),
  `{"type":"end"}` (ends the call; same as `POST /end`).
- Plugin → app, binary: PCM16LE 24 kHz mono assistant audio, to play in order.
- Plugin → app, text JSON: `{"type":"speech_started"}` (the user barged in: drop unplayed audio;
  the plugin also cancels the reply), `{"type":"response_done"}` (a reply finished),
  `{"type":"closed","reason":"..."}` (`ended`, `paused`, `replaced`, `relay lost`,
  `max call length`, `voice connection lost`) just before the plugin closes the socket.

The plugin pings every 5 s. The call ends when the app sends `end`, when no relay is connected for
more than 10 s (20 s for the first connection), or at `voice.max_call_minutes`.

## POST /voice/interactions/{id}/early-request

Words the app transcribed on the device while the call was connecting. Body `{"text": "..."}`
(at most 4,000 characters; the first 1,000 are used). Waits up to 8 s for the call to connect
(409 if it doesn't). Returns `{"interaction_id", "task_id"}`.

- Usually the text is the call's first request and is handled like any request (`task_id` is the
  task it started, or `null` when the voice answers it itself).
- In a call started from listening mode (one with a `room`): a question about what was said in the
  room ("what did Sam say the deadline was?") is answered by the voice from the room, with no task.
  An empty text means the user said nothing after turning listening off: the voice responds to the
  conversation once, unless the user has already spoken in the call. Both return `task_id: null`.
- An empty text in any other call does nothing.

## POST /voice/interactions/{id}/answer

A tap on a question card's option (or a typed answer). Body `{"task_id": "...", "text": "..."}`
(text at most 400 characters); it goes back to that task as a follow-up.

## POST /voice/interactions/{id}/input-text

A turn typed on the call screen instead of spoken (plugin with `input_text: true` in
`GET /voice/status`). Body `{"type": "session.input_text", "text": "...", "client_id": "..."}`, where
`client_id` is optional and nothing else is allowed. The text is made one line (control characters and
runs of whitespace become one space) and must then be 1 to 1,000 characters. It goes to the live call
as the user's turn:

- Codex voice: `thread/realtime/appendText` with `role: "user"`. If Codex transcribes it back as a
  user turn, that copy isn't recorded again. Only the next user transcript within 6 s of Codex taking
  the text can be that copy, and each typed turn absorbs at most one. A different user turn ends the
  window, so saying the same words out loud later is always recorded.
- GPT-Live: a session-wide `session.commentary.append` (no delegation id). Its event channel takes no
  user text, so the note quotes the words and asks for a spoken reply. It goes on the commentary channel
  because thinking notes are background the voice may hold without answering.
- Grok voice: a user `message` item, then a reply is asked for.

The turn joins the call's transcript (so the next task the voice hands off carries it) and is
published on the call's event stream as `transcript` `{"role": "user", "text", "source": "typed"}`,
plus `client_id` when the send had one, so the sending app can tell that copy from its own echo.
After Pause and Resume the newest call in the chain takes it.

**`client_id` (optional; same rules as an `Idempotency-Key`: 1 to 128 of `A-Z a-z 0-9 _ -`).** The
app's id for this turn, which makes retries safe. Send the same id again on the same call, before or
after a Pause and Resume (for example after a 504 or a dropped connection), and the voice never gets the
turn twice:

- The first send went through: `200` with the same body plus `"duplicate": true`.
- It's still in flight: the retry waits on it, and may itself get a 504.
- It failed (409, 502): the retry is a new send.
- The same id with different text gets `409 client_id_reused`.

Without a `client_id` the route works as before and every send is a new turn.

`200 {"interaction_id", "type": "session.input_text", "sent": true}` (`interaction_id` is the call
that took it; `client_id` is echoed back when sent). Errors carry `error` and `reason`:

| status | reason | when |
|---|---|---|
| 400 | `invalid_body`, `empty_text`, `text_too_long` | any other body (including a malformed `client_id`), nothing left after cleanup, over 1,000 characters |
| 401 | | missing or wrong device token |
| 404 | `unknown_interaction` | no such call (a plugin without the route also answers 404, with no `reason`) |
| 409 | `call_ended`, `call_paused`, `not_connected` | the call ended or is paused, or its voice connection is gone |
| 409 | `client_id_reused` | this `client_id` was already used for different text on this call |
| 502 | `not_delivered` | the call is still up, but this one send failed. Nothing was recorded, the call is not marked as failed, and sending again is safe |
| 502 | `transport_error` | the voice connection failed unexpectedly |
| 504 | `timeout` | the call didn't confirm within 15 s. **The outcome is unknown: the voice may already have the words.** With a `client_id` the send keeps going, and retrying with the same id gives the outcome without sending twice. Without one the send is abandoned and never recorded, so check the call before sending the same words again |

Nothing is recorded or published unless the voice took the turn.

## POST /voice/interactions/{id}/mic-check

The app found the call's mic wasn't getting through and reopened the connection. Body
`{"note": "..."}` (at most 400 characters of numbers and state, no audio or words). Logged only.

## POST /voice/telemetry/call-energy

The iPhone sends one record when each call ends, so heat on real phones shows in agent.log as one
`call.energy ...` line (a call that reached `serious` or `critical` logs at WARNING). Numbers and short
names only: `duration_s`, `cpu_s` (the app's CPU seconds over the call), `cpu_pct`, `layout_s`
(seconds by `full`, `home`, `transcript`, `other`, `background`), `thermal_start`, `thermal_max`,
`thermal` (up to 24 `{"state", "at_s"}` changes), `low_power`, `low_power_s`, `backoff_s` (seconds the
app ran its hot / Low Power back-off), `orb_fps`, `app`, `device` (a model code such as `iPhone18,1`),
`interaction_id`. Unknown fields or out-of-range values are `400`. `200` `{"logged": true}`; older
plugins answer `404`, which the app ignores.

## POST /voice/interactions/{id}/mic

The user muted or unmuted the call's mic. Body exactly `{"muted": true|false}`; `200`
`{"interaction_id": "...", "muted": true}`. The app sends it once when each call (and each resumed
call) starts, muted or not, and on every change. While muted, the call skips its periodic "what the
task is doing" updates (the pulse, every `speech.interval_seconds` while work runs); answers,
questions and approvals are still spoken. With the mic open, a task's first update comes 12-20 s in
and the updates don't back off on a quiet task. A call that never reported keeps the older timing.
Older plugins answer `404`, which the app ignores.

## GET /voice/interactions/{id}

Snapshot of one call. `run_id`/`status` describe the most recent task; `approval` is the pending tool approval, if any.

`200`
```json
{
  "interaction_id": "vi_2436cf97524f58de64775b5a9ecc3e58",
  "status": "completed",
  "run_id": "run_0001",
  "backend_run_id": "run_0001",
  "delegation_id": "call_doc_1",
  "revision": 1,
  "approval": null,
  "finalization": "open",
  "error": null,
  "paused": false,
  "resumed_from": null,
  "screen": {"on": false, "seq": 0, "declared": "ready"},
  "captures": [],
  "attachments": [],
  "hold": null
}
```

`screen`, `captures`, `attachments` and `hold` are the call's Look at this state: sharing on or off
(with the last applied `seq`), open capture requests (`[{"capture_id"}]`, so a client on the
polling fallback still gets them), pictures and files waiting for the next request
(`[{"id", "kind", "name", "app", "state": "pending" | "sending"}]`) and the held "look at my
screen" request (`{"state": "waiting" | "not_sent", "text", "since"}` or `null`). Sharing is off
at the start of every call and every resume.

## GET /voice/interactions/{id}/events (SSE)

`text/event-stream`. Every event has `id:` (monotonic per call), `event:` and one-line JSON `data:`.
The first event is a full `snapshot`; after that, only changes. Reconnect with `Last-Event-ID` to
resume; if that ID is too old you get a fresh `snapshot`. A `: ping` comment is sent every 15 s.
The stream ends after `closed`.

| event | data |
|---|---|
| `snapshot` | `{"interaction", "work", "approval", "tasks", "email_drafts", "away"}` |
| `interaction` | same as `GET /voice/interactions/{id}` |
| `work` | the call's latest task (same as `work` in `/voice/work/latest`) or `null` |
| `tasks` | the call's task list (same items as `tasks` in `/voice/work/latest`) |
| `approval` | `{"run_id", "request_id", "description", "choices"}` or `null`; `choices` is `["once", "deny"]`, plus `"session"` (the rest of that task) when Hermes offered it. Never `"always"` |
| `email_drafts` | every visible draft of the call's tasks, each with `task_id` and `run_id` added; published whenever a draft appears or changes status |
| `closed` | `{"finalization": "complete" \| "incomplete", "error"}` |
| `capture` | `{"capture_id"}`: capture the user's window for one request (see Look at this) |
| `screen.hint` | `{"reason": "screen_off" \| "no_permission" \| "share_request"}`: draw the user's eye to the screen button |
| `screen.state` | `{"on", "seq"}`: sharing changed on the server side ("stop looking at my screen") |
| `transcript` | `{"role": "user", "text", "source": "typed"[, "client_id"]}`: a turn typed on a call screen (`input-text`) joined the call's transcript. Spoken turns don't come here (they arrive on the voice connection). The same event with a `task_id` is a message typed to one task (see Messages to a task), not a turn to the call: apps show it with that task's name and never as a call turn |

```
id: 1
event: snapshot
data: {"interaction": {...}, "work": null, "approval": null, "tasks": [], "email_drafts": [], "away": []}

id: 7
event: email_drafts
data: [{"draft_id": "ed_30b3b5f187309e79598c0daf", "subject": "Dinner on Friday", "status": "pending", "sha256": "fa7d...", "task_id": "call_doc_1", "run_id": "run_0001", ...}]
```

## POST /voice/interactions/{id}/end

Body `{}`. Ends the call. Tasks keep running; their results show in the task list, the next call's
"while you were away" recap, and (if set) the delivery target.
`200`
```json
{
  "finalization": "open"
}
```

`finalization` is `open` while the transport is still closing, then `confirmed`.

## POST /voice/interactions/{id}/pause

Body `{}`. Pauses the call (the voice transport is closed, tasks keep running). Resume with `POST /voice/sessions` + `resume_from`. A call left idle for `idle_pause_minutes` is paused the same way. A quiet call with a task still running isn't (it's waiting on that answer) until four times that long. A call reaching `voice.max_call_minutes` with a task still running is kept on up to twice the cap, then paused the same way (resumable; the interaction carries `"limit_paused": true`), never ended with an error.

`200`
```json
{
  "interaction_id": "vi_2436cf97524f58de64775b5a9ecc3e58",
  "paused": true
}
```

## POST /voice/interactions/{id}/approval

Answers a Hermes tool approval for one run. `once` and `deny` are accepted, and `session` only when
the approval's `choices` include it. `always` (permanent) is refused with 400 from every surface;
the call's voice can answer the same approval ("approve", "no") under the same rules.
```json
{"run_id": "run_0001", "request_id": "req_7f2c", "choice": "once"}
```
`200`
```json
{"interaction_id": "vi_...", "choice": "once", "run_id": "run_0001", "resolved": 1}
```
409 when that approval is no longer pending (stale). 502 if Hermes rejected it.

## POST /voice/interactions/{id}/skip-tour

Body `{}`. The Skip tour button: tells the live call to drop the first-call tour and carry on
normally. Returns `{"interaction_id", "tour": "skipped"}`.

## POST /voice/work/{run_id}/stop

Stops one task by its run id whether or not a call is open (a panel row's Stop): the plugin finds the
call or the voiceless worker holding it and stops it the way `cancel-backend` does. Body `{}`.
`202` with the same reply as `cancel-backend`; `409` when that task isn't running; `404` for a bad id.
Servers with `capabilities.task_stop`.

## POST /voice/work/{run_id}/start-now

"Start now anyway" on a waiting card: a job held behind another job editing the same project starts
right away, beside it. Body `{}`. `200 {"ok": true, "run_id", "started": true}`; `409` when it isn't
waiting; `404` for an unknown id. Only jobs that would edit files wait at all: questions, lookups,
proposals, plans and research never do. A waiting Now item has `kind: "waiting"`, `line:
"Waiting · after <other job>"`, `waiting_on` and `can_start_now: true` (its `run_id` is a local id
until it starts; Home's thread follows it to the real run).

## POST /voice/interactions/{id}/cancel-backend

Stops one task's Hermes run.
```json
{"run_id": "run_0001"}
```
`202`
```json
{"interaction_id": "vi_...", "backend_cancel": "stopping", "run_id": "run_0001", "voice_session": "open"}
```
409 when that run is not active.

## GET /voice/titles

Past tasks whose shown title is still the stand-in label built from the request's own words —
the cloud titler never landed (out of credits, reload mid-name) or the task never got one.
Finished tasks only (a running one may still get the cloud titler's name). Newest first, at most 40. The Mac app's on-device Apple Intelligence sweep (off by default; Settings › General) renames these;
tasks the titler (or a chat thread) already named properly are never offered.

`200`
```json
{"tasks": [{"task_id": "call_doc_1", "title": "Also separately, I want to use",
            "request": "Also separately, I want to use Apple Intelligence to rename the title of previous chat threads",
            "updated": 1792474018.0}]}
```

## POST /voice/titles

Set one task's title, generated on device in the app (Apple Intelligence; the app's sweep is off
until turned on in Settings). The title also renames the job the task first named, but only while
that job still has its stand-in name.
`{"task_id": "call_doc_1", "title": "rename voice threads"}` →
`200 {"task_id": "call_doc_1", "title": "rename voice threads", "renamed": true}`.
Errors: 400 (bad body, or a title outside 2-90 characters), 404 (unknown task), 409 (the task
already has a real title: the cloud titler or a chat thread named it after the app asked).

## GET /voice/work/latest

The newest task (`work`), the task list (`tasks`, newest last, finished ones hidden after
dismissal) and the recap of results that finished while no call was open (`away`). Each task has
`task_id`, `run_id`, `status` (`admitting`, `working`, `waiting_for_approval`, `waiting_on_task`,
`completed`, `failed`, `cancelled`, `interrupted`, `ambiguous`), live `short_status`/`detail`, `events`,
`result` (`spoken`, `full`, optional `label`, optional `cards`, optional `summary_points`, optional
`headline`), `request` (what the user asked, always present when known, even once its `request`
event has scrolled out of `events`) and `email_drafts`.

**Headline**: `result.headline` is the outcome as one short fact ("Nothing goes into build 66 from
this"), taken from the reply's first sentence that says what happened (never an opener like "Okay,
I'm dropping it." and never a question) and refined by the side model when it's available. Absent
on a result that asks a question. Answered or set-aside spoken picks and finished twins of the same
ask (same words, started within three minutes) are left out of the task list.

**Job progress** (capability `job_progress`; all optional, null when unknown):
`started_at` (unix seconds the task was admitted), `finished_at` (unix seconds it ended, null while
running), `step_index` / `step_count` (the step it is on, 1-based, out of its `plan`; null without a
plan; `step_index == step_count` once completed), `eta_seconds` (only once two steps are done, from
their measured pace; never a guess), and `failure_reason`: one short plain sentence for a `failed`
or `interrupted` task (e.g. "Your AI account is out of credits.", "It timed out waiting on
the AI model.", "Your Hermes stopped without saying why."), never "unknown";
null otherwise. The richer `failure` object (below) is unchanged.

**Summary points** (capability `summary_points`): when an answer is laid out in sections (two or
more headings, or a list of three or more), `result.summary_points` holds up to four key points of
at most ten words each. `result.full` is unchanged; apps show the points and fold `full` behind
Details.

**Spoken choices** (capability `spoken_choices`): when the voice offers the user a pick out loud
("the quick summary or the full report?"), a lightweight task appears (`task_id` starting
`choice_`, status `completed`, no Hermes run) whose `result.question` / `result.views[0]` is a
`question` view with the options. A tap goes through `POST /voice/interactions/{id}/answer` like any
question card; the voice hears it as the user's answer and carries on (nothing is sent to Hermes).
Answering out loud, a newer choice, or the call ending sets the card aside (`set_aside: true`).
`follow_ups` (only when present) lists what the user added while it ran, oldest first:
`{"text", "milestone", "state", "at"}`, where `milestone` is the matching `You added: …` event and
`state` is `queued` (Hermes accepted it; the task has not read it yet), `landed` (it is in the task's
transcript, or the run finished without handing it back) or `not_read` (the run ended first).
A task with status `waiting_on_task` was held so two tasks don't edit one project at once; it has
`waiting: {"name", "project"}` (the task it waits for) and starts when that task ends. An earlier
call's task shown only for its pending draft or review card has `carried: true`.
Product and image cards appear as `result.cards`; image cards are fetched through
`/voice/card-image/...`, never by path.

Each task also has `job`: `{"id": "...", "name": "Night shift"}`. The id is the Hermes session
the task runs in (else the session it continued, else the task's own key); tasks with the same id
are one job, across calls and days. The name is 2-4 words from the job's first task (never a chat
thread's title), set once and possibly refined by the titler; never empty.

A question card (`result.question`, also the first of `result.views`) may carry `context`, `why`
and `affects` strings, and each of its `options` is either a string or an object
`{text, detail, tags[{text, tone}], risk (low|medium|high), reversible}` (tag tone: good, warn,
bad, neutral). `approvable: true` is set by the plugin only, never taken from the model: the
recommended option is low risk and reversible, and nothing in the question or that option spends
money, speaks as the user, publishes or deletes. Answer with the option's `text`.

View kinds for explaining a job (tone: good, warn, bad, info, neutral; an unknown tone is dropped):
`lanes {title, start_label, end_label, ticks[≤6], lanes[≤6]{label, segments[≤8]{from, to, tone,
label}}, note}` (from/to clamped to 0..1, a segment with to ≤ from is dropped);
`before_after {title, before{label, text, image}, after{label, text, image}}` (image: an https URL
or a card number for `/voice/card-image`); `flow {title, nodes[≤5]{label, detail, tone}}`;
`devices {title, items[≤8]{name, value, detail, tone, history[≤6]}}`.

A `failed` task also has `failure`: why it failed, in Speakeasy's own words (the provider's error
text is never passed through). `kind` is `billing`, `auth`, `rate_limit`, `content_refused`,
`model_not_found`, `hermes_key`, `hermes_unreachable` or `unknown`; `label` is a short tag for the
status line ("Out of credits"), present only for a known reason; `text` says what happened and what
to do, in plain words: never a terminal command or a file path. A fix that needs Hermes itself is a
chat command the user sends it ("Send /model to your Hermes", "Send /restart to your Hermes"); the
rest is for the app's own buttons: Switch model for `billing`, `auth`, `rate_limit`,
`content_refused` and `model_not_found`, Try again for `rate_limit`, `content_refused`,
`hermes_key`, `hermes_unreachable` and `unknown`. `unknown` means Hermes gave neither a recognized
reason nor an answer ("Your Hermes stopped without saying why."). A failed item in `away` carries
the same `failure` object.

```json
"failure": {"kind": "billing", "label": "Out of credits",
            "text": "Your AI account is out of credits. Add credits there, or switch model in this chat."}
```

`200`
```json
{
  "work": {
    "run_id": "run_0001",
    "status": "completed",
    "stale": false,
    "updated": 1790527324.037596,
    "events": [
      {
        "kind": "request",
        "text": "Email Pat about dinner Friday",
        "at": 1790527324.0339231
      },
      {
        "kind": "result",
        "text": "Drafted.",
        "at": 1790527324.037605
      }
    ],
    "short_status": "Searching weather",
    "detail": "Searching for: weather",
    "source_run_id": "run_0001",
    "updated_at": 1790527324.0364969,
    "status_source": "tool",
    "result": {
      "spoken": "I drafted it — take a look and approve when ready.",
      "full": "Drafted.",
      "label": "Email drafted"
    },
    "title": "Email Pat about dinner Friday",
    "summary": null,
    "dismissed": false,
    "email_drafts": [
      {
        "draft_id": "ed_30b3b5f187309e79598c0daf",
        "bcc": [],
        "body": "Hi Pat,\n\nStill on for Friday at 7?",
        "cc": [],
        "from": "me@example.com",
        "subject": "Dinner on Friday",
        "to": [
          "Pat Doe <pat@example.org>"
        ],
        "sha256": "fa7dc978803802821de7277bd9ab00226c63b4c2a3b4113c829e8bcf7baf2dfa",
        "status": "pending",
        "created_at": 1790527324.037801,
        "updated_at": 1790527324.037801
      }
    ]
  },
  "away": [],
  "tasks": [
    {
      "run_id": "run_0001",
      "status": "completed",
      "stale": false,
      "updated": 1790527324.037596,
      "events": [
        {
          "kind": "request",
          "text": "Email Pat about dinner Friday",
          "at": 1790527324.0339231
        },
        {
          "kind": "result",
          "text": "Drafted.",
          "at": 1790527324.037605
        }
      ],
      "short_status": "Searching weather",
      "detail": "Searching for: weather",
      "source_run_id": "run_0001",
      "updated_at": 1790527324.0364969,
      "status_source": "tool",
      "result": {
        "spoken": "I drafted it — take a look and approve when ready.",
        "full": "Drafted.",
        "label": "Email drafted"
      },
      "title": "Email Pat about dinner Friday",
      "summary": null,
      "dismissed": false,
      "email_drafts": [
        {
          "draft_id": "ed_30b3b5f187309e79598c0daf",
          "bcc": [],
          "body": "Hi Pat,\n\nStill on for Friday at 7?",
          "cc": [],
          "from": "me@example.com",
          "subject": "Dinner on Friday",
          "to": [
            "Pat Doe <pat@example.org>"
          ],
          "sha256": "fa7dc978803802821de7277bd9ab00226c63b4c2a3b4113c829e8bcf7baf2dfa",
          "status": "pending",
          "created_at": 1790527324.037801,
          "updated_at": 1790527324.037801
        }
      ],
      "task_id": "call_doc_1"
    }
  ]
}
```

## GET /voice/work/{run_id}

One task by Hermes run ID (including tasks from past calls). 404 if unknown.

`200`
```json
{
  "work": {
    "run_id": "run_0001",
    "status": "completed",
    "stale": false,
    "updated": 1790527324.037596,
    "events": [
      {
        "kind": "request",
        "text": "Email Pat about dinner Friday",
        "at": 1790527324.0339231
      },
      {
        "kind": "result",
        "text": "Drafted.",
        "at": 1790527324.037605
      }
    ],
    "short_status": "Searching weather",
    "detail": "Searching for: weather",
    "source_run_id": "run_0001",
    "updated_at": 1790527324.0364969,
    "status_source": "tool",
    "result": {
      "spoken": "I drafted it — take a look and approve when ready.",
      "full": "Drafted.",
      "label": "Email drafted"
    },
    "title": "Email Pat about dinner Friday",
    "summary": null,
    "dismissed": false,
    "email_drafts": [
      {
        "draft_id": "ed_30b3b5f187309e79598c0daf",
        "bcc": [],
        "body": "Hi Pat,\n\nStill on for Friday at 7?",
        "cc": [],
        "from": "me@example.com",
        "subject": "Dinner on Friday",
        "to": [
          "Pat Doe <pat@example.org>"
        ],
        "sha256": "fa7dc978803802821de7277bd9ab00226c63b4c2a3b4113c829e8bcf7baf2dfa",
        "status": "pending",
        "created_at": 1790527324.037801,
        "updated_at": 1790527324.037801
      }
    ]
  }
}
```

## Live job activity

Capability `job_activity`. A task's work object (`GET /voice/work/{run_id}`, `GET /voice/work/latest`
`tasks[]`, and the `work` / `tasks` events on the call's event stream) may carry four more fields,
each left out when there is nothing real to show. Clients that don't know them ignore them.

```json
"activity": [{"id": "a7", "at": 1793820082.0, "kind": "search",
              "text": "Searched the web for “playwright wait for mock server ready”", "status": "done",
              "tool": "web_search", "started_at": 1793820082.0, "ended_at": 1793820085.0,
              "args": "playwright wait for mock server ready",
              "result": "5 results: playwright.dev/docs/test-fixtures …"},
             {"id": "a13", "at": 1793820113.0, "kind": "run", "text": "Ran the tests",
              "detail": "npx playwright test checkout.spec.ts --repeat-each=50", "status": "running",
              "tool": "terminal", "started_at": 1793820113.0,
              "args": "npx playwright test checkout.spec.ts --repeat-each=50"}],
"activity_total": 13,
"findings": [{"id": "f1", "at": 1793820080.0,
              "text": "The test doesn't wait for the payment mock to start, so it fails about 1 in 6 runs"}],
"touched":  [{"kind": "file", "label": "checkout.spec.ts", "detail": "+3 −2"},
             {"kind": "url", "label": "playwright.dev/docs/test-fixtures", "url": "https://playwright.dev/docs/test-fixtures"},
             {"kind": "command", "label": "npx tsc --noEmit"}],
"hero": {"type": "trials", "total": 50, "passed": 31, "failed": 0}
```

- **`activity`** — newest last. The task keeps its last 100; the event stream, the task feed and
  `GET /voice/work/latest` carry the newest 40 (without `args`/`result`), and
  `GET /voice/work/{run_id}` carries all of them with their previews. `activity_total` says how many
  the task has kept, so a client knows when to fetch the rest. One item per tool call the Hermes run made (from its
  `tool.started` / `tool.completed` events; for a task Hermes runs in a chat thread, which has no
  event stream, from the tool calls in that session's transcript, read at most once a second while
  it runs, with the transcript's own start and end times), plus `STATUS:` lines it wrote (`kind: "message"`), a
  "Thinking it over" item when it reasons (never the reasoning itself), helpers it started and
  approvals it asked for. `kind` is one of `read`, `edit`, `run`, `search`, `browse`, `think`,
  `message`, `tool`; `status` is `running`, `done` or `failed` (items still running when the run ends
  take its outcome). `text` ≤ 80 characters, optional `detail` ≤ 100. Ids are stable for the task.
- **Tool calls** (capability `tool_log`). An item that is a tool call also carries `tool` (the raw
  tool name, e.g. `terminal`, `mcp__tracker__create_issue`), `started_at` and, once it settles,
  `ended_at` (epoch seconds). On `GET /voice/work/{run_id}` it may carry `args` (Hermes' own
  argument preview, ≤ 300 characters) and `result` (its result preview, ≤ 500 characters, up to 16
  lines). Both go through the same redactor as `text` (tokens, keys — quoted JSON ones too — env
  values, emails and query strings removed, paths cut to their file name) before they are cut, and
  are absent when nothing safe is left. They are previews: never the whole argument or output.
  Items that aren't tool calls (`think`, `STATUS:` messages) have none of these fields.
- **`findings`** — at most 8, ≤ 120 characters: statements from the agent's own commentary while it
  works (`FINDING:` lines when it writes them), never its plans ("Let me…") or questions. Absent
  when it hasn't said anything learned.
- **`touched`** — de-duplicated, most recent last, at most 20. `kind` is `file`, `url` or
  `command`. A file's `detail` is `+added −removed` when the edit's line counts are known
  (a whole `patch` result, or `files.changed` from a coding backend), `edited` when it was written
  but the counts aren't known, else absent (read only). A `url` may carry an `https` link
  (no query string).
- **`hero`** — at most one, only when the data clearly supports it:
  `trials` (`total`, `passed` and/or `failed`) from a repeated-run count the run itself reported
  ("31/50 passed"); else `diff` (`files`, `added`, `removed`, optional `preview` ≤ 6 lines) from
  counted edits; else `sources` (`items[]` of `{title, site}`) when it read two or more pages and
  edited nothing; else `steps` once there are three or more activity items. `series` is reserved:
  this server doesn't derive it yet.

Everything is plain language built from the run's events on the server: secrets, tokens, keys,
environment values, emails and query strings are removed and paths are shortened to their file
name. Updates are saved at most once a second per task (immediately when the run ends) and kept with
the task, so reopening the app shows the same feed.

## Helpers a task started

Capability `job_subagents`. When a task's Hermes run hands part of its work to helpers (Hermes
`delegate_task` subagents), its work object carries `subagents`, oldest first. The field is missing when
the task started none; hide the section then. A helper never changes a task's status or where it ran.

```json
"subagents": [
  {"id": "sa-0-1a2b3c4d", "title": "Compare the shops' return policies", "status": "done",
   "goal": "Compare the return policies of the three shops…", "started_at": 1793890304.7,
   "ended_at": 1793890391.2, "summary": "Shop B has the longest return window (60 days).",
   "tool_count": 9, "steps_total": 9},
  {"id": "sa-1-5e6f7a8b", "title": "Find the cheapest parcel shipping", "status": "running",
   "started_at": 1793890304.8, "now": "Searched the web for “parcel rates”", "steps_total": 4},
  {"id": "s3", "title": "Check island delivery", "status": "failed", "summary": "The page did not load.",
   "note": "…", "depth": 2, "parent_id": "sa-0-1a2b3c4d"}
]
```

- `id` is stable for the task's life. `title` is a 4–8 word name (a word-cut of the goal at once, then the
  task titler's name, same rules as a task's). `status` is `running`, `done`, `failed` or `stopped`.
- `now` (running only) is its latest step in plain words. `summary` is its answer (≤ 500 characters,
  redacted) once it ends; `note` says why it stopped without one ("Stopped with the task",
  "It ended without an answer", "No word back from this helper").
- `depth`/`parent_id` mark a helper started by another helper. `goal`, `model`, `tool_count`,
  `started_at`/`ended_at` (epoch seconds) are each present only when known.
- `GET /voice/work/{run_id}` adds each helper's own `activity` (its steps, the same item shape as the
  task's `activity`, with `tool`/`args`/`result` previews) and `touched`. The live stream (`work.list`,
  `state` events) carries the rows without steps, so it stays small: open the task to get them.

Where it comes from: the run's `subagent.start`/`subagent.complete` events, and each helper's own
session transcript in Hermes (read-only, about once a second) for its steps, and for finding helpers of a
task that has no event stream (a chat-thread task). A helper that never reports is settled from its
transcript once its session closes, or marked `stopped` when the task ended and it has been quiet 15 minutes.
A running helper stops with a task that was stopped or failed.

## Card actions

Capability `card_actions`. Cards (entries of `result.views`) may carry buttons:
`"actions": [{"id": "toggle", "label": "Turn off", "style": "primary|secondary|destructive", "confirm": false}]`
(at most four; an action with `"value": "brightness"` also takes a 0–100 value, shown as a slider).
Apps draw every action they get; the server decides what an id does and refuses ids it doesn't know.

- `POST /voice/interactions/{id}/card-action` during a call: `{"run_id": "...", "view": 0, "action": "toggle", "value": 40}`
- `POST /voice/work/{run_id}/card-action` with no call open (board browsing): the same body without `run_id`.

`view` is the card's index in `result.views`; `value` is optional. `200 {"ok": true, "message":
"Office Lamp is off."}` (a short line for a toast); the task's card is updated in place (new state
and label) and the change is published to open calls. Errors: `400` bad body or an action the card
doesn't have, `404` unknown run or card, `409 {"error": "..."}` when the action couldn't be done
(Home Assistant unreachable, home control off, a bad value).

Implemented actions: `toggle` on `home` cards. An instant home command's task shows one `home` card
per light, switch or fan it moved (up to four), each with a `toggle` button that flips it (with a
`value`, sets a light's brightness; 0 turns it off). Client-only actions (open a place in Maps, open
a link, copy, chart scrubbing) need no server call.

Next steps on work cards (`pr`, `issue`, `rows`, `status`, `metric`, `timeline`, `preview`, `site`,
`places`): the agent may offer up to two buttons, which the server ids `do_0`, `do_1`
(`{"id": "do_0", "label": "Rerun failed", "style": "primary", "confirm": false}`). Pressing one sends
the task its label and the card's subject as a typed message ("Rerun failed (PR #418).").

**The card is the receipt (SPK-686).** These buttons (and a `pr` card's own `fix`) go without a
pop-up: only a button that interrupts or destroys something (restart, stop, delete, revert, cancel,
refund…: `destructive`) or spends money (buy, pay, order, subscribe, book…) has `confirm: true`.
A press is sent once and remembered: pressing the same button again, from any device, sends nothing
and returns where the first press is. The reply is `200 {"ok": true, "message": "<label>", "progress":
{...}}`, and from then on every read of the task (`result.views[i].actions[j]`) carries the same
`progress` on that button, which apps draw on the button itself instead of a toast or a sheet:

| `state` | `label` | when |
|---|---|---|
| `sent` | Sent | the task has it (steered into the running task, not read yet) |
| `queued` | Queued · starts when the current step ends | held behind the task's current step |
| `started` | Working on it | the task read it, or the follow-up it started is running (`run_id`: open it) |
| `done` | Done | that work finished (`run_id`: its result) |
| `failed` | a plain reason ("Didn't go through", "The task stopped before reading this") | it didn't go through; the button can be pressed again (a new attempt) |

`progress` may also carry `at` (when it was pressed). Apps show "Sending…" on the button while the
request is in flight. Look/fetch/prepare steps (Check, Show, Pull, Draft, Rerun…) are told apart only
for their tint. Such
cards may also carry `"links": [{"label": "Logs", "url": "https://…"}]` (at most two, https only),
which apps open directly. Phones show at most two buttons per card: the task's steps, then these
links, then the card's own links.

## Messages to a task

Capability `task_messages` (plugin 0.3.19+). The app sends typed words to **one task, by its id**:
from the task's reply bar or a decision card's "Something else…" field. These never go through task
routing, and live speech routing is unchanged. (Typing to the call itself, `input-text` below the
`input_text` flag, is different: it counts exactly like saying it and goes through the same routing as
speech. One box per screen, labelled with who gets it: "Message <assistant>" on the call screen,
"Message this job" on a job page, "Something else…" on a decision.)

### POST /voice/work/{run_id}/message

Body `{"text": "...", "source": "typed", "client_id": "<uuid>", "interaction_id":
"<optional, the open call>", "choice_task_id": "<optional, the decision card this answers>"}`.
`text` is trimmed, 1–4,000 characters; `source` defaults to `typed`. Works with or without a call.

- A running task gets it as an added instruction (`delivered_as: "steer"`).
- A task waiting on the user gets it as the answer (`"answer"`): its question card, or the approval
  it is waiting on (a plain yes/no answers it; anything else declines it and becomes the instruction).
  With `choice_task_id` naming a spoken-choice card, it is the user's answer to the voice's question.
- A finished or failed task gets a follow-up task in the same job, continuing its context
  (`"follow_up"`, `run_id` is the new task's). That `run_id` always opens it with
  `GET /voice/work/{run_id}`, while it runs and after: when Hermes refuses the run and the task goes
  into a chat thread instead, or it has no run id yet, the id handed out keeps resolving to the task
  (which then settles under its own `lr_` id, as in the task feed). A message to a task a follow-up
  already replaced goes to the newest task of that job.
- Idempotent on `client_id`: the same id again within 10 minutes gets the same response and nothing
  is sent twice (a send that failed may be retried with the same id).
- While a call is open, the message is added to the call as a `transcript` event `{"kind": "text",
  "role": "user", "source", "text", "task_id", "run_id", "at"}` (it is in the call's transcript as a
  typed turn, never spoken), and the voice gets a silent note. It never reads the message back: at
  most a few words ("Sent."), nothing while the user is muted.

`200 {"ok": true, "run_id": "run_0002", "delivered_as": "steer" | "answer" | "follow_up", "task": {...}}`
(`"queued"` too with `mode: "queue"`, see "Steer or queue")
(`task` is the updated task, as in `/voice/work/{run_id}`). Errors carry one plain sentence in
`error`, fit to show: `400` empty or too long, `404 "I couldn't find that task."`, `409` the task
was cancelled or deleted ("That task was cancelled, so it can't take messages. Start a new one
instead."), `502` Hermes didn't take it ("I couldn't get that to the task. Try again.").

### Steer or queue

Capability `message_modes`. Both message routes (`POST /voice/work/{run_id}/message`
and `POST /voice/history/{session_id}/message`) take `"mode": "steer" | "queue"`. Without it a message
is a steer, so older apps see no change.

- `steer` (the default): exactly as above. Into the running turn now (`delivered_as: "steer"`), the
  answer if the task waits on the user, a follow-up once it has finished.
- `queue` ("Send when it's done"): when the task is running (or a session page has a running task),
  the message is **held** by Speakeasy and `delivered_as` is `"queued"`; nothing reaches Hermes yet.
  When that task **completes or fails**, the oldest held message is sent as the next turn in the same
  session (the path a steer to a finished task takes: a follow-up, or the answer to its question). The
  next one waits for the turn that one started, so a queue goes out one turn at a time, in order, each
  exactly once. A task that was **stopped** keeps its queue: it stays listed, and the user can
  Steer now or Cancel. When nothing is running, `queue` just sends the message (the reply says how).
  Held messages live in the Speakeasy store and survive a plugin reload or a Hermes restart (the next
  idle check sends any whose task finished meanwhile). Hermes' own busy-input `queue` mode belongs to
  its gateway socket sessions; `/v1/runs` only steers, so Speakeasy holds the message itself.
- Pictures and files can't be held: `queue` with `attachments` while a task runs is `409`
  (`reason: "not_now"`). Apps offer only "Steer now" while something is attached.
- `client_id` is the held message's id (one is made when absent). Sending the same `client_id` again,
  at any time, returns the same held message, never a second one.

Queued reply: `200 {"ok": true, "delivered_as": "queued", "client_id": "...", "run_id": "<the task it
waits on>", "queue_position": 1, "queue_state": "queued" | "sending" | "sent" | "cancelled"}`
(`queue_position` 1 = sent next; `null` once it is no longer held; after it was sent the reply adds
`sent_as` and `sent_run_id`). History replies also carry `session_id`.

Held messages are listed, oldest first, as `"queued": [{"client_id", "text", "at", "position",
"error"?}]` on the session page (`GET /voice/history/{session_id}` → `session.queued`) and on the task
(`GET /voice/work/{run_id}` → `work.queued`). `error` appears when a send was tried and failed; it is
tried again. Apps show them as pending bubbles at the bottom: "Queued · sends when this finishes".

- `DELETE /voice/history/{session_id}/queued/{client_id}` (or `/voice/work/{run_id}/queued/{client_id}`):
  cancel it. `200 {"ok": true, "client_id", "cancelled": true}` (again for a retry); `404` unknown;
  `409` already sent (`reason: "sent"`).
- `POST /voice/history/{session_id}/queued/{client_id}/steer` (or `/voice/work/{run_id}/queued/{client_id}/steer`):
  send it now, as a steer. `200` with the steer reply (`delivered_as: "steer"`, or `"follow_up"` if
  the task has finished) plus `client_id`; a retry after it was sent gets the same reply; `404`
  unknown or cancelled; `409` it is being sent this moment.

**What became of a steered message.** Every typed message that went into a running task
(`delivered_as: "steer"`, with a `client_id`) is followed until it is read or can't be:
`"steered": [{"client_id", "text", "at", "state", "label", "seen_at"?, "run_id"?}]` on the session
page (`session.steered`) and the task (`work.steered`), oldest first, and a `message_updated`
`{session_id, client_id, state}` event on `GET /voice/history/events` whenever one changes.

| `state` | `label` (fit to show) | when |
|---|---|---|
| `sent` | Sent to the running task | Hermes took it (`/v1/runs/{id}/steer` accepted) |
| `waiting` | Waiting for the current step to finish | still unread 60 s later, the task still running (a long tool call) |
| `seen` | Seen by <assistant name> (+ `seen_at`) | its text is in a user row of the task's transcript: the agent's next model call has it (receipts.py). The task's live line then reads `Adjusting: <first words>` until its next own status |
| `follow_up` | It finished first · sent as a follow-up (+ `run_id`) | the turn completed or failed without reading it (`pending_steer` handed back, or no receipt): sent again, once, as the next turn |
| `unused` | The task stopped before reading this | the user stopped the task first; not resent |


### POST /voice/work

Capability `start_jobs`. A new job from typed text with **no call**: the plugin-update notice's
**Update** button sends the update request this way. Body `{"text": "...", "source": "typed",
"client_id": "<uuid>"}` (`text` 1–4,000 characters). It runs like a job started on a call (its own
Hermes session, on the board, openable by `run_id`), never through routing. Idempotent on
`client_id` as above. `202 {"ok": true, "run_id": "run_0002", "task_id": "job_…", "task": {...}}`;
`400` for an empty, too long or malformed body, `502` when Hermes didn't take it.

Capability `chat_replies`. An app that can show a plain reply adds `"chat_replies": true` to the body.
Older servers refuse the unknown key, so send it only when the capability is there. Then a greeting or
small talk on its own with no attachments ("hi", "hey, how's it going?", the same rule as a hello on a
call) starts **no** job. The reply is `202 {"ok": true, "delivered_as": "chat", "reply": "Hi! …",
"run_id": null, "task_id": null, "task": null, "session_id": null}`. Nothing is added to the board,
Home or a Hermes session; the app shows `reply` in the chat. A job's reply says
`"delivered_as": "new_run"`. Apps must show a job (Starting…, a task card) only for that. Without the
flag, or on servers without `chat_replies`, every send here is a job, as before.

While such a job runs, the server counts as busy: a newly installed plugin version loads only after
it (and any call) has finished, exactly like a job started on a call.

### Attachments on typed messages and new jobs

Capability `attachments` (plugin 0.3.33+). Both bodies above also take `"attachments": ["att_…", …]`:
up to 3 ids this device staged with `POST /voice/attachments` (below). With attachments, `text` may be
empty (it becomes "Take a look at what I attached."). They take the same path as the Mac's panel
attachments: pictures go to Hermes as image parts of the run (or, when its model doesn't read images
or the task is running and gets a steer, by their saved copy's path), files by their saved copy's
path; the task lists them under `shared` and its images come from `/voice/shared-image/{run_id}/{n}`.
Never a screen capture. All or nothing: an unknown id (sent, removed, expired, or another device's) is
`404 {"reason": "unknown"}` and nothing is sent; too many images for one request together is
`409 {"reason": "too_large"}`; `400` for a malformed list. A task waiting on an approval, or a spoken
choice, takes words only (`409 {"reason": "not_now"}`). A send that fails gives the ids back, so a retry
with the same ids (and `client_id`) works. The `200`/`202` reply adds
`"attachments": [{"id", "kind", "name"}]`.

### POST /voice/attachments

Raw bytes, the same headers as the call upload: `Content-Type`, `X-Speakeasy-Kind: picture | file`,
`X-Speakeasy-Filename` (percent-encoded, required for files), `Content-Length`. Authenticated and
size-checked before any of the body is read.

- **Pictures**: `image/jpeg` or `image/png`, at most 2.5 MB (the app downscales to 2048 px and
  re-encodes HEIC as JPEG first). The bytes must match the type. The server strips JPEG APP1 (Exif,
  XMP), APP13 and comment segments and PNG `eXIf`/`tEXt`/`zTXt`/`iTXt` chunks, so no location
  survives even if the app missed it; held in memory.
- **Files**: `application/pdf` (must start `%PDF-`), `text/plain`, `text/markdown`, `text/csv`,
  `application/json` (UTF-8, no NUL bytes), at most 10 MB; saved at once under
  `<HERMES_HOME>/cache/speakeasy/shared/<sha256[:32]>/<safe name>` (0600), like the Mac's files.
- Up to 6 waiting per device; one device never sees, sends or removes another's. What isn't sent
  within 30 minutes is dropped (a saved file's copy too). Sent copies are kept with their task and
  deleted with it, or after a week.

`200 {"id": "att_…", "kind": "picture" | "file", "name", "size", "expires_in": 1800}`. Errors: `400`
bad headers or empty, `401`, `409 {"reason": "too_many"}`, `413 {"reason": "too_large"}`,
`415 {"reason": "unsupported"}` (HEIC, videos other than MP4/QuickTime, other types, bytes that aren't what they say). Logs carry kind
and size only, never bytes or names. `DELETE /voice/attachments/{id}` → `200 {"id", "removed": true}`,
`404` once sent, removed or expired.

Videos: capability `video_attachments` (SPK-230), `true` when staging takes MP4 and QuickTime.
Plugin 0.3.47 stages them but doesn't list it, so apps read a missing flag with `version` 0.3.47 or
later as `true`. A composer's picker and drop offer videos only then; otherwise a video gets one line
and no chip or upload: "Update Speakeasy on your Hermes to send videos." for a plugin before 0.3.47,
"Videos can't be sent here." when the flag is `false` or the app can't send videos, and the usual
"Couldn't reach your Hermes…" before status loads. Other video formats (AVI, WebM) get "Only MP4 and
MOV videos can be sent." A video dropped on a call still goes through the call's own upload as a
plain file.

### Where a spoken follow-up went

When routing adds something the user said to an existing task (not a new one), the voice starts its
next line with "Adding that to *task name*." Right after, "no, the dashboard one", "wrong task" or
"not that one" moves what was added to the task they name (or the voice asks "Which one?"): the
wrong task is told to ignore it (or the follow-up it started is stopped), and nothing is started twice.

## Home: GET /voice/now (capability `now`, SPK-124)

One ordered list of what's live and new, the same on every app. `?tz=<IANA zone>` is the phone's
zone (the 4:00 AM rollover and "From yesterday" use it; without it, the Hermes computer's).

```
{"rev": 41, "as_of": 1762455120.4,
 "sentence": "One question for you, and one new answer.",
 "counts": {"needs_you": 1, "stopped": 0, "working": 2, "waiting": 0, "finished_unread": 1, "on_its_own_running": 1},
 "tiers": {"1": 1, "3": 2, "4": 1},
 "call": {"interaction_id", "started_at"} | null,
 "items": [Item, ...],
 "background": {"running": 1, "items": [{"session_id", "title", "line", "source", "source_label", "started_at"}]},
 "earlier": {"today_more": 0},
 "notice": {"kind": "rollover", "moved": 3, "text": "Moved three seen answers to Earlier."} | null}
Item = {"id": "q:<run_id>" | "s:<session_id>" | "t:<run_id>", "kind", "tier", "session_id", "run_id"?,
        "title", "line", "source", "source_label"?, "started_at", "updated_at", "finished_at"?, "unread",
        "idle_seconds"?, "step_kind"?, "steps"?: [{"text", "kind", "at"?, "running"?}],
        "thumbs"?: [{"url"}], "waiting_on"?, "can_start_now"?, "dismissed_question"?,
        "needs_you"?: true,
        "provenance"?: {"kind": "yesterday" | "earlier_call" | "later", "at"},
        "fix"?: {"kind": "credits" | "sign_in" | "retry" | "setup" | "open"},
        "question"?: {"shape": "words" | "things" | "approval", "prompt", "context"?, "why"?, "affects"?,
                      "options": [{"id": "o1", "text", "detail"?, "tags"?, "risk"?, "reversible"?,
                                   "image"?: "/voice/card-image/...", "link"?: "https://...", "facts"?: [≤3]}],
                      "recommended"?, "risk"?, "approvable", "asked_at", "expires_at"?, "expired"?,
                      "approval"?: {"choices"}}}
```

- A `working` item's step (home-fixes-73, additive): `line` is its current step in plain words and
  `step_kind` the kind of thing it is doing, for the app's glyph: `mail`, `calendar`, `web`,
  `terminal`, `doc`, `edit`, `search`, `think`, `message`, `helper`, `tool` (named from the job's newest
  activity item: the tool it called and the words made of it; never guessed). From the first poll a job
  with no step yet reads `"Starting"` (being handed to Hermes), `"Thinking it over"` (its model's first
  turn, before the first tool call) or `"Stopping"`, kind `think`. `steps` is the newest 8 activity
  items, oldest first, in the same plain words (no arguments, results or tool names), `running` on the
  call still going: the app's expanded capsule. Older apps ignore both.
- Kinds and tiers: `question` 1, `stopped` 2, `working` 3, `new_answer` 4, `waiting` 5, `seen_answer` 6.
  Questions sort by expiry, then high risk first, then oldest; a working card keeps its place while it
  keeps working (new ones go on top); answers newest first; waiting oldest first. Up to 60 items;
  the device caps are the app's, from `tiers`.
- `needs_you: true` (SPK-357): a finished job whose result holds an approval card (a `confirm` view,
  `state: "pending"`, Post / Cancel). It stays `new_answer` and `unread` so apps draw the card with its
  buttons, but it waits on you like a question: id `t:<run_id>` (its own card even beside another job
  of the same conversation), and hearing it on a call, opening it, the 4 AM rollover, the 12-hour rule
  and Clear don't take it off Home; it is never folded into another card or into "Earlier today". It
  leaves when Post or Cancel is tapped, or when dismissed like any card. `counts.needs_you` includes
  it; `counts.finished_unread` doesn't. Post or Cancel (tapped or spoken) publishes `decision_resolved`
  with its `run_id` and withdraws its Needs you notification, like a closed question.
- On a call (`call` is set; capability `now_focus`): `call.focus` is the item id of the card the voice
  is talking about (Vision Pro's own focus wins; it lapses 10 min after the voice last spoke of it),
  `call.focus_label` "Talking about this". A question asked on this call (or the one being talked
  about) comes first with `tier: 0`, `on_call: "asking"`, `asking_label: "Asking now"` and `say_ok`
  (false when a choice is `risk: high`: the voice says "That one needs a tap." and a spoken yes does
  nothing; `lock_line` then reads "Can't be undone · Needs a tap"). An answer the voice read out is
  marked seen everywhere and listed as `seen_answer` with `on_call: "heard"`, line "Told you on the call."
  (not one with `needs_you`: an approval the voice offered stays `new_answer` until it is tapped).
- `call_summary` (off a call): the call that just ended, until Clear-seen, the next 4 AM or 6 hours:
  `{id: "call:<interaction>", title: "Your call · 6 min", minutes, started_at, ended_at, session_id,
  things: [what it started, up to 4], more_things, decisions: [the user's own answers, up to 3],
  line: "Started X. Answered Y. Z has a question for you. You said: …" | "Short call, nothing started."}`
  (0.3.43; apps show `line` when present). It takes Dismiss and Later like any other card (0.3.47):
  off Home while put off or dismissed, back at its time, at once on Undo, or when its own content
  changes (a task from the call settling after hang-up adds its answer). It is not a question: an
  answer sent to its id is refused with 404 "That question has closed." and starts nothing.
- `sentence`: one clause for every kind of card shown, in list order (questions, stopped, in the
  works, new answers, waiting), so nothing below it goes unmentioned; one to nine as words, the item named when it's the only one. "All quiet." / "All caught up.".
- There are no pins. Home is what's live or new (0.3.43): a finished answer leaves Home once it's
  opened, at the next 4:00 AM in the phone's zone, or 12 hours after it finished, whichever comes
  first, read or not (it stays in Earlier, unread if never opened). An answer told on a call or
  delivered to a chat thread (`continued.platform`) counts as read. The first `/voice/now` after an
  upgrade stores `now_baseline_at`; answers finished more than an hour before it count as seen.
  Questions, stopped and working never leave on their own.
- `provenance`: `{kind: "yesterday" | "earlier_day" | "earlier_call" | "later", at, label?}`, by real
  calendar days in the phone's zone; `label` is the finished line ("From yesterday · 8:13 PM",
  "From Wednesday · 8:13 PM", "From Oct 28").
- A working item's `line` is plain words (0.3.44): never a command, path, flag or tool name; it falls
  back to the task's last plain status line, else "Working…".
- `title` is a whole short phrase (the job's full title when its short name was cut from it); `thumbs`
  lists only pictures whose file or web address still exists.
- Dismiss (capability `now_dismiss`): `POST /voice/now/{id}/dismiss` moves a card to Earlier on every
  device (never deletes; it comes back if it gets a new answer or question); `DELETE` the same path
  undoes. Any id `GET /voice/now` returns works here (cards, `call_summary`, `g:stopped:` groups,
  `earlier.today.items`), raw or percent-encoded (`s%3Aabc`, as the apps send it; plugin 0.3.46).
  `POST /voice/now/clear-seen` moves every finished answer (seen or not) to Earlier; `DELETE
  /voice/now/clear-seen` undoes the last Clear.
- `rev` moves only when something shown changes. Clients that open `GET /voice/history/events?now=1`
  also get `now` {rev} events (older apps never see them).
- One read state: `POST /voice/history/{id}/read` marks that conversation's answers seen, and
  `POST /voice/tasks/{run_id}/seen` marks its conversation read.

`POST /voice/now/{id}/later {until?: epoch, on_change?: true}`: off Home until then, or until the
item changes; it comes back with `provenance.kind = "later"`. `DELETE /voice/now/{id}/later` brings it
back now. `POST /voice/now/clear-seen` → `{moved}` moves every seen answer to Earlier.

`POST /voice/now/{id}/answer {option_id} | {text}`: a question card's answer. A live call holding
the task takes it as the call's answer (`via: "call"`); otherwise it goes to the task that asked, in
its conversation (`via: "conversation"`). `POST /voice/now/{id}/approval {choice: once|session|deny}`.

### Earlier: `GET /voice/history?kinds=conversations,scheduled,kanban,subagents,archived`

The checked boxes of Earlier's filter menu. The reply adds `kinds: [{id, label, count, on}]` (labels
"Conversations", "Scheduled jobs", "Kanban", "Subagents", "Archived"; counts follow the search) and
lists no pinned-first order. `exclude_now=1` leaves out what Home shows; rows Home shows carry
`on_now: true`. Without `kinds` the list behaves as before.

## Home state: current exchange, widget stack, recommendations (capability `home_stack`, build 73)

Additive to `GET /voice/now` (an app that doesn't know these keys keeps drawing `items` and `stream`):

```
"stream": {..., "current": {"clean": false, "entry_ids": ["m:hu_…", "m:ha_…", "c:<run>"],
                            "message_id": "m:hu_…", "reply_ids": ["m:ha_…"], "card_ids": ["c:<run>"],
                            "run_ids": ["<run>"], "last_activity_at": 1762455120.4, "resets_at": 1762456320.4}}
            (each of those entries also carries "current": true)
"stack": {"items": [StackItem, ...], "count": 3, "on_work": [StackItem, ...]}
"recommendations": {"items": [Rec, ...], "generic": false, "computed_at": 1762455120.4}
StackItem = {"id": "w:q:<run>:<asked_at>" | "w:q:<run>:<card sha256[:12]>" | "w:s:<run>" | "w:r:<run>", "kind": "decision" | "stopped" | "result",
             "needs_you", "item_id", "card_id": "c:<run>", "result_id": "x:<run>" | "d:<run>" | null, "title", "line",
             "source": {"kind": "job" | "chat", "run_id"?, "session_id"?}, "run_id"?, "added_at", "at",
             "follows"?: <stack id>, "in_current"?: true, "dismissed_on_home_at"?}
Rec = {"id": "rec:…", "text", "prompt", "generic": false, "why",
       "source": {"kind": "unsent_draft" | "skipped_question" | "stopped_job" | "dismissed_on_home",
                  "label", "run_id"?, "stack_id"?, "draft_id"?}}
```

- **Current exchange.** The latest user message in Home's thread, the assistant replies after it (not
  an older job's SPK-314 answer line), the card of each job it started (`run_id` on the message or its
  reply, plus extra asks) and that job's posted result. A newer message makes the previous exchange
  transcript-only. `stream.entries` is unchanged: complete, ordered, one day after the last Clear.
- **Reset.** `RESET_AFTER_S` = 20 min after the last message from either side (a job's progress or
  finish doesn't count, so a result arriving later never pulls an old exchange back), `clean: true`
  with no `entry_ids`. A reset never touches `stack`.
- **Stack.** Only a question/approval (`decision`), a stopped job (`stopped`, one per job even when
  Home groups them) and a new unread answer (`result`); never working, waiting or canceled jobs, and
  conversations Speakeasy didn't start only when they ask. Needs-you first, then results; newest
  first in each. Kept in the plugin's store (survives a reload). A result stays until it is
  dismissed, replied to, or 3 days old (not Home's 12-hour rule); a decision leaves when answered
  (`done`) or closed unanswered (`skipped`); a stopped job leaves when retried. An answer with
  `needs_you` (an approval card nobody has tapped) is a `decision` too, id `w:q:<run>:<first 12 of the
  card's sha256>`: it stays while that card is pending (3 days at most, then `expired`) and leaves as
  `done` on Post or Cancel, or when its job is dismissed. A card the service asks again with new
  terms, or a draft you edit, is a new decision. After Post, an unopened job's outcome enters as a
  `result` with `follows`; after Cancel (tapped or spoken) the job leaves the stack and doesn't come
  back as a `result`: not during the live call it belongs to, whose other finished answers stay in
  the stack heard or not (SPK-376), and not when a Home message started it. A job counts as cancelled
  when every approval card in its result is `cancelled`. An older answer of the same conversation,
  folded into the cancelled job's card (`folded`), is on the stack as it would be with a card of its
  own: the newest one, as a `result` whose `item_id` is that card. `result_id` is
  the job's posted email result, else its SPK-314 answer line, else null (the card itself is the result).
  `in_current`: the current exchange already shows this job in place. `follows`: the stack item this
  result came from (the question answered, the result replied to).
- `GET /voice/home/stack?tz=` → `stack`. `POST /voice/home/stack/{id}/dismiss {from?: "home" | "work"}`
  (default home; id raw or percent-encoded): home → off the stack, listed in `on_work` until dealt with
  (`state: "on_work"`); work → gone for good (`state: "gone"`). Idempotent. Unknown id 404, bad `from`
  400. The old `POST /voice/now/{id}/dismiss` also Home-dismisses that card's stack items.
- **Dealt with.** `POST /voice/now/{id}/answer` / `approval` close that card's decision. A
  `POST /voice/home/message` (or voice message) with `reply_to` `w:<stack id>`, `r:<run>` or `d:<run>`
  closes it too; `reply_to: "w:…"` quotes the job behind that item like its card. Work the reply starts
  is a normal job; its result enters the stack as a new item with `follows`.
- **Recommendations** (no model call), at most 3, one per job, only things genuinely waiting on you,
  each with `why` (one line saying why it qualified): an unsent email draft (status pending, under 2
  days old, the newest draft on its thread, no later step of its own job, no later job in its Hermes
  session or whose request names its subject, its result not replied to or cleared from Work), a
  skipped question, a stopped job dismissed on Home, a question dismissed on Home and still open.
  A finished job is never a recommendation (no "Follow up on …"; its result is its stack widget), and
  neither is a result dismissed on Home. Recomputed only when its inputs change (a stack item changed
  or was dismissed, a draft changed or was worked on, a recommendation was dismissed), else served from
  the saved list. Nothing qualifying → `items: []` (no generic filler; `generic` stays false).
  `follow_up` and `generic` source kinds are no longer sent.
- `GET /voice/home/recommendations?tz=` → `recommendations`. `POST /voice/home/recommendations/{id}/dismiss`
  (empty body): it never returns. Idempotent.

## History

Capability `history` (added after plugin 0.3.32). Speakeasy as a full Hermes client: the apps list every Hermes
session (Speakeasy's own tasks, Discord and Telegram threads, the terminal, Desktop, scheduled runs on
request), open any of them and write to it, typed or as a voice message, with or without a call.
Read from `<HERMES_HOME>/state.db`, read-only. Everything sent from a session page goes to **that
session, by id**; it never goes through the call router, and live call speech routing is unchanged.
Replies always show in Speakeasy. **Nothing is ever posted into Discord, Telegram or any chat
platform** from these routes.

### GET /voice/history

Query: `cursor` (from `next_cursor`), `q` (search), `source` (one of the `filters` ids), `limit`
(1–100, default 40). Newest activity first. Internal sessions are never listed (helpers/subagents,
tool and one-shot sessions, hidden or archived ones); a conversation Hermes compressed into several
segments is one row (its newest segment's id). Scheduled (`cron`) sessions only with
`source=scheduled`. `q` searches message text through Hermes' full-text index (`messages_fts`) and
titles and chat names; `search` says which ran (`fts`, or `like` when the index is missing).

```json
{"sessions": [
  {"id": "20261104_093012_ab12cd", "title": "Shelf brackets", "source": "discord",
   "source_label": "Discord · #build", "last_activity": 1793891284.09,
   "preview": "Three brackets at 12 in spacing will hold it.", "state": "idle",
   "match": "size the walnut shelf brackets"},
  {"id": "speakeasy_task_2a85e2b31d574f068443206e", "title": "Bake sale flyer", "source": "speakeasy",
   "source_label": "Speakeasy", "last_activity": 1793890001.2, "preview": "Flyer drafted.",
   "state": "running", "run_ids": ["run_0002"]}],
 "next_cursor": "1793890001.2|speakeasy_task_2a85e2b31d574f068443206e",
 "filters": [{"id": "speakeasy", "label": "Speakeasy"}, {"id": "discord", "label": "Discord"}, "..."],
 "sources": [{"source": "speakeasy", "count": 12}, {"source": "discord", "count": 3}],
 "search": null}
```

- `sources`: the `filters` ids the person actually has listable sessions under, with how many, in
  `filters` order; ids with none are left out. Counted over every visible session, not just this
  page, and regardless of `q` and `source`, so it's the same on every page. The apps offer only
  these as source filters and hide the filter row when there's one source (added after plugin 0.3.33;
  older plugins don't send it and the apps fall back to the sources of the rows they've loaded).

- `hide=kanban,scheduled` leaves automated work out (Kanban board workers, `kanban`; scheduled jobs,
  `cron`; either or both) of the list, the search and `sources`, unless `source` names one of them
  (`source=kanban`); `automated=0` is the older spelling of hiding both. `helpers=1` also lists
  background helpers (`subagent` sessions, source label "Helper", filter `helpers`), left out by
  default. The reply's `automated: {count, hidden, kinds}` says how many board-worker and scheduled
  sessions there are, whether both were hidden, and `kinds: [{id, label, count, shown}]` (`kanban`
  "Board workers", `scheduled` "Scheduled jobs", `helpers` "Background helpers") is what the apps'
  filter menu offers. Automated rows (helpers too) carry `automated: true` and are never `unread` or
  `needs_you` (added in plugin 0.3.37).

- `source`: `speakeasy` for a Hermes API session one of Speakeasy's tasks ran in, else Hermes'
  source (`discord`, `telegram`, `cli`, `gui`, `cron`, …). `source_label` is ready to show
  (`Discord · #channel` when the chat name has one).
- `state`: `running` (a Speakeasy task of it, or one linked to it, is under way, or another surface's
  turn is in progress), `needs_you` (a Speakeasy task waits on an approval or its question), else `idle`.
- `run_ids`: the session's Speakeasy tasks, newest first (open with `GET /voice/work/{run_id}`).
- `match`: a short snippet of the matching message (searches only).
- `400` for an unknown `source`, a bad `cursor` or `limit`.

### GET /voice/history/{session_id}

The conversation, oldest first, in pages of 300 rows (`has_more`; pass `before` back to page up).

```json
{"session": {"id": "...", "title": "Shelf brackets", "source": "discord", "source_label": "Discord · #build",
  "state": "idle", "send_via": "linked",
  "entries": [
    {"kind": "user", "id": "m101", "at": 1793891100.0, "text": "Can you size the walnut shelf brackets?"},
    {"kind": "tools", "id": "t102", "items": [{"n": 1, "text": "Ran a command", "tool": "terminal",
       "status": "done", "args": "…", "result": "…", "started_at": 1793891101.0, "ended_at": 1793891103.2}]},
    {"kind": "note", "id": "m104", "at": 1793891150.0, "text": "A helper reported back"},
    {"kind": "assistant", "id": "m105", "at": 1793891284.1, "text": "Three brackets at 12 in spacing will hold it."}],
  "has_more": false, "before": null,
  "jobs": [], "approvals": []}}
```

- `entries[].kind`: `user` (the person's words; for a Speakeasy task, its request, not the task
  brief), `assistant`, `note` (a system row shown as a short label), `tools` (the calls made between
  two messages; `items` are exactly the job tool log's items, `GET /voice/work/{run_id}` with
  `activity_detail`, redacted the same way).
- A task (`GET /voice/work/{run_id}`, the event stream's tasks) carries `session_id`, the Hermes
  session its conversation is in, so a job page can open "Show full session".
- `jobs`: the session's Speakeasy tasks (up to 8, newest first), each as `GET /voice/work/{run_id}`'s
  `work`, with its approval and question cards (`result.question`, `status:
  "waiting_for_approval"`), helpers and tool log. Answer them with the existing routes
  (`POST /voice/work/{run_id}/message`, `/card-action`, `/voice/interactions/{id}/approval`).
  Each job with a question carries `question_open` (true only while it still waits on the user).
  A question closes on its own when the conversation moves on (a newer message from the user in
  that session, a newer turn in the chat a linked task continued, or a newer task in the same
  thread): the job then carries `question_closed: "moved_on"` (or `"dismissed"` after the ✕) and
  `set_aside: true`, and keeps `result.question` for a quiet "Question · moved on" line. Two tasks in
  different threads keep independent questions. Capability `question_actions`.
- Question state (capability `question_state`): every task that asks carries `question_state`, one
  of `open`, `answered`, `set_aside`, `dismissed`, `moved_on`, `expired` (a day old, or its task
  failed), `superseded` (a newer task of the same thread, or a follow-up replaced its row), plus
  `question_answer` (the words) once answered. Only `open` waits on the user; show the card from this
  field alone. Every close, however it happens, publishes `decision_resolved` on the history feed and
  withdraws the Needs you notification (the extension's text then says it was handled; no new wake
  goes out for it). The server sweeps stale questions on its own about every 15 s, so nothing needs
  a page open. `POST /voice/tasks/{run_id}/question/answer` answers with no call open (the answer
  goes to the task as a typed message does; a retry with the same `client_id` gets the first reply).
- `approvals`: approvals the session's Speakeasy tasks wait on right now
  (`[{run_id, task_id, description, choices}]`, `choices` from `once`, `session`, `deny`; never
  `always`). Answer with `POST /voice/history/{session_id}/approval`.
- A chat continued from Speakeasy (see below) shows, after its own messages, a note
  `"Continued in Speakeasy · not posted to Discord"` and the linked tasks' messages; their jobs lead
  `jobs`.
- `send_via`: which door `POST …/message` will use: `task`, `session_job` or `linked`.
- `404 "I couldn't find that conversation."`


- A Kanban worker's session (`automated: true`): the card it was dispatched with is a `note` entry
  whose text is the card's heading (`"LAN-12 · Lantern wick burns too fast"`) and whose `task` is
  `{title, issue?, url?, goal?, instructions}` (the card body for a collapsed disclosure; the skill
  files loaded with it never show). A retry's card is a plain `"Picked up again"` note. The worker's
  own updates (Kanban comments/completion summaries, `linear comment|status|waiting` lines it ran)
  are `assistant` entries with `update: true`; Kanban bookkeeping calls are never tool steps.
- `live: {now, so_far?}`: a running session without a running Speakeasy task (a Kanban worker, a
  chat mid-turn) gets a live line from its own steps, like a task card's (SPK-32).
### POST /voice/history/{session_id}/voice-message · POST /voice/work/{run_id}/voice-message

Servers with `capabilities.voice_notes`. A voice note, the way Telegram and Discord send one: the
recording itself is the message. Raw body = the audio (m4a, wav, ogg, webm, caf, flac or mp3, as for `POST /voice/transcribe`;
same size cap), the message's fields as headers:
`X-Speakeasy-Client-Id` (idempotency, as `client_id`), `X-Speakeasy-Duration` (seconds, for the
bubble), optional `X-Speakeasy-Mode` (`steer`/`queue`), `X-Speakeasy-Answers` (session route only, as
`answers`) and `X-Speakeasy-Attachments` (comma-separated staged ids). Checked and authenticated
before the body is read.

The clip is kept in Hermes' own audio cache and transcribed on arrival with the user's configured
speech-to-text (and its local fallback), exactly as the gateway does for a Telegram voice note
(`gateway/run_inbound_transcription.py`): the agent gets the transcript as one quoted line, or the
gateway's own note when it came through empty or couldn't be transcribed (then with the clip's path
so the agent can still use the audio). The text then goes exactly like `…/message` with
`source: "voice_message"` (steer, answer, queue, follow-up, linked task). A retry with the same client
id is never transcribed or sent twice. Reply: the `…/message` reply plus
`voice: {transcript, duration}` (`transcript` null when Hermes couldn't write it down). On the page the
entry has `voice: true`, its words unquoted (`""` when unknown) and, when known, `voice_clip` (the
sending device's client id, to play the clip it kept) and `voice_duration`.

`POST /voice/work/voice-message` (no run id; servers with `capabilities.new_voice_notes`): the
recording starts a NEW job and chat, the way `POST /voice/work` does for typed words (Home's composer,
no call; also New chat's mic). Same headers (`X-Speakeasy-Mode` and `-Answers` are ignored); reply: the
`POST /voice/work` reply plus `voice: {transcript, duration}`. Servers with
`capabilities.new_voice_note_choice` also take New chat's picks as `X-Speakeasy-Model`, `-Reasoning`,
`-Agent` (the `model`, `reasoning` and `agent` fields of `POST /voice/work`,
checked the same way; an older app's `-Project` is ignored); the routes for an existing chat or task ignore them.

### POST /voice/history/{session_id}/message

Optional `answers`: a task's `run_id` — the message is that question's answer ("Reply…" on a decision card), delivered to the task that asked even when a newer task exists (`via: "answer"`); a task this conversation doesn't hold is `404`.

Body `{"text": "...", "source": "typed" | "voice_message", "client_id": "<uuid>", "attachments"?: [...]}` (`text` trimmed,
1–4,000 characters; `voice_message` is the words of a recorded voice message, transcribed before sending
— servers with `voice_notes` take the recording itself instead, below). Idempotent on `client_id` (10 minutes), like task messages. The session
named gets it, by id:

- **A Speakeasy task's session** (`via: "task"`): exactly `POST /voice/work/{run_id}/message` to its
  newest task: a steer while it runs, the answer while it waits, else a follow-up run in the same
  session. `run_id` opens it like any job.
- **Another Hermes API session** (`via: "session_job"`): a new Speakeasy job that runs in that same
  session (`/v1/runs` with its `session_id`). `run_id` opens it.
- **Any other session** — a Discord or Telegram thread, the terminal, Desktop (`via: "linked"`):
  Hermes has no door that writes a turn into such a session without delivering the reply to its
  chat: `/v1/runs` refuses a session another surface owns, `/api/sessions/{id}/chat/stream` fans
  the reply out to the platform, and the gateway socket's viewer submit (`session.resume` +
  `prompt.submit`, what Hermes Desktop uses) runs the turn on the chat's own route, which delivers
  it there too (`gateway/session_ingress.py`). Speakeasy never posts into a chat, so the first
  message starts a Speakeasy task **linked** to the conversation, seeded with its recent messages
  and the session id (the task can look up more). Later messages from that page go to the same
  linked task (steer, answer or follow-up in its own session). `run_id` opens it like any job.

`200 {"ok": true, "session_id": "...", "via": "task" | "session_job" | "linked", "run_id": "run_0002",
"delivered_as": "steer" | "answer" | "follow_up" | "linked", "task": {...} | null}`.
`400` empty, too long or malformed; `404` unknown session; `409`/`502` as for task messages.

With capability `attachments`, the body also takes `"attachments": ["att_…", …]` exactly as task
messages and new jobs do ("Attachments on typed messages and new jobs"): up to 3 ids this device
staged, claimed all or nothing, given back if the send fails, `text` may then be empty, and the reply
adds `"attachments": [{"id", "kind", "name"}]`. They go with whichever path the session takes (the
task, the job in that API session, or the linked task); nothing is ever posted to a chat.

A **new chat** (the panel's New chat button) is `POST /voice/work`: the first message starts a new
job in its own session, which then appears in the history like any other.

### POST /voice/history/{session_id}/approval

Body `{"run_id": "run_0002", "choice": "once" | "session" | "deny"}`: answers the approval that task (of
this session) waits on, through the worker holding it (the open call's, or the voiceless one), the same
way the voice does. `200 {"ok": true, "choice": "once"}`; `400` bad choice or not offered, `404` not a
task of this session, `409` nothing waiting, `502` Hermes refused.

## Files

Capability `files` (plugin 0.3.37). Every file your agent handed you in a reply (pictures, documents,
audio, video), across all chats, so you can find it later without scrolling. Hermes announces such
files as `MEDIA:<path>` tags in its replies; the plugin reads those from `<HERMES_HOME>/state.db`
(read-only, assistant messages only) and lists each file once, newest mention first. A file is listed
and served only when Hermes itself would deliver it as an attachment (Hermes' own extractor and
delivery check: credential stores, `~/.ssh`, system paths and the like are refused) and is a file type
Hermes delivers; on a Hermes without that check, only files inside Hermes' own media caches count.
Clients never see or send a path: every file is an opaque 26-character id, stable across restarts,
and each download re-checks the file.

### GET /voice/files

Query: `kind` (one of the `kinds` ids), `q` (matches the file name or its chat's title), `session_id`
(only one chat's files), `cursor` (from `next`), `limit` (default 60, at most 200).

```json
{"files": [{"id": "k3v5…", "name": "porch-paint-chart.png", "kind": "image", "mime": "image/png",
            "bytes": 48213, "at": 1767312000.5, "session_id": "20260105_101500_ab12cd",
            "chat": "Porch repaint", "source": "Discord · #build"}],
 "kinds": [{"id": "image", "label": "Images", "count": 12}, {"id": "document", "label": "Docs", "count": 3}],
 "total": 15, "next": "60", "loading": false}
```

`kind` is `image`, `video`, `audio`, `document` or `other`; `kinds` lists only the kinds this person
has. `session_id` is the visible chat the file came from (a helper's file belongs to the chat that
started the helper), ready for `GET /voice/history/{session_id}`. The first request after the plugin
loads scans the newest replies in the background; until that's done the reply has `loading: true`
(and whatever is ready), so ask again in a second or two.

### GET /voice/files/{id}

The file's bytes with its `Content-Type`, a `Content-Disposition` file name, and `Accept-Ranges`: one
`Range: bytes=a-b` gives `206` (video seeking). `404` unknown, deleted or no longer deliverable; `413`
bigger than 200 MB.

### GET /voice/files/{id}/thumb

A small JPEG (at most 360 px) of an image file for grids; `404` for other kinds.

## Models

With capability `model_choice`, each chat can run on its own model and reasoning level. The list is
Hermes' own (`GET /api/model/options`, the inventory its pickers show: signed-in providers only), and a
run's choice goes to Hermes as its per-request overrides on `POST /v1/runs`: `provider` + `model`, and
`model_options.reasoning` `{"enabled": true, "effort": "high"}` (`{"enabled": false}` for `none`).
Nothing is chosen = nothing is sent: Hermes' configuration runs it. Speakeasy never edits Hermes'
config and the model choice never changes how requests are routed.

What a run uses, model and level resolved separately (first that applies):

1. a spoken or typed "use the smart/fast model for this" in the request: that task (and its follow-ups);
2. the job's own pick (`model`/`reasoning` on `POST /voice/work`);
3. its chat's pick (`PUT /voice/history/{id}/model`, or a message that carries `model`/`reasoning`). A
   linked task (a chat Speakeasy can't write into) and a follow-up use their chat's pick too;
4. Speakeasy's default (settings `jobs.model` / `jobs.reasoning`);
5. Hermes' own configuration.

A level the model doesn't take is clamped to the nearest weaker one it does (never more cost).

### GET /voice/models[?refresh=1]

Cached for ten minutes (`refresh=1` re-reads Hermes). Shape:

```json
{"available": true,
 "providers": [{"id": "openai-codex", "name": "OpenAI Codex", "current": true, "local": false, "more": 12,
                "models": [{"id": "openai-codex/gpt-5.5", "model": "gpt-5.5", "provider": "openai-codex",
                            "provider_name": "OpenAI Codex", "name": "GPT-5.5", "default": true,
                            "hermes_default": true, "reasoning_levels": ["low", "medium", "high", "xhigh"]}]}],
 "default": {"model": "openai-codex/gpt-5.5", "reasoning": "medium", "source": "hermes" | "speakeasy"},
 "hermes_default": {"model": "openai-codex/gpt-5.5", "reasoning": "medium"},
 "fast": {"model": "openai-codex/gpt-5.5-mini", "reasoning": "low"},
 "smart": {"model": "openai-codex/gpt-5.5", "reasoning": "high"},
 "levels": [{"id": "none", "label": "Off", "short": "Off"}, ...]}
```

`id` ("provider/model") is what a choice names. `reasoning_levels` are the levels that model takes
(from Hermes' per-provider tables; `[]` = it doesn't reason: hide the control). Each provider lists its
featured (else first) six models plus any in use; `more` counts the rest. `available: false` (Hermes'
list couldn't be read): hide the chip.

Every provider row and every model (here, in `/voice/home/model`'s rows and in a task's `model`) says
what the provider is (SPK-508): `label` on a row / `provider_label` on a model ("ChatGPT sign-in",
"Claude subscription", "OpenRouter — pay per use", "Nous Portal — pay per use", "Venice", a local
server's own name), `metered` (true = every request is billed: an aggregator or pay-as-you-go portal)
and `kind` / `provider_kind` (`subscription`, `metered`, `local`, `other`). Pickers group models by
provider and name the provider beside the chosen model. The same model from two providers is two
entries (`anthropic/claude-sonnet-5-5`, `openrouter/anthropic/claude-sonnet-5-5`), never merged.

When Speakeasy has no default of its own and Hermes actually served its latest new task (one that named
no model) on a different model than config.yaml names (a profile override, a fallback provider),
`default` names the served one and adds `"served": true, "configured": "<config.yaml's id>"`; only that
model carries `"default": true`. A task's `model` is likewise what Hermes reported serving it (a run's
`runtime`, or for a thread task the model on its session), not just what was asked.

### PUT /voice/history/{session_id}/model

Body `{"model"?: "<id>" | "default", "reasoning"?: "<level>" | "default"}`: Use for this chat. `default`
(or null) clears that half; a half left out stays as it was; switching model keeps the chat's level
only as far as the new model takes it. `200 {"ok": true, "session_id", "model", "next_model",
"model_choice"}`; `400` unknown model, a level the model doesn't take, bad body; `404` unknown session.

`POST /voice/work` and `POST /voice/history/{id}/message` take the same optional `model` / `reasoning`.
On `/voice/work` (New chat) the pick runs the job and becomes the new chat's own; on a history message
it is saved for the chat first, as with `PUT`.

### What ran

Tasks (`/voice/work/latest`, `/voice/work/{id}`, a session page's `jobs`) carry `"model": {"id", "name",
"provider", "provider_name", "reasoning", "reasoning_label", "source": "voice" | "task" | "chat" |
"default" | "hermes", "served": bool, "preset"?: "fast" | "smart"}`. `served` = Hermes reported the
run's runtime (`runtime` on its `run.*` events): the model that actually answered, which differs from
the request after a provider fallback. `GET /voice/history/{id}` adds `"model"` (what did the chat's
latest work; for a chat Speakeasy never ran, the model Hermes recorded for it), `"next_model"` (what
the next message runs on) and `"model_choice"` (the chat's own pick, or null).

`GET /voice/history/{id}` also carries `"usage"` when Hermes recorded tokens for the conversation
(absent otherwise, and on older servers): what the chat used, summed over its compression segments,
its helper (subagent) sessions and, for a continued chat, its linked Speakeasy task sessions. Every
figure is an estimate (`"estimate": true`) built from Hermes' own `sessions` token counts and
`cost_status`. `{"estimate": true, "basis": "estimated" | "included" | "unknown" | "mixed",
"summary": "About $2.50 · estimate" | "Included in your ChatGPT plan · 42K tokens" | "1.5K tokens · no
price known", "cost_usd": number | null (null when nothing was priced), "tokens", "input_tokens"
(incl. cache), "output_tokens", "cache_read_tokens", "reasoning_tokens", "model_calls",
"included_tokens", "unpriced_tokens", "helpers", "linked_tasks", "lines": [{"label", "value"}] (ready
to show, in order), "models": [{"name", "tokens", "value"}] (biggest first, up to 6), "note"}` (the
estimate caveat, shown under the details).

Tasks (`work` objects) and `GET /voice/history/{id}` also carry `"context"` once Hermes has made a
model call for them since this plugin loaded (absent otherwise, and on older servers): which model
answered the latest call and how full its context window was, the chat-platform footer as one quiet
line. Recorded from Hermes' `post_api_request` hook (Hermes saves no context figure), kept per Hermes
session, and frozen on a task when it finishes so a later follow-up in the same chat doesn't change it.
`{"estimate": true, "line": "Claude Opus 5.5 · about 22% of context used · 3 min" (the duration only on a
finished task), "use": "about 22% of context used" (the line without model and duration, for a header
that already names the model), "took"?: "3 min", "detail": "About 44K of 200K tokens in the latest model call (peak about 31%). An estimate
…", "tokens", "window" (null when the model's context size isn't known; the line then says "about 44K
tokens of context"), "percent", "peak_tokens", "peak_percent", "model", "model_calls", "at", "seconds"?}`.

### Settings

`jobs`: `{"model": "", "reasoning": "", "fast_model": "", "fast_reasoning": "", "smart_model": "",
"smart_reasoning": ""}` ("" = default). `model`/`reasoning` are Speakeasy's default; `fast_*` / `smart_*`
are what "use the fast/smart model" picks (by default: a quick sibling of the default model at Low, and
the default model at High).
## Agents

A Hermes install can run several profiles (`~/.hermes` plus `profiles/<name>`), each its own agent with
its own memory, skills, model and history. When the gateway multiplexes them
(`gateway.multiplex_profiles: true`) one API server answers every profile at `/p/<name>/v1/...`, and a
Speakeasy chat can talk to any profile the user allowed. Capability `agents`.

- `GET /voice/agents` → `{agents, default, allowed, available, multiplexed}`. `agents` is what the picker
  offers: Speakeasy's own agent first (`default: true`), then each allowed one this gateway serves, in the
  user's order. Each is `{id, name, description?, default?}`; `name` is the profile's display name, else
  its id in words (`research-desk` → "Research desk"); the root profile is "Hermes". `available` lists
  every agent that could be allowed (parked and standalone profiles are not served, so not listed);
  `allowed` is the saved allowlist. Without multiplexing only the own agent is available.
- Settings `agents.allowed`: up to 24 profile names (edited in the Mac app's settings). Empty (the
  default) = the apps show no agent picker and everything runs on Speakeasy's own profile.
- `POST /voice/work {text, agent?}`: `agent` starts the new chat on that profile (400 `reason: agent` if
  it isn't offered; the own agent or `""` = no pick). That agent runs it on its own model: `model` /
  `reasoning` aren't sent there. The chat stays on its agent: its later messages, follow-ups, stop,
  steer and approvals go to the same profile.
- History rows and session pages of a chat on another agent carry `agent: {id, name, description?}`;
  the chat is read from that profile's `state.db` and listed in the same feed by time.
## Profiles (build 75, `capabilities.profiles`)

Switch which Hermes profile the app shows. `GET /voice/profiles` →
`{"profiles": [{"id", "name", "description"?, "model" (its own default, read only, or null), "own", "current"}], "current", "own"}`:
every profile this gateway serves (a real config, not parked, not standalone; only the own one without
multiplexing), Speakeasy's own first.

An app that switches sends `X-Speakeasy-Profile: <id>` on every request (a NAME, never a key). Unknown or
unserved → `400 {"reason": "profile"}`, never a fallback. With the header:
- `GET /voice/history` lists that profile's own conversations (its state.db); a session opened or written to
  there is recorded as that profile's, so its page and its next message use it.
- `GET /voice/now` (and `/voice/home/stack`) keep only that profile's items, stream entries and stack, with
  `stream.current` recomputed, and say `"profile": "<id>"`. Another profile's Home has no `call_summary`,
  background lines or recommendations.
- New work (`POST /voice/work` with no `agent`), Home messages and calls started then run on that profile.
The plugin reaches another profile at `/p/<id>/` with that profile's own `API_SERVER_KEY`, read on the
server (the own key when it has none of its own; Hermes checks it). Without the header everything is as before.

## Skills

`capabilities.slash_skills` (plugin 0.3.37+). Typing `/` at the start of a message box offers the
user's Hermes skills; a message that starts with `/<skill>` (or several stacked, `/a /b do this`) runs
that skill, the same way `/skill` works in Telegram or Discord.

### GET /voice/skills

`{"skills": [{"command": "soup-scaler", "name": "soup-scaler", "description": "Use when scaling a soup
recipe.", "category": "cooking"}]}` — every skill enabled for the API server, sorted by `command`
(what goes after the slash). Descriptions are one line, at most 160 characters. An older Hermes
without skill commands returns an empty list.

### Sending a skill

No new route: send `"/soup-scaler for twelve"` as the `text` of `POST /voice/work`,
`/voice/work/{run_id}/message` or `/voice/history/{session_id}/message`. The plugin builds the skill
block with Hermes' own `agent.skill_commands` (its full instructions plus the words after the command)
and adds it to the task's prompt (or to the steer, for a running task). The session page shows only
what was typed. A `/word` that isn't an enabled skill is sent as plain text.

## Schedules

Capability `schedules` (added after plugin 0.3.33). The Hermes scheduled jobs (cron) of this profile,
seen and managed from the apps. Everything goes through Hermes' own cron API in the profile's
`HERMES_HOME`: the job store (`cron.jobs`), the run ledger (`cron.executions`), each run's session
(`state.db`) and its output document; writes go through the same `cronjob` entry point as
`hermes cron` and the agent's cron tool (prompt safety scan, schedule parsing). On a call, "every
morning at 8 remind me…" still goes to Hermes as a request; call routing is unchanged.

### GET /voice/schedules

Running and active first (soonest next run), then paused, then finished one-time jobs.

{"schedules": [
  {"id": "a1b2c3d4e5f6", "name": "Morning garden check", "schedule_label": "Weekdays at 8:00 AM",
   "kind": "cron", "next_run_at": "2026-11-06T08:00:00-05:00", "last_run_at": "2026-11-05T08:00:41-05:00",
   "last_status": "ok", "last_result": "Light frost tonight. Cover the basil.", "delivery_problem": null,
   "enabled": true, "state": "scheduled", "running": false, "delivery_label": "Telegram"}],
 "timezone": "America/New_York"}

- `schedule_label`: plain English ("Every day at 7:30 AM", "Every 2 hours", "Mondays and Thursdays at
  9:00 AM", "Monthly on the 1st at 9:00 AM", "Once, tomorrow at 9:00 AM"); an expression too unusual
  to say simply is `Custom schedule (<expr>)`.
- `last_status`: `ok`, `failed`, `cancelled`, `running`, or null (never ran). `last_result` is a short
  plain-text line (the run's answer; "Nothing to report." for a silent run; the error for a failure).
- `state`: `scheduled`, `paused`, `running`, `completed` (a one-time job that ran) or `error`.
  `next_run_at` is null while paused or completed. `enabled` false: show it dimmed.
- `delivery_label`: where results go ("Telegram", "Discord · #garden", "Saved only").

### GET /voice/schedules/{id}

The row above plus `prompt`, `skills`, `schedule_text` (the schedule as Hermes stores it, for the
edit field), `script_only`, `created_at` and `runs` (newest first, up to 15):

{"runs": [{"id": "9f8e…", "started_at": "2026-11-05T08:00:02-05:00", "finished_at": "2026-11-05T08:00:41-05:00",
           "status": "ok", "result": "Light frost tonight. Cover the basil.", "error": null,
           "session_id": "cron_a1b2c3d4e5f6_20261105_080002"}]}

`session_id` opens the run in the session page (`GET /voice/history/{session_id}`); null for script
jobs, which have no session. `404` for an unknown id.

### POST /voice/schedules/preview

Saves nothing. Either `{"text": "every weekday at 8 summarize my inbox"}` (one sentence: when and
what) or `{"schedule": "weekdays at 9", "prompt": "…"}`. `schedule` takes words ("weekdays at 9",
"every 2 hours", "tomorrow at 9") or Hermes' own forms (`0 9 * * 1-5`, `every 45m`, an ISO time).

{"schedule": "0 8 * * 1-5", "schedule_label": "Weekdays at 8:00 AM", "kind": "cron",
 "prompt": "Summarize my inbox", "name": "Summarize my inbox",
 "next_run_at": "2026-11-06T08:00:00-05:00", "next_runs": ["…", "…", "…"], "assumed": null,
 "timezone": "America/New_York", "deliver": "local", "delivery_label": "Saved only",
 "delivery_targets": [{"id": "local", "label": "Saved only"}, {"id": "telegram", "label": "Telegram"}]}

`assumed` names a part that was filled in (`"9:00 AM"` for "every weekday summarize my inbox"), so
the preview can say so. A bare hour reads the way people say it (7–11 morning, 12 noon, 1–6
afternoon, "evening at 7" 7 PM); the preview shows the result before anything is saved. `400` with
a plain sentence when the when or the what is missing, or a one-time is in the past.

### POST /voice/schedules

`{"schedule", "prompt", "name"?, "deliver"?, "confirmed": true}`, from a confirmed preview →
`201` with the new schedule's detail. `confirmed` is required (`400` without it). `deliver` must be
one of the preview's `delivery_targets` (default `local`). Hermes' prompt scan refuses prompts that
try to change its instructions or reach secrets (`400`).

### POST /voice/schedules/{id}/pause, /resume, /run

`200` with the detail. **Run now** queues one run: the gateway's scheduler fires it on its next tick
(within a minute) with its normal delivery; the reply carries `queued: true`, and `resumed: true` when
the job was paused (Hermes' rule: Run now resumes a paused job). `409` while it's running or for a
one-time job that already ran.

### PATCH /voice/schedules/{id}

Any of `{"schedule", "prompt", "name"}` → `200` with the detail. `schedule` takes the same words or
forms as the preview. `400` for an unreadable schedule or nothing to change.

### DELETE /voice/schedules/{id}

`200 {"ok": true, "id"}`. Apps confirm first.

## POST /voice/tasks/{run_id}/seen

Body `{}`. The user opened (or dismissed) this finished answer in an app: it leaves New answers on every
device (the task's `seen: true`), and the voice never reads it out afterwards (an answer landing while the
voice was busy, or a resumed call's results). `200 {"run_id", "seen": true}`; `400` non-empty body; `404`
unknown task. Older plugins answer `404`; clients treat it as best effort.

## Boards

Servers with `capabilities.boards`: the Hermes Kanban boards, read-only (`kanban_board.py`). The
plugin opens each board's `kanban.db` read-only; it never creates, migrates or changes a board.

### GET /voice/boards

`200 {"boards": [{"slug", "name", "counts": {"ready", "running", "blocked", "done"}, "needs_you",
"active_at"}], "suggested"}`: newest activity first; archived boards left out. `done` counts the last
7 days. `suggested` is the board to open when the app has no remembered pick (one with work running
or waiting on the person, else the most recently active); null when there are no boards.

### GET /voice/boards/{slug}

`200 {"slug", "name", "now", "change", "done_days", "columns": [{"key", "title", "count", "cards"}]}`
with the columns `ready` (triage, todo, scheduled, ready), `running`, `blocked` (blocked and review)
and `done` (the last `done_days` days, newest first, at most 30). A card is `{"id", "title", "status",
"column", "priority", "since", "created_at", "needs_you", "session_id"?, "note"?, "reason"?,
"summary"?, "assignee"?}`: `since` is when it was queued (Ready), started its current run (Running),
was blocked or sent for review (Blocked) or finished (Done), in Unix seconds; `session_id` is the
session it ran in, when that session is in this profile (open it with `GET /voice/history/{id}`);
`reason` is why it's blocked; `summary` is a finished card's handoff. `change` moves whenever the
board does; apps poll every few seconds while the board is open. `404` for an unknown board.
## GET /voice/approvals

Capability `approval_rules` (plugin 0.3.37). Read-only: how this profile's Hermes handles risky
commands, from its `config.yaml` merged over Hermes' defaults the way Hermes reads it
(`approvals.mode`, `approvals.timeout`, `approvals.smart_policy`, `command_allowlist`,
`approvals.deny`, `approvals.cron_mode`, `approvals.unattended_mode`, `memory.write_approval`,
`skills.write_approval`). Nothing is written. Every string is already plain words, so the apps show
the sections as they come and the wording improves with a plugin update. Hermes' rule names are
folded into kinds (the several "recursive delete" variants are one "Deleting folders and everything
in them" row); user deny rules are shown as the pattern itself in `code`.

```json
{"approvals": {"profile": "default", "mode": "smart", "read_only": true,
  "sections": [
    {"id": "mode", "title": "Risky commands", "rows": [
      {"id": "mode", "title": "Quick safety check first", "detail": "A second model looks at each risky command…"},
      {"id": "timeout", "title": "Waits for your answer", "value": "5 minutes", "detail": "If nobody answers in time, the command is blocked."}]},
    {"id": "always_allowed", "title": "Always allowed", "rows": [{"id": "allow_0", "title": "Running scripts and code snippets"}],
     "empty": "Nothing yet. …", "footer": "These run without asking because you answered Always once. …"},
    {"id": "always_blocked", "title": "Always blocked", "rows": [{"id": "deny_0", "title": "Commands matching", "code": "git push --force*"}],
     "footer": "A few commands are always blocked, whatever the setting: …"},
    {"id": "nobody_there", "title": "When nobody can answer", "rows": [
      {"id": "cron_mode", "title": "Scheduled jobs", "value": "Blocked"},
      {"id": "unattended_mode", "title": "Webhooks and other automatic runs", "value": "Blocked"}], "footer": "…"},
    {"id": "writes", "title": "Memory and skills", "rows": [
      {"id": "memory", "title": "Changes to memory", "value": "Saved without asking"},
      {"id": "skills", "title": "Changes to skills", "value": "Waits for your OK"}]}],
  "note": "You can't change these from Speakeasy yet. In a Hermes chat, /approvals switches how risky commands are handled."}}
```

A row has `id` and `title`, and optionally `value` (short, shown at the trailing edge), `detail`
(a sentence under the title) and `code` (a pattern, shown in a fixed-width font). A section has
`id`, `title`, `rows`, and optionally `empty` (shown when `rows` is empty) and `footer`. `mode` is
`manual`, `smart` or `off`; the timeout row is left out when `mode` is `off`, and the extra
safety-check instructions row appears only in `smart` mode with an `approvals.smart_policy` set.

## POST /voice/tasks/dismiss

Hides finished tasks from the list. Only terminal runs are dismissed; the rest are ignored.
```json
{"run_ids": ["run_0001"]}
```
`200`
```json
{
  "dismissed": [
    "run_0001"
  ]
}
```

## GET /voice/card-image/{run_id}/{n}

`n` is 1-8, the position among that task's image cards. Returns the image bytes with its
`Content-Type` (`image/png`, `image/jpeg`, `image/gif`, `image/webp`). Local images come from
Hermes `MEDIA:` output and are served only when they live under `image_roots` (default: the
Hermes home), are regular files (no symlinks) and are at most 8 MB. Remote product images are
fetched over HTTPS only, with no redirects to private addresses. 404 otherwise.

## GET /voice/shared-image/{run_id}/{n}

`n` is 1-12, the position in that task's `shared` list (a task keeps its first 12, so positions never shift) (screens and pictures; a file there is 404).
Returns the bytes Speakeasy kept of an image the user shared with the task, from the speakeasy
`shared` folder, with its `Content-Type`. Tasks list what they carried as
`"shared": [{"kind": "screen" | "picture" | "file", "app"?, "name"?}]` (only when non-empty;
never a path).

## Look at this: screen, pictures and files

During a call the user can let Hermes see their screen, or drop or paste pictures and files onto the
panel. Everything goes from the app to this server to the user's own Hermes, never to the voice
model, the routing and naming models, quick-answer search, chat notices or logs.

- **Screen sharing** is per call and off at the start of every call and resume. While it's on, each
  new Hermes run started from speech (a new task, a follow-up that starts a new run, a continued DM
  chat) carries one capture of the frontmost window, taken for that request.
- **The server asks for each capture.** When a request heads for Hermes it publishes a `capture`
  event (and lists the request under the snapshot's `captures`). The app first posts `capturing`;
  only on `200` does it capture and upload. A closed request answers `410`, so a late or replayed
  event never captures anything. The server waits up to 2.5 s for the upload (6 s once the app
  reports `uploading`), then the work goes ahead with words only and the voice says why.
- **Pictures and files** wait on the panel (up to 3) and go with the next Hermes request, whether or
  not sharing is on. Pictures go to Hermes as images; other files are saved on the Hermes machine and
  named in the task so Hermes opens them with its own tools.
- **Where they may go:** never into a group chat's Hermes session, a chat thread, or a channel the
  user didn't name. A request that carries them is answered home (or in a channel the user named).
  A capture that only rides along because sharing is on is dropped at such destinations instead.

Limits: images are `image/jpeg` or `image/png`, at most 2.5 MB each, at most 4 per request and
6.5 MB in total (a capture that won't fit is left out, with a spoken reason); files at most 10 MB.

### POST /voice/interactions/{id}/screen

Body exactly `{"on": true | false, "seq": <int ≥ 0>}`. `seq` only goes up within a call; an older
one is ignored and the reply reports the state in force. Turning sharing off closes every open
capture request. `200 {"on", "seq"}`; `409` with `reason` `ended`, `permission` (the call declared
`no_permission`) or `not_declared` (the call never declared `screen`).

### POST /voice/interactions/{id}/captures/{capture_id}

Body `{"status": "capturing" | "uploading" | "failed", "reason"?}`. `capturing` asks whether the
request is still wanted (`200`, else `410 {"reason": "closed"}`); `uploading` extends the wait;
`failed` closes the request and needs one of `permission`, `no_window`, `speakeasy_window`,
`password_manager`, `secure_input`, `blank`, `too_large`, `timeout`, `unsupported`.

### POST /voice/interactions/{id}/attachments

Raw bytes, metadata in headers. `Content-Length` is required (no chunked bodies) and checked before
any of the body is read.

| Header | |
|---|---|
| `X-Speakeasy-Kind` | `screen`, `picture` or `file` |
| `Content-Type` | `image/jpeg` or `image/png` for a screen or picture; anything for a file |
| `X-Speakeasy-Capture-Id` | required for `screen`, not allowed otherwise |
| `X-Speakeasy-Filename` | required for `file`; percent-encoded UTF-8 |
| `X-Speakeasy-App` | optional: the captured app's name |

`200 {"id", "kind"}`; uploading the same capture again returns the same id. Errors: `400` bad
headers, `404` unknown call, `408 {"reason": "timeout"}` the body stalled for 15 s or took longer than
its size allows (a minute up to 1 MB, two minutes above, 15 s per MB for the largest, at most three),
`409` with `reason` `ended`, `too_many` or
`too_large` (no room left in the request), `410 {"reason": "closed"}` the capture request is no
longer open, `413 {"reason": "too_large"}`, `415 {"reason": "unsupported"}` (image bytes that
aren't the declared type).

### DELETE /voice/interactions/{id}/attachments/{attachment_id}

Removes a pending picture or file. `200 {"id", "removed": true}`; `404` unknown; `409 {"reason":
"sent"}` once it went with a request.

## Email drafts

When a task writes an email for the user, Hermes is told **not** to send it and to end its answer
with a fenced `email-draft` block:

````
```email-draft
{
  "from": "me@example.com",
  "to": [
    "Pat Doe <pat@example.org>"
  ],
  "cc": [],
  "bcc": [],
  "subject": "Dinner on Friday",
  "body": "Hi Pat,\n\nStill on for Friday at 7?"
}
```
````

Optional fields: `reply_to_message_id`, `account`. The server strips the block from the spoken
and displayed text and validates it: `to` needs at least one address; every address must be a
plain `name@domain` or `Name <name@domain>`; at most 50 recipients per field; `subject` is one line of up to
300 characters; `body` is plain text (no HTML) of up to 20,000 characters; at most 3 drafts per
answer. Invalid blocks are dropped, never shown half-parsed.

Card-only optional fields (shown on the email card, never sent and never part of the hash):
`thread_subject`, `thread_count` (1–999), `thread_last` (`{"from", "when", "text"}`, the message it
replies to), `unresolved` (people the task couldn't find an address for), `orgs` (`{"Full Name":
"Firm"}`, the firm the ask named beside a person), `notes` (what it changed
or left out from the ask, and why), `attachments` (names). Malformed ones are dropped; the draft
stays valid. The draft's stored JSON keeps them under `context`.

An organisation named in the ask is never a missing recipient: the card's `unresolved` keeps people
only (an entry that reads as a firm, e.g. has `&` or `LLP`, or matches a recipient's address domain,
is dropped from it), and a firm shows as `org` on a recipient (`{"name", "address", "org"}`) only
when that recipient's address domain matches the firm's name. Personal mail hosts never match.

Each valid draft gets a `draft_id` and a `sha256` of its canonical JSON (the sendable fields only:
keys sorted, compact separators, UTF-8). Drafts show on the task as `email_drafts` and in the SSE
`email_drafts` event.

**The email card.** A task with a live draft also carries it as a view in `result.views`: a
`draft` card with `channel: "email"`, `draft_id`, `sha256`, `status`, `send_as`, `subject`,
`body`, `recipients` (`{"to": [{"name", "address"}], "cc": [...], "bcc": [...]}`, `cc`/`bcc` only
when present), `to` (a short display line, for older apps), `thread`, `thread_count`,
`thread_last`, `unresolved`, `notes`, `attachments`, `edited`. It replaces a draft card the task
drew for the same email, else goes last (no other card's index moves), and apps show it as the
job's answer in place of the done card. Its buttons go through the card-action route
(`POST /voice/work/{run_id}/card-action`, `{"view": i, "action", "value"}`):

| action | value | does |
|---|---|---|
| `send` | the card's `sha256` | approves exactly that draft (as `approve` below) |
| `save` | the card's `sha256` | the task saves it to the mail account's Drafts; stays `pending` |
| `discard` | the card's `sha256` | denies it |
| `edit` | `{"sha256", "to", "cc", "bcc", "subject", "body", "after"?}` | a new `pending` draft (new hash) with those fields replaces it; `after: "send"\|"save"` then sends or saves the edited draft in the same request |

A stale hash is `409`. An `edit` (or `discard`) based on an earlier hash is accepted only when every
draft since was the user's own edit; after a task revision it is `409`. Sending an edited draft
tells the task it was edited, so a copy it saved in the mail account is updated, never sent stale.

In Home's one stream (`GET /voice/now` → `stream.entries`), a finished job with a draft also posts
a `result` entry (`{"id": "x:<run_id>", "kind": "result", "at", "item_id", "run_id", "card_id"}`)
at the time the job finished, so the email arrives at the bottom of the chat; the job's `card`
entry stays where it was asked and carries `result_id` (apps scroll there on a tap). The posted
entry keeps its id and place on later reads and edits. Older apps ignore the unknown kind.

| status | meaning |
|---|---|
| `pending` | waiting for the user |
| `approved` | approved; the task's session was told to send it |
| `sent` | the session reported it sent |
| `failed` | the session could not send it (`error` says why) |
| `denied` | denied; the session was told to discard it |
| `revising` | changes requested; a new draft will replace it |
| `superseded` | replaced by a newer draft (hidden from lists; cannot be approved) |

The voice model is told a draft is waiting ("I drafted it — take a look and approve when ready").
A spoken "approve" or "send it" does **not** approve: only the card's Approve button does. Voice can
request changes ("revise it to ..."), which reach the same Hermes session as a follow-up and
produce a new draft.

### POST /voice/drafts/{draft_id}

```json
{"action": "approve", "sha256": "fa7dc978803802821de7277bd9ab00226c63b4c2a3b4113c829e8bcf7baf2dfa"}
```
```json
{"action": "deny", "sha256": "fa7dc978..."}
```
```json
{"action": "revise", "sha256": "fa7dc978...", "instructions": "Make it 8pm and add Alex on cc."}
```

- `sha256` must equal the hash of the draft the user saw, else **409**.
- `approve` continues the task's own Hermes session with a message that the user approved exactly
  this draft (the full draft JSON is included) and asks it to send it now with its email tool and
  report the result. `deny` tells the session not to send and to discard it. `revise` sends the
  instructions and asks for a new `email-draft` block; the new draft gets a new `draft_id` and the
  old one becomes `superseded`.
- Idempotent: repeating the decision already taken returns the current state and never sends twice.
  A different decision on a draft that is no longer `pending` is **409**.

`200`
```json
{
  "draft": {
    "draft_id": "ed_30b3b5f187309e79598c0daf",
    "bcc": [],
    "body": "Hi Pat,\n\nStill on for Friday at 7?",
    "cc": [],
    "from": "me@example.com",
    "subject": "Dinner on Friday",
    "to": [
      "Pat Doe <pat@example.org>"
    ],
    "sha256": "fa7dc978803802821de7277bd9ab00226c63b4c2a3b4113c829e8bcf7baf2dfa",
    "status": "approved",
    "created_at": 1790527324.037801,
    "updated_at": 1790527324.2317472
  }
}
```

Repeating the same approve after it was sent:

`200`
```json
{
  "draft": {
    "draft_id": "ed_30b3b5f187309e79598c0daf",
    "bcc": [],
    "body": "Hi Pat,\n\nStill on for Friday at 7?",
    "cc": [],
    "from": "me@example.com",
    "subject": "Dinner on Friday",
    "to": [
      "Pat Doe <pat@example.org>"
    ],
    "sha256": "fa7dc978803802821de7277bd9ab00226c63b4c2a3b4113c829e8bcf7baf2dfa",
    "status": "sent",
    "created_at": 1790527324.037801,
    "updated_at": 1790527324.2333078
  }
}
```

Wrong hash:

`409`
```json
{
  "error": "draft changed; review the current draft"
}
```

## Walkie: POST /voice/walkie (capability `walkie`, SPK-706)

For a paired device with no screen (a push-to-talk radio): one clip in, a status and a spoken reply
out. Pair it like any other device (`POST /voice/pair`); it sends the same bearer token.

`POST /voice/walkie`: raw body = one utterance (the audio types and cap of `POST /voice/transcribe`),
optional `X-Speakeasy-Client-Id` (a retry is never transcribed, answered or approved twice) and
`X-Speakeasy-Duration`. Hermes transcribes it with the user's speech-to-text, and Home's coordinator
answers it exactly as it answers a voice note on Home: the turn shows in Home's thread and any job it
starts is an ordinary job. Reply `200`:

```json
{
  "turn_id": "wk_0123456789abcdef0123",
  "status": "started",
  "say": "Let me find a store that's open late.",
  "say_id": "5d1c0e2a9f3b4c11",
  "audio_url": "/voice/walkie/wk_0123456789abcdef0123/audio",
  "task_id": "run_0001",
  "poll": true,
  "poll_after_s": 3,
  "transcript": "Find me a hardware store that's open late tonight."
}
```

`status`:
- `heard`: the words arrived; the answer is still being worked out (`say` may hold a short
  acknowledgement). Poll.
- `started`: a job is running (`task_id`); `say` is the acknowledgement, `progress` its live line. Poll.
- `needs_confirmation`: something risky waits. With `confirm.by_voice: true`, `say` reads out the whole
  exact preview (every term the app's card shows, minus links); the device's next clip saying yes or
  no decides that exact preview, once, within `confirm.expires_in_s` (120 s) of it being read out. A
  vague yes ("yes, always") is asked again; a yes after the preview changed or expired approves
  nothing. With `by_voice: false` (a step Hermes asked about, an email draft, a preview too long to
  read safely) it must be approved in the Speakeasy app.
- `done`: `say` is the answer, or the job's spoken result.
- `error`: nothing could be done (no words in the clip, a stopped job); `say` says so.

`GET /voice/walkie/{turn_id}`: the same shape for one turn (without `transcript`); `poll: false` once it
has settled. After a spoken yes, its turn reads `started` ("Approved. Waiting for confirmation.")
until the service's receipt lands, then `done` with what actually happened.

`GET /voice/walkie/{turn_id}/audio`: `say` as speech, made by Hermes' own text-to-speech (the user's
`tts` provider; `Content-Type` follows it, usually `audio/mpeg`). Made on first ask, kept an hour.
`say_id` changes only when `say` does, so a device plays each line once. `503` with `reason`
`no_tts`/`tts_failed` when Hermes can't speak. Turns belong to the device that sent them: another
device gets `404`.

Try it from a laptop:

```sh
say -o q.m4a --data-format=aac "What's the boiling point of water?"
curl -s -X POST "$BASE/voice/walkie" -H "Authorization: Bearer $TOKEN" \
  -H "Content-Type: audio/mp4" --data-binary @q.m4a
curl -s -o reply.mp3 "$BASE/voice/walkie/<turn_id>/audio" -H "Authorization: Bearer $TOKEN"
```

## Sign in to ChatGPT: /voice/codex/login

Capability `codex_login`. Voice through Codex needs the Codex program on the Hermes computer signed
in to ChatGPT, and that computer often has no screen. These routes run Codex's own device-code
login (`codex app-server` → `account/login/start {"type": "chatgptDeviceCode"}`, Codex 0.150.0+):
the user opens the link on any device, enters the code, and Codex saves the sign-in in its own
store. Speakeasy never sees, copies or logs a token and never touches Hermes' own sign-in.

Before any code is shown, the plugin looks for a working sign-in in **every Codex copy on the
machine** (`voice.codex_path`, PATH, Homebrew, npm, the ChatGPT app's bundled Codex, the older
Codex app, Speakeasy's own copy) and silently uses the first one signed in with ChatGPT (saved as
`voice.codex_path`). `GET /voice/status` reports the result as `codex_sign_in`: `chatgpt`,
`api_key` (Codex works but bills an OpenAI API key) or `none`. Apps show **Sign in to ChatGPT**
only for `none` (and offer a switch for `api_key`), never while a working sign-in exists.

**POST** `{}` or `{"switch_from_api_key": true}` (the body may be empty):

- already signed in with ChatGPT (any copy): `{"state": "signed_in"}`; no code.
- signed in with an API key, no `switch_from_api_key`: `409` with `reason: "api_key_signed_in"`.
- no Codex (or only copies older than 0.150.0): Codex is installed/updated the way
  `hermes voice setup --yes` does it, `{"state": "installing"}`; the flow then starts on its own.
- otherwise `{"state": "pending", "verification_url": "https://auth.openai.com/codex/device",
  "user_code": "ABCD-12345", "expires_at": 1767225600, "expires_in": 885}`. A second POST while a
  code is waiting returns the same code (one flow at a time). The URL is always https on an
  openai.com / chatgpt.com host; anything else fails the flow (`502`, `reason: "codex_login_failed"`).

**GET** reports `state`: `idle`, `installing`, `pending` (with the fields above), `signed_in`,
`expired`, `failed` or `cancelled`, plus `message`, `sign_in` and `codex_found`. Poll every ~2 s
while the sheet is open. **DELETE** cancels a waiting code (Codex's child process is stopped).
The code expires with Codex's own 15-minute limit; the child is stopped on expiry.

A call that can't start through Codex returns `502` with a `reason`: `codex_not_signed_in` (the
apps show **Sign in to ChatGPT** instead of Try again, when the server has `codex_login`) or
`codex_plan_no_voice` (the ChatGPT plan or workspace has no realtime voice: the apps offer Grok or
an API key in Settings › Voice instead of a redial).

## GET /voice/settings, PATCH /voice/settings

Stored in `<HERMES_HOME>/speakeasy/settings.json` (0600). Never holds secrets. PATCH takes a
partial object (nested objects merge); unknown keys or invalid values are 400.

| key | default | meaning |
|---|---|---|
| `assistant_name` | `"Hermes"` | what the user calls the assistant; used by the voice rules |
| `user_name` | `""` | how to address the user (optional) |
| `machine_description` | `"this Mac"` | how the rules describe where Hermes runs |
| `voice.provider` | `"codex"` | `codex` (ChatGPT sign-in) or `openai` (API key) |
| `voice.voice` | `""` | voice name; empty = provider default |
| `voice.codex_path` | `""` | path to `codex`; empty = find on PATH |
| `voice.max_call_minutes` | `30` | cap per call; `0` = no limit (a forgotten call keeps using the voice provider's minutes). Stretched up to 2x while a task runs; at the cap the call is paused (resumable) |
| `speech.progress` | `true` | short spoken "still working" updates on long tasks while the call is quiet (finished work, questions and approvals are always spoken, even while muted) |
| `speech.interval_seconds` | `45` | how often those updates come: `30`, `45`, `60`, `90` or `120`. With the mic open (the app posted `/mic` `{"muted": false}`) a task's first line comes 12-20 s in, then one every interval; never-reported calls start at the interval and back off on a quiet task; muted calls get none |
| `idle_pause_minutes` | `15` | pause a silent call after this long; `0` = never. Tasks keep running and stay on the board; a new call starts with them |
| `instructions_extra` | `""` | extra voice instructions (up to 1,000 characters) |
| `hermes_profile` | `""` | Hermes profile for runs; empty = this gateway's |
| `delivery.target` | `"none"` | post finished results to a Hermes chat: `none`, `telegram`, `discord`, `discord:<chat_id>`, `telegram:<chat_id>[:<thread_id>]`, ... |
| `delivery.new_thread` | `false` | run each task in a new thread of the default target when `threads_supported` (older `new_thread_per_task` is accepted and migrated) |
| `delivery.channels` | `[]` | up to 8 opted-in channels: `{target, label, topic, new_thread}`. A new task goes to the channel named in the request ("put this in #work"), else the one whose `topic` fits (routing model), else `delivery.target`. `new_thread` runs the task in a new thread there (Discord, Telegram, Slack, Matrix; needs `threads_supported`), otherwise the answer is posted there. Follow-ups stay where their task runs |
| `continuity.enabled` | `true` | when a request is about something already being discussed in a Hermes chat or thread, continue inside that conversation (with its history) and post the reply there |
| `audio_duck.enabled` | `false` | lower the Mac's output volume while the assistant speaks, on calls whose app runs on the Mac running Hermes (never for an iPhone or another computer). Settings › Behavior in the Mac app, or `hermes voice config set audio_duck.enabled true`. macOS only; `SPEAKEASY_VOICE_DUCK=0` in the environment also turns it off |
| `audio_duck.level` | `30` | output volume (0-100) while ducked; a volume already at or below it, or muted, is left alone |
| `audio_duck.hold_s` | `4.0` | seconds without the assistant's speech (0.5-60) before the old volume comes back; it also comes back when the call ends. A volume the user changed while ducked is kept; if the output device changed while ducked, the old volume goes back on the device that was ducked (or the duck just ends if it's gone) |
| `server.advertised_url`, `server.tailscale_name` | `""` | set by `hermes voice setup`: the address other devices use (e.g. the tailnet URL) |
| `brief.auto_refresh` | `true` | daily background brief refresh when its inputs change |
| `brief.include_recent_voice` | `true` | include recent voice turns in a new call's context |
| `image_roots` | `[]` | extra directories image cards may come from (the Hermes home is always allowed) |
| `onboarding.names_set`, `onboarding.delivery_set` | `false` | first-run checklist flags |

`200`
```json
{
  "settings": {
    "assistant_name": "Hermes",
    "user_name": "",
    "machine_description": "this Mac",
    "voice": {
      "provider": "openai",
      "voice": "",
      "codex_path": "",
      "max_call_minutes": 30
    },
    "idle_pause_minutes": 15,
    "instructions_extra": "",
    "hermes_profile": "",
    "delivery": {
      "target": "none",
      "new_thread": false,
      "channels": []
    },
    "continuity": {
      "enabled": true
    },
    "brief": {
      "auto_refresh": true,
      "include_recent_voice": true
    },
    "image_roots": [],
    "onboarding": {
      "names_set": false,
      "delivery_set": false
    }
  }
}
```

```json
{"assistant_name": "Nova", "delivery": {"target": "telegram"}}
```
`200` returns the full settings, as for GET.

## GET /voice/brief, PUT /voice/brief, POST /voice/brief/rewrite

The voice brief is written by the user's own Hermes (see VOICE_PROMPT.md) and stored in
`<HERMES_HOME>/speakeasy/voice-brief.md`. `state` is `none`, `writing`, `ready`, `edited` or `failed`.

`200`
```json
{
  "brief": "",
  "state": "none",
  "updated_at": null,
  "edited": false,
  "auto_refresh": true,
  "error": null,
  "words": 0
}
```

PUT sets it by hand (`{"brief": "# User\n..."}`). It must be 200-12,000 characters, contain the
five sections (User, Assistant persona, Capability map, Answer preferences, Current context) and
no secrets or card-like numbers, else **422**. A manual edit turns auto-refresh off for it
(`state: "edited"`). `{"brief": ""}` deletes it.

POST `/voice/brief/rewrite` (body `{}`) asks Hermes to write a new brief in the background and
returns `202` with the status (`state: "writing"`) and the current `brief`. 409 if the Hermes API
is not configured. Poll GET or `/voice/status` → `brief_state`.

When a write fails because Hermes has no AI model yet, the status says `waits_for_model: true` and
the plugin writes the brief by itself once Hermes has one (it looks every 30 s), on top of the
hourly retry for other failures.


### Tune from my calls

`POST /voice/brief/tune` (body `{}`, 202) asks Hermes to read the last week of calls next to the brief
and propose at most 8 edits. `GET /voice/brief/tune` returns
`{"state": "none|working|ready|failed", "calls": N, "summary", "edits": [...], "product_issues": [...], "error"}`.
Each edit is `{"id", "kind": "add|change|remove", "section" (add), "old" (change/remove: an exact brief line),
"new" (add/change), "why", "evidence"}`; edits that don't match the brief or look like secrets are dropped
server-side. `POST /voice/brief/tune/apply` with `{"accept": [ids]}` applies only those edits (the brief is
then marked edited, so auto-refresh leaves it alone). Calls are kept locally in `call-log.jsonl` (owner-only,
14 days / 60 calls); their text goes to the model Hermes uses only when a tune is requested. Each entry
carries the paired device's id (`device`) and the app build it last reported (`client`, see
the client header above; absent for older apps).

## Push notifications

Notifications reach a paired iPhone or iPad while the app is closed, and **no words about the work
leave this Hermes**: the relay that wakes the phone gets only opaque ids. `capabilities.push` in
`GET /voice/status` says the plugin has this (0.3.33+).

```
Hermes plugin ──signed {device_token, environment, kind, nonce, collapse_id, event_id}──▶ relay (speakeasy-push.todd-562.workers.dev)
relay ──generic alert "Your Hermes has an update" + mutable-content + event id──▶ APNs ──▶ phone
phone's Notification Service Extension ──GET /voice/push/events/{id} (device token)──▶ this Hermes
                                        ◀── {"title": "Done: Speed up the dashboard", "body": …}
```

### POST /voice/push

```json
{"apns_token": "<hex>", "environment": "sandbox" | "production", "kinds": ["finished", "needs_you", "failed", "reply", "home"],
 "known": ["finished", "needs_you", "failed", "reply", "home"]}
```

`known` (optional, apps from build 86): every kind the app shows a switch for. A kind in `known` but
not in `kinds` is off. An app that doesn't send `known` gets `home` whenever it wants `reply`.

→ `200 {"ok": true, "enabled": true, "kinds": [...], "relay": "https://speakeasy-push.todd-562.workers.dev", "available": true, "seal_key": "<base64url, 32 bytes>"}`.
`seal_key` (also in the pairing reply) is this device's own key for **sealed words**: each
notification carries `sealed` = base64url(nonce 12 ‖ ChaCha20-Poly1305 ciphertext ‖ tag 16, AAD
`speakeasy-push-v1`) of `{"title", "body", "kind", "run_id", "level"}`, sealed on this computer. The
relay and APNs carry only that ciphertext; the phone's Notification Service Extension opens it and
shows the real words (a secure-input request is `level: "restricted"`; a locked phone follows the
privacy level). If it can't open it, the extension fetches `/voice/push/events/{id}` as before, and
failing that shows "Hermes has a question for you". A relay from before `sealed` gets the old body.
`{"enabled": false}` turns notifications off and forgets the token. The token is kept in
`devices.json` next to the device (`push: {apns_token, environment, kinds, updated_at}`); revoking the
device drops it. `400` for a token that isn't hex, an unknown environment or kind.

### When Hermes notifies

Only when the app is **not** open on that device. An app that reports where it is
(`POST /voice/push/presence`, `capabilities.push_home`) is believed: after `"away"` nothing it does
counts as open (a request finishing in the background, a Live Activity's follow, a stream iOS hasn't
closed); after `"here"` it is open while it keeps making requests (2 minutes of silence = gone). An
app that doesn't report: no live `/events` stream from it and no request from it in the last
`push.presence_s` seconds (default 45; 12 for `home`, whose answer lands seconds after the message's
own request). The extension's own fetch doesn't count. Each event notifies a device once.

| kind | when | title |
|---|---|---|
| `finished` | a task completed | `Done: <task>` |
| `needs_you` | an approval is waiting, a result asks a question, a result holds an approval card ("Waiting for you to tap Post."; as a `home` answer, "<task>: waiting for you to tap Post."), or an email draft is ready | `Needs you: <task>` |
| `failed` | a task failed | `Failed: <task>` |
| `reply` | an answer landed in a Hermes conversation the task was sent to | `New reply: <task>` |
| `home` | Home answered something the user wrote in Home: the coordinator's answer (never its acknowledgement or a status line), or the result/question of a job a Home message started | the assistant's name |

`home` travels to the relay as `reply`; its sealed words and its event carry `home`, the Home entry
to open (`m:<message id>` for a chat answer, `c:<run id>` for a job). A Home job's result notifies as
`home` **instead of** its `finished`/`needs_you`/`reply`; a phone that turned `home` off gets that kind.
The body is the first 180 characters of the answer.

A user stopping a task, and a conversation turn still going elsewhere, notify nothing.

### GET /voice/push/events/{id}

`200 {"kind", "title", "body", "run_id", "thread_id", "home"?}` for the device the notification went to;
`404` for any other device, an unknown id, or after 6 hours (kept in memory only). Not a sign the app is open.

### The relay

`relay/push/` (Cloudflare Worker). The plugin registers once (`POST /v1/register` →
`{install_id, secret}`, saved to `speakeasy/push_install.json`, 0600) and signs every
`POST /v1/notify`: `X-Speakeasy-Install`, `X-Speakeasy-Timestamp`, and
`X-Speakeasy-Signature = hex HMAC-SHA256(secret, "v1\n<install>\n<timestamp>\n<sha256 hex of body>")`.
The relay refuses any body field beyond the six above, replays (nonce), timestamps off by more than
5 minutes, and rate-limits per install and per device token. A relay from before sealed words refuses `sealed` with `400 {reason: "invalid", field: "exactly ..."}`;
the plugin then sends plain wake-ups (and logs it once). Every send logs one line: kind, relay status,
APNs status, sealed/plain (never the token or the words). Its reply `{ok, status, reason, invalid_token}`:
`invalid_token: true` (APNs said the token is dead) makes the plugin forget that token.

Settings: `push: {enabled: true, relay_url: "https://speakeasy-push.todd-562.workers.dev", presence_s: 45}`
(`relay_url` must be https, or http on 127.0.0.1/localhost for local testing).

## Secure input (keys, admin passwords, website logins)

Servers with `capabilities.secret_input`. When a Speakeasy job (call job, typed job, history
message, linked task) needs something only the user should type, the agent's turn waits on a
**secure box** instead of asking in the conversation:

| kind | Hermes asks through | the answer goes to |
| --- | --- | --- |
| `secret` | a skill's missing `required_environment_variables` (secret capture) | `save_env_value_secure` → the profile `.env` as `env_var` |
| `sudo` | a terminal command that needs `sudo` (sudo password prompt) | that one command's stdin; Speakeasy drops Hermes' cached copy after the tool call (allow once) |
| `login` | `browser_vault action=save_login` | Hermes' encrypted vault, bound to `origin`; filled model-blind |
| `code` | `browser_vault action=enter_code` | typed into the page once (a code entered on the login card answers the next ask for that site) |

Requests expire with Hermes' own deadlines (120 s key/sudo, 180 s login/code). Skip, expiry, or the
job stopping return Hermes' "skipped / declined" result. The job shows a "Waiting for you" milestone,
a `needs_you` push names the need (never a value), and a live call says one line ("I need a key to
continue — I've put a secure box on your screen") and is told never to ask for the value aloud.

### GET /voice/secrets

`{"requests": [...], "wired": {"secret": true, "sudo": true, "login": true}}`. Only requests this
device may answer (a call's job: the device that placed the call; a job with no call: any paired
device). Each request: `id` (`sec_…`), `kind`, `job`, `run_id`, `session_id`, `expires_at`,
`seconds_left`, `label`, `stored_where`, and per kind `env_var`/`prompt`/`help`/`skill`/`reason`/`skip_label`
(secret: `reason` says which skill asked and why, `skip_label` is the Skip button's wording),
`command` (sudo, credentials masked as Hermes' approval prompts mask them), `origin`/`site` (login),
`site`/`help` (code). A call's event feed also carries them as a `secure_inputs` event.
Never contains a value.

### POST /voice/secrets/{id}

Body: `{"value": "…"}`, or for `login` `{"identifier": "…", "password": "…", "code": "…"?}`, or
`{"action": "skip"}`. Reply: `{"ok": true, "outcome": "sent" | "skipped", "stored_as"?, "site"?}`.
Device-token auth; single use (a second answer is 404); 403 `wrong_device`; 404 `closed` once
answered, skipped or expired; 429 after 12 answers a minute from one device; 413 over 16 KB.
The body is read into a buffer that is zeroed after the handoff and is never parsed into a log
line, stored in `state.sqlite3`, published or echoed. Values entered are fingerprinted (keyed
hash, in memory) so any later Hermes output that echoes one is replaced with `[redacted]` before
Speakeasy stores, speaks, pushes or returns it.

### POST /voice/openai-key

Settings › Voice › Add key (capability `openai_key`): the user pastes the OpenAI API key for the
API-key voice into the app's secure box instead of running `hermes voice setup --api-key` on the
Hermes computer. Body: `{"value": "sk-…"}` (exactly that key). Saved through Hermes' env writer as
`SPEAKEASY_OPENAI_API_KEY` in this profile, the same place setup puts it. Reply:
`{"saved": true, "api_key_set": true}` — never the key. 400 for anything that isn't a key (`reason`
`not_a_key` when it doesn't start with `sk-`), 403 `managed` when Hermes refuses the write (an
administrator manages the key), 429 after 8 tries a minute from one device, 413 over 16 KB. The
body is read into a buffer that is zeroed whatever happens; it is never logged, stored in
`state.sqlite3`, published or echoed.

## GET /voice/status

Readiness. `voice_ready` is true when the chosen provider can start a call. `agent_model` (capability `agent_model`) says whether Hermes can run a turn at all: `ok`, `missing` (Hermes' own provider resolver finds no AI provider, e.g. a fresh install whose setup wizard was skipped; every task would fail, so the Setup check adds a blocking `agent_model` row that copies `hermes model`) or `unknown` (can't tell, e.g. an older Hermes; apps show nothing). When Codex is missing or signed out, `codex_message` says what to do. Grok voice (beta): `grok_beta` (the setting), `grok_signed_in` (Hermes holds an xAI sign-in), `grok_api_key_set` (`XAI_API_KEY` fallback), `grok_ready` and `grok_message` (what to do, e.g. run `hermes auth add xai-oauth`); with provider `grok`, onboarding's `codex_message` carries the Grok message. `threads_supported` reports whether this Hermes can open a new thread per task (its webhook platform must be on; `threads_reason` says why not). `routing_model` names the model task routing uses (`auxiliary.speakeasy_router`), `routing_hint` how to change it. `advertised_url` / `tailscale_name` are the address setup advertised (empty = local only). `room_listening` (plugin 0.2.51+) is true when the server takes listening mode's `room` with `POST /voice/sessions`; missing on older plugins, which reject unknown session fields. `room_on_resume` is true when it also takes `room` with `resume_from`, which listening mode during a call needs (the app checks it before pausing the call for listening). `input_text` is true when the server takes a typed turn on a live call (`POST /voice/interactions/{id}/input-text`); missing on older plugins, which answer that route with 404, so apps show their composer only when it's true.
`attachments` says whether runs can carry images (`images`) and how Hermes reads them (`vision`:
`native` the main model sees them, `described` an auxiliary vision model describes them, `none`, or
`unknown` until the first check), plus the Look at this limits. Apps hide screen sharing and refuse
drops when it's missing, `images` is false or `vision` is `none`.
`capabilities` lists newer features this server supports: `card_actions`, `job_progress`,
`spoken_choices`, `summary_points`, `task_messages`, `input_text`, `job_activity`, `tool_log`, `job_subagents`, `history`, `secret_input`, `model_choice`, `schedules`, `task_stop`, `openai_key`, `video_attachments` (each `true`). A missing object or flag means an older server:
hide the matching controls and keep the old behaviour.

### Agent kind

Plugin 0.3.37+ says which agent this server hands work to, in `GET /voice/status` and the pair
response. Older apps ignore it; a missing `agent` means Hermes.

```json
"agent": {"kind": "hermes", "display_name": "Hermes", "version": "0.22.5", "host": "hermes"}
```

`kind` is the agent (`hermes` today), `display_name` the name to show for it, `version` its own
version when it reports one (may be empty), `host` the program the server runs inside (`hermes`).
Features an agent doesn't offer are `false` in `capabilities`: `history` (past conversations),
`job_subagents` (helpers a task started) and `questions` (a task can end on a question card). With
Hermes all three are `true`, as before.

`200`
```json
{
  "assistant_name": "Hermes",
  "user_name": "",
  "provider": "openai",
  "voice": "marin",
  "voice_ready": true,
  "codex_found": true,
  "codex_signed_in": true,
  "codex_message": "Signed in to Codex.",
  "api_key_set": true,
  "brief_state": "none",
  "agent_model": "ok",
  "hermes_api_ok": true,
  "hermes_api_key_set": true,
  "delivery_target": "none",
  "threads_supported": true,
  "threads_reason": "",
  "thread_platforms": ["discord", "matrix", "slack", "telegram"],
  "continuity_enabled": true,
  "devices": 1,
  "routing_model": "Hermes auxiliary default (auto)",
  "routing_hint": "Change it with `hermes model` → auxiliary tasks, or in your Hermes config under auxiliary → speakeasy_router.",
  "advertised_url": "",
  "tailscale_name": "",
  "attachments": {"images": true, "vision": "native", "max_attachments": 3, "max_image_bytes": 2500000,
                  "max_request_image_bytes": 6500000, "max_file_bytes": 10000000},
  "room_listening": true,
  "room_on_resume": true,
  "input_text": true,
  "version": "0.2.0",
  "capabilities": {"card_actions": true, "job_progress": true, "spoken_choices": true, "summary_points": true,
                   "task_messages": true, "input_text": true, "job_activity": true, "tool_log": true,
                   "job_subagents": true}
}
```

## GET /voice/destinations

Where results can be posted, read from the Hermes gateway state and config with no secrets:
connected platforms, their home channels and chats the gateway has seen. Each has a `target`
string ready for `delivery.target`.

`200`
```json
{
  "destinations": [],
  "none": {
    "target": "none",
    "name": "Don't post results anywhere"
  },
  "current": "none",
  "threads_supported": true,
  "threads_reason": "",
  "thread_platforms": ["discord", "matrix", "slack", "telegram"]
}
```

With platforms connected, each entry looks like:
```json
{"platform": "telegram", "connected": true, "state": "connected", "target": "telegram",
 "home_channel": {"name": "Home", "target": "telegram:123456"},
 "chats": [{"name": "Trip planning", "type": "group", "target": "telegram:-100222"}]}
```

## POST /voice/destinations/suggest

Body `{}`. Runs one read-only Hermes turn (up to 90 s) that sees only the chat labels and targets
from `/voice/destinations` and proposes up to 5 channels from what it knows about the user. Every
item is checked against those targets and the `delivery.channels` rules; anything else is dropped.
Nothing is saved: the app shows the list and the user picks.

`200`
```json
{"suggestions": [{"target": "discord:9000000000001", "label": "#general", "topic": "everyday questions", "new_thread": false}]}
```
`502` with a plain `error` when Hermes can't answer or suggests nothing usable.

## GET /voice/onboarding, POST /voice/onboarding

The first-run checklist. `complete` is true when the device is paired, voice is ready, and names and delivery are confirmed (the brief is optional).

`200`
```json
{
  "steps": {
    "paired": true,
    "codex_signed_in": true,
    "voice_ready": true,
    "names_set": false,
    "delivery_set": false,
    "brief_ready": false
  },
  "complete": false,
  "brief_state": "none",
  "codex_message": "Signed in to Codex.",
  "assistant_name": "Hermes",
  "user_name": "",
  "delivery_target": "none",
  "continuity_enabled": true,
  "advertised_url": "",
  "tailscale_name": ""
}
```

POST confirms any of `assistant_name`, `user_name`, `delivery_target`, `continuity_enabled`, and can start the first
brief write with `"write_brief": true`. It returns the checklist plus the updated `settings`.
```json
{"assistant_name": "Nova", "user_name": "Sam", "delivery_target": "none"}
```
`200`
```json
{
  "steps": {
    "paired": true,
    "codex_signed_in": true,
    "voice_ready": true,
    "names_set": true,
    "delivery_set": true,
    "brief_ready": false
  },
  "complete": true,
  "brief_state": "none",
  "codex_message": "Signed in to Codex.",
  "assistant_name": "Nova",
  "user_name": "Sam",
  "delivery_target": "none"
}
```

(`settings` omitted above.)
