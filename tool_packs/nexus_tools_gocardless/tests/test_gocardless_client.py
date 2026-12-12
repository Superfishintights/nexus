"""Focused authentication and transport regression tests, no bank writes."""
from io import BytesIO
import json
import sys
from pathlib import Path
from urllib.error import HTTPError
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from nexus_tools_gocardless.client import GoCardlessClient, GoCardlessError, path_id


def response(value):
    handle = BytesIO(json.dumps(value).encode())
    handle.__enter__ = lambda: handle
    return handle


def client():
    c = GoCardlessClient('private-id', 'private-key')
    c._opener = Mock()
    return c


def tokens():
    return {'access': 'access-value', 'refresh': 'refresh-value', 'access_expires': 86400, 'refresh_expires': 2592000}


def test_authentication_is_internal_cached_and_token_free():
    c = client()
    c._opener.open.side_effect = [response(tokens()), response([{'id': 'bank'}]), response([])]
    assert c.request('GET', 'institutions/', params={'country': 'GB', 'account_selection_supported': False}) == [{'id': 'bank'}]
    c.request('GET', 'institutions/')
    calls = c._opener.open.call_args_list
    assert len(calls) == 3
    assert json.loads(calls[0].args[0].data) == {'secret_id': 'private-id', 'secret_key': 'private-key'}
    req = calls[1].args[0]
    assert req.full_url.endswith('institutions/?country=GB&account_selection_supported=false')
    assert req.get_header('Authorization') == 'Bearer access-value'
    status = c.authenticate()
    assert status['authenticated'] is True
    assert set(status) == {'authenticated', 'access_expires_in', 'refresh_expires_in'}
    assert all(v not in json.dumps(status) for v in ('access-value', 'refresh-value', 'private-key'))


def test_refresh_and_expired_refresh_fallback():
    c = client()
    c._opener.open.side_effect = [response(tokens()), response({'access':'new-access','access_expires':86400})]
    c.authenticate()
    c.authenticate(refresh=True)
    req = c._opener.open.call_args.args[0]
    assert req.full_url.endswith('/token/refresh/')
    assert json.loads(req.data) == {'refresh': 'refresh-value'}
    c._opener.open.side_effect = [HTTPError(req.full_url,401,'bad',{},BytesIO(b'private-key')), response(tokens())]
    assert c.authenticate(refresh=True)['authenticated']


def test_auth_errors_never_echo_credentials():
    c = client()
    c._opener.open.side_effect = HTTPError('https://example.invalid',401,'bad',{},BytesIO(b'private-key raw-new-token'))
    with pytest.raises(GoCardlessError) as err:
        c.authenticate()
    assert 'private-key' not in str(err.value)
    assert 'raw-new-token' not in str(err.value)
    assert err.value.status == 401


def test_read_401_retries_once_but_consent_write_never_retries():
    c = client()
    err = lambda: HTTPError('https://example.invalid',401,'bad',{},BytesIO(b'consent expired'))
    c._opener.open.side_effect = [response(tokens()), err(), response({'access':'new','access_expires':86400}), err()]
    with pytest.raises(GoCardlessError,match='consent expired'):
        c.request('GET','accounts/account/balances/')
    assert c._opener.open.call_count == 4
    c._opener.open.reset_mock()
    c._opener.open.side_effect = err()
    with pytest.raises(GoCardlessError):
        c.request('POST','requisitions/',body={'institution_id':'bank','redirect':None})
    assert c._opener.open.call_count == 1


@pytest.mark.parametrize('bad',['', '..','../accounts','a/b','a?b','a%b','a\\b','a\nb'])
def test_path_injection_rejected(bad):
    with pytest.raises(ValueError):
        path_id(bad)


def test_redaction_and_redirect_refusal():
    c = client()
    c._opener.open.side_effect = [response(tokens()),HTTPError('https://example.invalid',400,'bad',{},BytesIO(b'private-key access-value refresh-value'))]
    with pytest.raises(GoCardlessError) as err:
        c.request('GET','institutions/')
    assert not any(v in str(err.value) for v in ('private-key','access-value','refresh-value'))
    from nexus_tools_gocardless.client import _NoRedirect
    assert _NoRedirect().redirect_request(None,None,302,'',{},'https://elsewhere.invalid') is None


def test_fresh_worker_reuses_private_cache_without_auth_request(tmp_path):
    cache = tmp_path/'private'/'tokens.json'
    c = GoCardlessClient('private-id','private-key',cache_file=str(cache))
    c._opener = Mock()
    c._opener.open.side_effect = [response(tokens())]
    c.authenticate()
    assert cache.stat().st_mode & 0o777 == 0o600
    assert cache.parent.stat().st_mode & 0o777 == 0o700
    fresh = GoCardlessClient('private-id','private-key',cache_file=str(cache))
    fresh._opener = Mock()
    assert fresh.authenticate()['authenticated']
    fresh._opener.open.assert_not_called()
    fresh._opener.open.return_value = response([])
    assert fresh.request('GET','institutions/') == []
    assert fresh._opener.open.call_count == 1
    # A different credential pair cannot reuse the old tokens.
    other = GoCardlessClient('other-id','other-key',cache_file=str(cache))
    other._opener = Mock()
    other._opener.open.return_value = response(tokens())
    other.authenticate()
    assert other._opener.open.call_args.args[0].full_url.endswith('token/new/')


def test_cache_refresh_persists_and_world_readable_cache_is_rejected(tmp_path):
    cache = tmp_path/'private'/'tokens.json'
    c = GoCardlessClient('private-id','private-key',cache_file=str(cache))
    c._opener = Mock()
    c._opener.open.side_effect = [response(tokens()),response({'access':'renewed','access_expires':86400})]
    c.authenticate()
    c.authenticate(refresh=True)
    fresh = GoCardlessClient('private-id','private-key',cache_file=str(cache))
    fresh._opener = Mock()
    fresh.authenticate()
    assert fresh._access == 'renewed'
    fresh._opener.open.assert_not_called()
    cache.chmod(0o644)
    with pytest.raises(GoCardlessError,match='0600'):
        fresh.authenticate()
