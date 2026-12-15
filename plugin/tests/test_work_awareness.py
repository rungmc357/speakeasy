"""Home admission through HTTP; compare job identities, not task counts."""
import pytest

from fakes import wait_for
from speakeasy import awareness as A
from test_home_chat import coordinator, post


@pytest.fixture(autouse=True)
def settle(server, service, hermes):
    yield
    for run in list(hermes.runs.values()):
        run['status'] = 'completed'
        run['done'].set()
    if hermes.runs:
        wait_for(lambda: not service.text_worker().dispatch_tasks)


def send(server, service, words, cid):
    coordinator(service, {'tool': 'start_job', 'text': '', 'args': {
        'request': words, 'more_jobs': [], 'reply': 'I’ll check the details.'}})
    status, body = post(server, {'text': words, 'client_id': cid})
    assert status == 200, body
    wait_for(lambda: (service.store.work(body['run_id']) or {}).get('status') == 'running')
    return body


def job(service, body):
    return service.store.work(body['run_id'])['job']['id']


def test_reversible_join(server, service, hermes):
    hermes.hold = True
    a = send(server, service, 'Audit cache expiry in repo demo/orchid', 'orchid1')
    b = send(server, service, 'Test cache expiry in repo demo/orchid', 'orchid2')
    assert job(service, a) == job(service, b)
    assert A.UNDO in b['reply']['text']
    assert 'Also running now' not in str(hermes.calls[0]['input'])
    prompt = str(hermes.calls[1]['input'])
    assert all(x in prompt for x in ('Also running now', 'read-only', 'demo/orchid', 'profile', 'title', 'touching'))
    undo = {'text': A.UNDO, 'client_id': 'separate1'}
    assert 'separate job' in post(server, undo)[1]['reply']['text']
    assert job(service, a) != job(service, b)
    assert post(server, undo)[1]['replayed']
    assert len(hermes.calls) == 2 and not hermes.steers


def test_three_distinct_jobs_and_other_target(server, service, hermes):
    hermes.hold = True
    asks = ['Audit cache expiry in ~/lab/red', 'Audit image scaling in ~/lab/red',
            'Draft the train timetable', 'Audit cache expiry in ~/lab/blue', 'Review the train timetable']
    results = [send(server, service, ask, 'ask_' + str(i)) for i, ask in enumerate(asks)]
    assert len({job(service, b) for b in results}) == len(asks)
    assert not hermes.steers


def test_other_profile_is_invisible(server, service, hermes):
    hermes.hold = True
    words = 'Check index rebuild in ~/lab/green'
    a = send(server, service, words, 'green1')
    store = service.store
    key = store.key_for_run(a['run_id'])
    assert A.match(store, None, words) == key
    store.set_agent('session:' + store.session_for(key), 'other')
    assert A.match(store, None, words) is None
    assert not A.context(store, 'new', 'new', 'new', 'default')
    assert A.match(store, 'other', words) == key
    store.set_agent('key:' + key, 'restricted')
    assert A.match(store, 'other', words) is None
    assert A.match(store, 'restricted', words) == key


@pytest.mark.parametrize('words', ['Review the timetable', 'Audit ~/lab/red and ~/lab/blue',
                                    'Check the repo', 'Compare 12/24 travel prices', 'Check /tmp'])
def test_insufficient_evidence(words):
    assert A.scope(words) is None
