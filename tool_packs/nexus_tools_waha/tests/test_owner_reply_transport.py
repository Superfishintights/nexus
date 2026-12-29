"""Exercise owner-only transport and redirects without opening sockets."""
import copy
from email.message import Message
from io import BytesIO
import json
from pathlib import Path
import sys
import time
from urllib.parse import unquote, urlsplit
from urllib.response import addinfourl

import pytest

PACK = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PACK))
sys.path.insert(0, str(PACK.parents[1]))
from nexus_tools_waha import api, client, owner_replies

OWNER = '447700900123@c.us'
BOT = '447700900456@c.us'
LID = '123456789@lid'
ORIGIN = 'false_' + LID + '_ABC123'
OUTGOING = 'true_' + LID + '_DEF456'


class Response:
    status = 200
    headers = {'Content-Type': 'application/json'}
    def __init__(self, payload): self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *args): pass
    def read(self): return json.dumps(self.payload).encode()


@pytest.fixture
def wire(tmp_path, monkeypatch):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    state = {'calls': [], 'owner': OWNER, 'bot': BOT, 'status': 'WORKING',
             'mapping': {'lid': LID, 'pn': OWNER}, 'outgoing': OUTGOING,
             'origin': {'id': ORIGIN, 'from': LID, 'to': BOT, 'fromMe': False,
                        'body': 'Please check my project', 'hasMedia': False, 'timestamp': time.time()}}
    secret = tmp_path / 'route.key'
    secret.write_text('fake-route-key')
    route = tmp_path / 'route.json'
    route.write_text(json.dumps({'notify_team': {'api_key_file': str(secret), 'base_url': 'http://sender.test',
                                             'backend_session': 'default', 'expected_me_id': BOT, 'read_only': True}}))
    config = tmp_path / 'owner.json'
    config.write_text(json.dumps({'owner_chat_id': OWNER, 'expected_me_id': BOT, 'ledger_path': str(tmp_path / 'receipts.sqlite')}))
    for key, value in {'WAHA_URL': 'http://primary.test', 'WAHA_API_KEY': 'fake-primary-key',
                       'WAHA_SESSION_CREDENTIALS_FILE': str(route), 'WAHA_OWNER_REPLY_ENABLED': 'true',
                       'WAHA_OWNER_REPLY_CONFIG_FILE': str(config)}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(client, '_session_clients', {})

    def open_request(self, request):
        url = urlsplit(request.full_url)
        path = unquote(url.path)
        method = request.get_method()
        body = json.loads(request.data) if request.data else None
        state['calls'].append((url.hostname, method, path, body))
        if path.endswith('/me'):
            return Response({'id': state['owner'] if url.hostname == 'primary.test' else state['bot']})
        assert url.hostname == 'sender.test'
        if path == '/api/sessions/default':
            return Response({'name': 'default', 'me': {'id': state['bot']}, 'status': state['status']})
        if path.startswith('/api/default/lids/'):
            return Response(state['mapping'])
        if '/messages/' in path:
            return Response(copy.deepcopy(state['origin']))
        if path == '/api/sendText' and method == 'POST':
            return Response({'id': state['outgoing']})
        raise AssertionError('Unexpected network request')
    monkeypatch.setattr(client._OwnerReplyReadClient, '_open', open_request)
    monkeypatch.setattr(client._OwnerReplyPrimaryClient, '_open', open_request)
    return state


def send(request='reply-1'):
    return owner_replies.send_owner_reply(ORIGIN, 'A scoped reply', request, session='notify_team')


def posts(state):
    return [row for row in state['calls'] if row[1] == 'POST']


