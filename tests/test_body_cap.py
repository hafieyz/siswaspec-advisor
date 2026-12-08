"""POST /agent body size cap (site audit, 2026-12-08).

Before this, /agent read and parsed a body of any size before any check ran.
The cap sits above the largest body the site can send: it keeps at most 80
chat items of at most 4,000 characters each (advisor.js MAX_ITEMS and save()),
about 330 KB of JSON.
"""
from conftest import FakeModel, events, make_client, run_input, text

HEADERS = {'X-Forwarded-For': '203.0.113.9', 'Accept': 'text/event-stream'}


def longest_site_thread():
    msgs = []
    for i in range(80):
        role = 'user' if i % 2 == 0 else 'assistant'
        # Malay with some multi-byte characters, as a real thread would have.
        msgs.append({'role': role, 'content': ('Laptop bajet RM3,000 untuk kejuruteraan é ' * 100)[:4000]})
    msgs[-1] = {'role': 'user', 'content': 'Yang mana paling sesuai?'}
    return run_input(*msgs)


def test_largest_body_the_site_sends_is_accepted():
    model = FakeModel([text('Ini pilihan saya.')])
    client, _ = make_client(model)
    resp = client.post('/agent', json=longest_site_thread(), headers=HEADERS)
    assert resp.status_code == 200
    assert events(resp)[-1]['type'] == 'RUN_FINISHED'


def test_oversized_body_is_413_without_calling_the_model():
    model = FakeModel([])
    client, limits = make_client(model, max_agent_body_bytes=10_000)
    body = run_input('x' * 20_000)
    resp = client.post('/agent', json=body, headers=HEADERS)
    assert resp.status_code == 413
    assert resp.json() == {'error': 'too_large'}
    assert model.received == []
    # Not counted against the visitor's daily messages either.
    assert limits.take_message('anything', 1)


def test_oversized_body_without_content_length_is_413():
    """A chunked upload has no Content-Length; the cap counts bytes as they arrive."""
    model = FakeModel([])
    client, _ = make_client(model, max_agent_body_bytes=10_000)

    def chunks():
        yield b'{"threadId":"t","runId":"r","state":{},"tools":[],"context":[],"messages":[{"id":"m0","role":"user","content":"'
        for _ in range(50):
            yield b'x' * 1000
        yield b'"}]}'

    resp = client.post('/agent', content=chunks(), headers={**HEADERS, 'Content-Type': 'application/json'})
    assert resp.status_code == 413
    assert model.received == []


def test_lying_content_length_cannot_slip_past_the_cap():
    model = FakeModel([])
    client, _ = make_client(model, max_agent_body_bytes=10_000)
    import json
    raw = json.dumps(run_input('x' * 20_000)).encode()

    def body():
        yield raw

    resp = client.post('/agent', content=body(),
                       headers={**HEADERS, 'Content-Type': 'application/json', 'Content-Length': '100'})
    assert resp.status_code in (400, 413)
    assert model.received == []


def test_default_cap_is_one_mebibyte():
    from advisor.config import load_settings
    assert load_settings().max_agent_body_bytes == 1_048_576


def test_413_carries_cors_headers_so_the_site_can_read_it():
    model = FakeModel([])
    client, _ = make_client(model, max_agent_body_bytes=10_000)
    resp = client.post('/agent', json=run_input('x' * 20_000),
                       headers={**HEADERS, 'Origin': 'https://siswaspecs.com'})
    assert resp.status_code == 413
    assert resp.headers.get('access-control-allow-origin') == 'https://siswaspecs.com'
