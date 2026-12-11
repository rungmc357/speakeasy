import asyncio
import threading
import urllib.request

import pytest

from fakes import ModuleClock, wait_for
from speakeasy import calls, home_chat as hc
from test_home_chat_says_when_done import finish, finish_lines, start_held, stream


def test_restarted_feed_resets_future_cursor_and_continues(server, service):
    request = urllib.request.Request(server.base_url + '/voice/history/events', headers={
        'Authorization': f'Bearer {server.token}', 'Last-Event-ID': '98765'})
    with urllib.request.urlopen(request, timeout=4) as response:
        events = (line.partition(':')[2].strip() for line in map(bytes.decode, response) if line.startswith('event:'))
        assert next(events) == 'reset'
        service.history_events.publish('session_updated', {'session_id': 'paper'})
        assert next(events) == 'session_updated'


def test_written_answer_does_not_wait_for_narration(server, service, hermes, monkeypatch):
    chat = service.home_chat
    run_id, _ = start_held(server, service, hermes)
    monkeypatch.setattr(chat, '_call_follows', lambda key: True)
    frozen = chat.clock()
    chat.clock = lambda: frozen
    key = finish(service, hermes, run_id)
    wait_for(lambda: finish_lines(service, run_id), timeout=2)
    chat.note_settled(key, 'completed')
    answers = [e for e in stream(server) if e['id'] == 'd:' + run_id]
    assert len(answers) == 1 and answers[0]['text'].endswith('A third one.')
    assert chat._finish_grace('interrupted') == hc.DONE_GRACE_S


def test_typed_formatting_reaches_worker(service, hermes):
    prompts = []
    hermes.responder = lambda prompt, sid: prompts.append(prompt) or 'Checked.'
    text = 'Check the layout:\n\nif flag:\n    record(42)\n\t# keep  spaces'
    service.start_job({'text': '  ' + text + '\n'})
    wait_for(lambda: prompts)
    assert text in prompts[0]


def test_attempts_spend_one_budget(service, monkeypatch):
    chat = service.home_chat
    clock, budgets = [0.0], []
    def fail(**kwargs):
        budgets.append(kwargs['timeout'])
        clock[0] += 15
        raise TimeoutError()
    monkeypatch.setattr(hc, 'time', ModuleClock(lambda: clock[0]))
    monkeypatch.setattr(hc.host_mod, 'aux_client', lambda: (fail, str))
    monkeypatch.setattr(chat, '_call', None)
    monkeypatch.setattr(chat, 'route', lambda: {'provider': 'azure', 'model': 'pencil', 'source': 'chosen'})
    monkeypatch.setattr(chat, '_config', lambda: {'model': {'provider': 'azure', 'default': 'paper'}})
    with pytest.raises(TimeoutError):
        chat._model_call([])
    assert budgets == [30, 15]


def test_inner_timeout_is_not_poll_timeout():
    async def expire():
        raise TimeoutError('inner deadline')
    async def exercise():
        loop = asyncio.get_running_loop()
        finished = threading.Event()
        errors = []
        def wait():
            try:
                calls.on_loop(expire(), loop)
            except Exception as exc:
                errors.append(exc)
            finally:
                finished.set()
        threading.Thread(target=wait, daemon=True).start()
        assert await asyncio.to_thread(finished.wait, 2)
        assert isinstance(errors[0], TimeoutError) and str(errors[0]) == 'inner deadline'
    asyncio.run(exercise())
