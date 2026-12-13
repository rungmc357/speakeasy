"""Offline dispatch and transport faults; no provider accounts required."""
import asyncio
import json
import time

from fakes import wait_for
from speakeasy import codex_transport, home_chat
from speakeasy.calls import BackendRun
from speakeasy.prompt import builder
from test_home_chat import coordinator, post
from test_grok_voice import grok_server, grok_service, start_call, worker_of, xai
from test_standby_wake import live, open_call, payloads, say


def test_clock_date_and_decimal_skip_jobs_and_models(server, service, hermes, monkeypatch):
    chat = service.home_chat
    seen = coordinator(service)
    monkeypatch.setattr(chat, 'jobs', lambda: (_ for _ in ()).throw(AssertionError('loaded jobs')))
    stamp = chat.clock()
    monkeypatch.setattr(chat, 'clock', lambda: stamp)
    for i, (text, expected) in enumerate([
        ('What time is it?', time.strftime('%-I:%M %p %Z', time.localtime(stamp))),
        ("What's today's date?", time.strftime('%A, %B %-d, %Y', time.localtime(stamp))),
        ('What is 0.1 + 0.2?', '0.3'), ('9 × 13', '117'), ('12 / 0', 'Division by zero is undefined.')]):
        request = {'text': text, 'client_id': f'c_simple_{i}'}
        status, body = post(server, request)
        assert status == 200 and body['action'] == 'none' and body['run_id'] is None
        assert body['reply']['text'] == expected
        assert body['reply']['lane']['label'] == 'Quick · worked out here' and 'part' not in body['reply']
        assert post(server, request)[1]['reply']['id'] == body['reply']['id']
    assert not seen and not hermes.calls
    for text in ('What time is it in Quito?', '2+3 and send it', '4**8', 'Calculate my taxes'):
        assert home_chat.local_answer(text, stamp) is None


def test_stable_question_uses_configured_coordinator(server, service, hermes):
    seen = coordinator(service, 'A prime has exactly two positive divisors.')
    status, result = post(server, {'text': 'What is a prime number?', 'client_id': 'c_prime'})
    assert status == 200 and result['action'] == 'none' and not hermes.calls
    assert len(seen) == 1 and result['reply']['model']['model'] == 'fast-chat-1'
    assert 'stable general knowledge' in str(seen[0])


def test_plain_question_omits_only_optional_catalog():
    def prompt(text):
        return builder.build_task_prompt(builder.Names(), 1, 'User: ' + text, typed=True)
    plain = prompt('What time is it?')
    rich = prompt('Compare hotels in the city')
    assert builder.ARTIFACTS_RULE not in plain and builder.ARTIFACTS_RULE in rich
    assert builder.CONFIRM_RULE in plain and builder.VIEWS_RULE in plain
    assert len(rich) - len(plain) > 10000


def test_codex_resume_survives_full_brief_and_unicode_seed():
    prompt = builder.build_live_instructions(builder.Names(), brief='b' * builder.MAX_BRIEF_CHARS,
        standing='s' * builder.MAX_STANDING_CHARS, resume='# Resumed call\nPending parcel update')
    newest = '葉' * 1999 + '!'
    items = codex_transport.initial_items(prompt, [{'role': 'user', 'content': [{'text': newest}]}])
    assert sum(len(i['text'].encode()) for i in items) <= codex_transport.INITIAL_ITEMS_MAX_BYTES
    assert items[-1] == {'role': 'user', 'text': newest}
    assert all(s in items[0]['text'] for s in ('# Who you are', 'Pending parcel update', 's' * 4000))


def handoff(rid, call):
    return {'type': 'response.function_call_arguments.done', 'response_id': rid, 'call_id': call,
            'name': 'handoff', 'arguments': json.dumps({'request': 'Look up a parcel'})}


def test_reader_drains_and_matches_only_current_input(grok_server, grok_service, xai, hermes):
    worker = worker_of(grok_service, start_call(grok_server))
    wait_for(lambda: xai.of('session.update'))
    xai.send({'type': 'input_audio_buffer.speech_started', 'item_id': 'a'})
    xai.send({'type': 'input_audio_buffer.speech_stopped', 'item_id': 'a'})
    xai.send(handoff('r1', 'tool1'))
    wait_for(lambda: worker.pending_tools, 1)
    for item, words in [('stale', 'Wrong words'), ('a', 'Check the parcel locker for a blue box')]:
        xai.send({'type': 'conversation.item.input_audio_transcription.completed', 'item_id': item, 'transcript': words})
    wait_for(lambda: worker.turns() and not worker.pending_tools, 1)
    assert worker.turns()[0]['text'] == 'Check the parcel locker for a blue box'
    wait_for(lambda: hermes.calls, 5)
    assert len(hermes.calls) == 1