def test_exact_owner_origin_payload_and_lid_receipt(wire):
    result = send()
    assert result['status'] == 'submitted' and result['message_id'] == OUTGOING
    assert posts(wire) == [('sender.test', 'POST', '/api/sendText',
                            {'session': 'default', 'chatId': OWNER, 'text': 'A scoped reply',
                             'reply_to': ORIGIN, 'linkPreview': False})]
    assert send()['duplicate'] is True
    assert len(posts(wire)) == 1
    assert owner_replies.get_owner_reply_receipt('reply-1', session='notify_team')['status'] == 'submitted'
    assert client.get_client('notify_team').read_only is True
    with pytest.raises(ValueError, match='read-only'):
        api.send_text(OWNER, 'generic path still refused', session='notify_team')
    assert len(posts(wire)) == 1


@pytest.mark.parametrize('field,value', [
    ('fromMe', True), ('fromMe', 0), ('from', '447700900999@c.us'), ('to', OWNER),
    ('id', ORIGIN.replace('ABC123', 'OTHER')), ('id', ORIGIN.replace('false_', 'true_')),
    ('body', '!help tomorrow'), ('body', '  !StaTus recent'), ('body', ''),
    ('timestamp', 1), ('timestamp', True), ('timestamp', float('nan')),
    ('timestamp', time.time() + 3600), ('author', '447700900999@c.us'),
    ('participant', '12345@g.us'), ('hasMedia', True),
])
def test_wrong_or_stale_origin_never_posts(wire, field, value):
    wire['origin'][field] = value
    with pytest.raises(ValueError): send()
    assert posts(wire) == []
    assert owner_replies.get_owner_reply_receipt('reply-1', session='notify_team')['status'] == 'not_found'


@pytest.mark.parametrize('field,value', [('owner', BOT), ('bot', OWNER), ('status', 'FAILED'),
                                        ('mapping', {'lid': LID, 'pn': BOT}),
                                        ('mapping', {'lid': '987654321@lid', 'pn': OWNER})])
def test_wrong_account_or_alias_never_posts(wire, field, value):
    wire[field] = value
    with pytest.raises((ValueError, RuntimeError)): send()
    assert posts(wire) == []


@pytest.mark.parametrize('value', ['false_' + LID + '_BAD', 'true_447700900999@c.us_BAD', None, {'bad': 'value'}])
def test_bad_outgoing_receipt_is_uncertain_and_not_retried(wire, value):
    wire['outgoing'] = value
    result = send()
    assert result['status'] == 'uncertain' and result['message_id'] is None
    assert send()['status'] == 'uncertain'
    assert len(posts(wire)) == 1


def test_serialized_id_objects_are_supported(wire):
    wire['origin']['id'] = {'_serialized': ORIGIN}
    wire['outgoing'] = {'_serialized': OUTGOING}
    assert send()['status'] == 'submitted'


def test_disabled_gate_reads_no_credentials_files_or_network(monkeypatch):
    monkeypatch.setenv("WAHA_OWNER_SENDER_SESSION", "notify_team")
    monkeypatch.setenv('WAHA_OWNER_REPLY_ENABLED', 'false')
    monkeypatch.setenv('WAHA_OWNER_REPLY_CONFIG_FILE', '/must-not-read')
    monkeypatch.setattr(client, 'get_client', lambda *args: pytest.fail('Credentials must not be read'))
    assert send()['status'] == 'disabled'


@pytest.mark.parametrize("client_type", [client._OwnerReplyPrimaryClient, client._OwnerReplyReadClient])
def test_redirect_is_not_followed_even_for_guard_read(client_type, monkeypatch):
    seen = []

    def redirect(self, request):
        seen.append(request.full_url)
        headers = Message()
        headers["Location"] = "http://other.test/redirect"
        response = addinfourl(BytesIO(b""), headers, request.full_url, code=302)
        response.msg = "Found"
        return response

    monkeypatch.setattr(client.urllib.request.HTTPHandler, "http_open", redirect)
    route = {}
    if client_type is client._OwnerReplyReadClient:
        route = dict(logical_session="notify_team", backend_session="default",
                     expected_me_id=BOT, read_only=True)
    connection = client_type(base_url="http://example.test", api_key="fixture", **route)
    with pytest.raises(client.WahaAPIError) as error:
        connection.get("/health")
    assert error.value.status == 302
    assert seen == ["http://example.test/health"]
