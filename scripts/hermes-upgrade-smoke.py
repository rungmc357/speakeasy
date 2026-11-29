#!/usr/bin/env python3
"""Smoke-test the Speakeasy plugin against a real Hermes gateway in a throwaway HERMES_HOME.

Starts a fake OpenAI-compatible model server (canned replies, no paid calls), writes a temp
HERMES_HOME that enables the API server and the Speakeasy plugin, runs the real
``hermes gateway run`` from the given Hermes checkout, then drives the voice server over HTTP:
pair a device, health, endpoints, Home model + message, start a job through Hermes' own
/v1/runs, wait for it to finish, and read it back through history and the work list.

    python scripts/hermes-upgrade-smoke.py --hermes ~/spk177-dryrun/hermes-agent [--keep]

Never touches ~/.hermes: everything lives in a temp dir; ports are picked free. Exit 0 = all PASS.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

PLUGIN_SRC = Path(__file__).resolve().parents[1] / "plugin" / "speakeasy"
FAILS: list[str] = []
MODEL_CALLS: list[dict] = []


def check(label: str, ok: bool, detail: object = "") -> bool:
    print(("PASS " if ok else "FAIL ") + label + (f"  ({str(detail)[:400]})" if detail != "" and not ok else ""),
          flush=True)
    if not ok:
        FAILS.append(label)
    return ok


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class FakeModel(BaseHTTPRequestHandler):
    """Just enough of the OpenAI chat API: /v1/models and streaming or plain chat completions."""
    def log_message(self, *a):  # quiet
        pass

    def _json(self, code: int, obj) -> None:
        data = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            return self._json(200, {"object": "list", "data": [{"id": "fake-model", "object": "model",
                                                                "context_length": 128000}]})
        self._json(404, {"error": "nope"})

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        MODEL_CALLS.append(body)
        last = ""
        for m in reversed(body.get("messages") or []):
            if m.get("role") == "user":
                c = m.get("content")
                last = c if isinstance(c, str) else json.dumps(c)
                break
        if "title" in json.dumps(body.get("messages", []))[:4000].lower() and len(body.get("messages") or []) <= 3:
            text = "Invented smoke job"
        else:
            text = ("STATUS: Answering the test question\nThe answer is 42. "
                    "SPOKEN: The answer is forty-two.") if "smoke" in last.lower() else "Hello from the fake model."
        if body.get("stream"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            base = {"id": "c1", "object": "chat.completion.chunk", "created": int(time.time()), "model": "fake-model"}
            for piece in (text[: len(text) // 2], text[len(text) // 2:]):
                chunk = dict(base, choices=[{"index": 0, "delta": {"role": "assistant", "content": piece},
                                             "finish_reason": None}])
                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
            done = dict(base, choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}],
                        usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20})
            self.wfile.write(f"data: {json.dumps(done)}\n\ndata: [DONE]\n\n".encode())
            self.wfile.flush()
            return
        self._json(200, {"id": "c1", "object": "chat.completion", "created": int(time.time()), "model": "fake-model",
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": text},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20}})


def http(method: str, url: str, body=None, token: str | None = None, timeout: float = 20, headers=None):
    req = urllib.request.Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {token}"} if token else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        raw = e.read() or b"{}"
        try:
            return e.code, json.loads(raw)
        except ValueError:
            return e.code, {"raw": raw[:300].decode(errors="replace")}
    except (urllib.error.URLError, OSError) as e:
        return 0, {"error": str(e)}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--hermes", required=True, help="Hermes checkout with venv/")
    ap.add_argument("--keep", action="store_true")
    ap.add_argument("--boot-timeout", type=float, default=150)
    args = ap.parse_args()
    hermes = Path(args.hermes).expanduser().resolve()
    py = hermes / "venv" / "bin" / "python"
    if Path.home() / ".hermes" == Path(os.environ.get("HERMES_HOME", "/nonexistent")):
        sys.exit("refusing: HERMES_HOME points at the real install")

    model_port, api_port, voice_port = free_port(), free_port(), free_port()
    model = ThreadingHTTPServer(("127.0.0.1", model_port), FakeModel)
    threading.Thread(target=model.serve_forever, daemon=True).start()

    root = Path(tempfile.mkdtemp(prefix="spk177-smoke-"))
    home = root / "home"
    (home / "plugins").mkdir(parents=True)
    shutil.copytree(PLUGIN_SRC, home / "plugins" / "speakeasy", ignore=shutil.ignore_patterns("__pycache__"))
    (home / "config.yaml").write_text(
        "model:\n  provider: custom\n  default: fake-model\n"
        f"  base_url: http://127.0.0.1:{model_port}/v1\n  api_key: fake-key-not-real\n"
        "plugins:\n  enabled:\n    - speakeasy\n"
        "gateway:\n  platforms:\n    voice:\n      enabled: true\n      extra:\n"
        f"        port: {voice_port}\n        host: 127.0.0.1\n"
        "memory:\n  memory_enabled: false\n  user_profile_enabled: false\n"
        "compression:\n  enabled: false\n")
    api_key = secrets.token_hex(24)
    (home / ".env").write_text(f"API_SERVER_KEY={api_key}\nAPI_SERVER_ENABLED=true\nAPI_SERVER_PORT={api_port}\n"
                               "API_SERVER_HOST=127.0.0.1\n")
    env = {"HOME": str(root / "userhome"), "HERMES_HOME": str(home), "PATH": f"{hermes/'venv'/'bin'}:/usr/bin:/bin",
           "TMPDIR": str(root / "tmp"), "HERMES_DISABLE_LAZY_INSTALLS": "1", "NO_COLOR": "1",
           "SPEAKEASY_NO_KEYCHAIN": "1"}
    for d in ("userhome", "tmp"):
        (root / d).mkdir()
    print(f"smoke home {home}  model :{model_port}  api :{api_port}  voice :{voice_port}", flush=True)

    ver = subprocess.run([str(py), "-m", "hermes_cli.main", "--version"], cwd=hermes, env=env,
                         capture_output=True, text=True, timeout=60)
    print("hermes:", (ver.stdout or ver.stderr).strip().splitlines()[:1], flush=True)

    plist = subprocess.run([str(py), "-m", "hermes_cli.main", "plugins", "list"], cwd=hermes, env=env,
                           capture_output=True, text=True, timeout=120)
    check("hermes plugins list shows speakeasy", "speakeasy" in plist.stdout, plist.stdout[-400:] + plist.stderr[-400:])

    log = open(root / "gateway.log", "w")
    gw = subprocess.Popen([str(py), "-m", "hermes_cli.main", "gateway", "run"], cwd=hermes, env=env,
                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    try:
        t0 = time.time()
        voice_ok = api_ok = False
        while time.time() - t0 < args.boot_timeout and gw.poll() is None:
            voice_ok = voice_ok or http("GET", f"http://127.0.0.1:{voice_port}/health", timeout=3)[0] == 200
            api_ok = api_ok or http("GET", f"http://127.0.0.1:{api_port}/health", timeout=3)[0] == 200
            if voice_ok and api_ok:
                break
            time.sleep(1)
        boot = time.time() - t0
        check(f"gateway up, API server answers /health ({boot:.0f}s)", api_ok, f"gateway exit={gw.poll()}")
        if not check(f"voice platform answers /health ({boot:.0f}s)", voice_ok, f"gateway exit={gw.poll()}"):
            return 1
        st, health = http("GET", f"http://127.0.0.1:{voice_port}/health")
        print("health:", json.dumps(health)[:300], flush=True)
        check("plugin version reported", bool(health.get("version")), health)

        pair = subprocess.run([str(py), "-m", "hermes_cli.main", "voice", "pair"], cwd=hermes, env=env,
                              capture_output=True, text=True, timeout=120)
        code = next((w for line in pair.stdout.splitlines() if line.startswith("Pairing code:")
                     for w in line.split() if w.isdigit() and len(w) == 6), None)
        check("hermes voice pair prints a code", bool(code), pair.stdout[-300:] + pair.stderr[-300:])
        st, paired = http("POST", f"http://127.0.0.1:{voice_port}/voice/pair",
                          {"code": code or "000000", "device_name": "Smoke Phone"})
        token = paired.get("token")
        if not check("POST /voice/pair redeems the code", st == 201 and bool(token), (st, paired)):
            return 1
        V = f"http://127.0.0.1:{voice_port}"
        st, ep = http("GET", f"{V}/voice/endpoints", token=token)
        check("GET /voice/endpoints", st == 200, (st, ep))
        st, _ = http("GET", f"{V}/voice/endpoints")
        check("unauthenticated request refused", st in (401, 403), st)
        st, caps = http("GET", f"{V}/voice/status", token=token)
        check("GET /voice/status (capabilities)", st == 200, (st, str(caps)[:200]))
        print("status capabilities:", json.dumps(caps.get("capabilities", caps))[:500], flush=True)
        st, hm = http("GET", f"{V}/voice/home/model", token=token)
        check("GET /voice/home/model lists the work model", st == 200, (st, str(hm)[:300]))
        print("home model:", json.dumps(hm)[:400], flush=True)
        st, opts = http("GET", f"http://127.0.0.1:{api_port}/api/model/options",
                        token=api_key)
        check("Hermes GET /api/model/options (plugin model list source)", st == 200, (st, str(opts)[:200]))

        calls_before = len(MODEL_CALLS)
        st, home_reply = http("POST", f"{V}/voice/home/message",
                              {"text": "hey there", "client_id": "smoke-home-1"}, token=token, timeout=90)
        check("POST /voice/home/message answers", st == 200, (st, str(home_reply)[:300]))
        print("home reply:", json.dumps(home_reply)[:400], flush=True)

        st, job = http("POST", f"{V}/voice/work", {"text": "Smoke test: what is six times seven?",
                                                   "client_id": "smoke-job-1"}, token=token, timeout=60)
        run_id = job.get("run_id") or job.get("id")
        check("POST /voice/work starts a job", st == 202 and bool(run_id), (st, job))
        status, detail = None, {}
        t1 = time.time()
        while run_id and time.time() - t1 < 150:
            st, detail = http("GET", f"{V}/voice/work/{run_id}", token=token)
            w = detail.get("work") if isinstance(detail.get("work"), dict) else detail
            status = w.get("status") or w.get("state")
            if status in ("done", "completed", "failed", "stopped", "error", "cancelled"):
                break
            time.sleep(2)
        check(f"job finished ({status}, {time.time()-t1:.0f}s)", status in ("done", "completed"),
              json.dumps(detail)[:600])
        text = json.dumps(detail)
        check("job result carries the model's answer", "42" in text, text[:600])
        check("fake model was actually called by Hermes", len(MODEL_CALLS) > calls_before, len(MODEL_CALLS))
        st, latest = http("GET", f"{V}/voice/work/latest", token=token)
        check("GET /voice/work/latest lists the job", st == 200 and (run_id or "x") in json.dumps(latest),
              (st, str(latest)[:300]))
        st, hist = http("GET", f"{V}/voice/history", token=token, timeout=30)
        check("GET /voice/history", st == 200, (st, str(hist)[:300]))
        sid = job.get("session_id") or (detail.get("work") or {}).get("session_id")
        if sid:
            st, page = http("GET", f"{V}/voice/history/{sid}", token=token, timeout=30)
            check("GET /voice/history/{session} reads the job's Hermes session", st == 200 and "42" in json.dumps(page),
                  (st, str(page)[:300]))
            st, steer = http("POST", f"{V}/voice/history/{sid}/message",
                             {"text": "Smoke follow-up: and eight times eight?", "client_id": "smoke-fu-1"},
                             token=token, timeout=60)
            check("POST /voice/history/{session}/message (continue a session)", st in (200, 202), (st, str(steer)[:300]))
        else:
            check("job reports its Hermes session id", False, json.dumps(detail)[:400])
        st, now = http("GET", f"{V}/voice/now?now=1", token=token, timeout=30)
        check("GET /voice/now", st == 200, (st, str(now)[:200]))
        st, stack = http("GET", f"{V}/voice/home/stack", token=token, timeout=30)
        check("GET /voice/home/stack", st == 200, (st, str(stack)[:200]))
        st, sched = http("GET", f"{V}/voice/schedules", token=token, timeout=30)
        check("GET /voice/schedules (Hermes cron store)", st == 200, (st, str(sched)[:200]))
        st, projects = http("GET", f"{V}/voice/projects", token=token, timeout=30)
        check("GET /voice/projects held out by design (501 'not in this version')",
              st == 501 and "this version of Speakeasy" in json.dumps(projects), (st, str(projects)[:200]))
        st, call = http("POST", f"{V}/voice/sessions", {"sdp": "v=0\r\no=- 1 1 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"},
                        token=token, timeout=60, headers={"Idempotency-Key": "smoke-call-0001"})
        print(f"call open (no voice sign-in in a throwaway home, refusal expected): {st} {str(call)[:300]}", flush=True)
        check("POST /voice/sessions fails cleanly (no 500) without a voice sign-in", st != 500 and st != 0, (st, call))
        time.sleep(3)
    finally:
        try:
            os.killpg(gw.pid, signal.SIGTERM)
            gw.wait(timeout=30)
        except Exception:
            os.killpg(gw.pid, signal.SIGKILL)
        log.close()
        model.shutdown()
    glog = (root / "gateway.log").read_text(errors="replace")
    tb = [l for l in glog.splitlines() if "Traceback" in l or "speakeasy" in l.lower() and ("error" in l.lower() or "exception" in l.lower())]
    print(f"gateway log: {len(glog.splitlines())} lines, {len(tb)} speakeasy error/traceback lines", flush=True)
    for line in tb[:25]:
        print("  LOG", line[:300])
    agent_log = home / "logs" / "agent.log"
    if agent_log.exists():
        bad = [l for l in agent_log.read_text(errors="replace").splitlines()
               if "speakeasy" in l.lower() and (" ERROR " in l or "Traceback" in l or "exception" in l.lower())]
        print(f"agent.log speakeasy errors: {len(bad)}")
        for line in bad[:25]:
            print("  AGENT", line[:300])
    print(f"\n{len(FAILS)} failed: {FAILS}" if FAILS else "\nALL PASS")
    if args.keep:
        print("kept", root)
    else:
        shutil.rmtree(root, ignore_errors=True)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