def test_interruption_cancels_waiter_and_late_tool(grok_server, grok_service, xai, hermes):
    worker = worker_of(grok_service, start_call(grok_server))
    wait_for(lambda: xai.of('session.update'))
    xai.send({'type': 'input_audio_buffer.speech_stopped', 'item_id': 'a'})
    xai.send({'type': 'response.created', 'response': {'id': 'old'}})
    xai.send(handoff('old', 'one'))
    wait_for(lambda: worker.pending_tools, 1)
    xai.send({'type': 'input_audio_buffer.speech_started', 'item_id': 'b'})
    xai.send(handoff('old', 'two'))
    xai.send({'type': 'conversation.item.input_audio_transcription.completed', 'item_id': 'b', 'transcript': 'Never mind'})
    xai.send({'type': 'response.created', 'response': {'id': 'new'}})
    xai.send({'type': 'response.done', 'response': {'id': 'old'}})
    wait_for(lambda: worker.response_id == 'new' and not worker.pending_tools, 1)
    assert not hermes.calls and 'two' not in worker.handoffs
    assert worker.turns()[0]['text'] == 'Never mind'


def test_failed_wake_is_retained_then_drained_once(server, service, payloads, monkeypatch):
    first, old = live(server, service)
    old.feed({'type': 'session.paused'})
    for i in range(6):
        say(old, f'Item {i}: ' + 'blue ' * 99 + 'boxes')
    new = service.interaction(open_call(server, 'req_retry', first.interaction_id)['interaction_id'])
    worker = service.workers[-1]
    sent = []
    async def transport(kind, text):
        sent.append(text)
        await asyncio.sleep(0)
        return len(sent) > 1
    monkeypatch.setattr(worker, 'send_typed_note', transport)
    async def exercise():
        await worker.say_wake_lines()
        assert len(new.wake_say) == 6
        await asyncio.gather(worker.say_wake_lines(), worker.say_wake_lines())
    asyncio.run_coroutine_threadsafe(exercise(), worker.loop).result(5)
    assert not new.wake_say and sent[0] == sent[1]
    assert all(len(s) <= 2000 for s in sent)
    assert ''.join(sent[1:]) == '\n'.join(f'Item {i}: ' + 'blue ' * 99 + 'boxes' for i in range(6))
    observed = []
    async def observe(run, event):
        observed.append((asyncio.get_running_loop(), event))
    monkeypatch.setattr(worker, 'handle_hermes_event', observe)
    event = {'event': 'run.completed'}
    asyncio.run(old.handle_hermes_event(object(), event))
    assert observed == [(worker.loop, event)]


def test_wake_filters_each_line_before_holding_or_attaching(server, service, payloads, monkeypatch):
    first, old = live(server, service)
    old.feed({'type': 'session.paused'})
    say(old, 'First result')
    say(old, 'x' * 500)
    original = service._start_worker
    def attach(call, provider, transport):
        asyncio.run(old.append('session.commentary.append', None, 'y' * 500))
        return original(call, provider, transport)
    monkeypatch.setattr(service, '_start_worker', attach)
    new = service.interaction(open_call(server, 'req_filter', first.interaction_id)['interaction_id'])
    notice = 'Please review the details in the app.'
    assert new.wake_say == ['First result', notice, notice]
    new.worker.feed({'type': 'session.started'})
    wait_for(lambda: not new.wake_say, 5)
    assert [c for k, d, c in new.worker.sent if k == 'session.commentary.append'] == [
        '\n'.join(['First result', notice, notice])]


def test_result_during_adoption_reaches_new_socket_without_old_id(server, service, payloads, monkeypatch):
    first, old = live(server, service)
    first.runs['dl_original'] = BackendRun('dl_original', 1, 'idem_original', 'run_original', status='running')
    old.feed({'type': 'session.paused'})
    say(old, 'First result')
    original = service._start_worker
    def attach(call, provider, transport):
        asyncio.run(old.append('session.commentary.append', 'dl_original', 'During attach'))
        return original(call, provider, transport)
    monkeypatch.setattr(service, '_start_worker', attach)
    new = service.interaction(open_call(server, 'req_gap', first.interaction_id)['interaction_id'])
    assert new.wake_say == ['First result', 'During attach']
    new.worker.feed({'type': 'session.started'})
    wait_for(lambda: not new.wake_say, 5)
    say(new.worker, 'Later result', 'dl_original')
    assert [(d, c) for k, d, c in new.worker.sent if k == 'session.commentary.append'] == [
        (None, 'First result\nDuring attach'), (None, 'Later result')]
