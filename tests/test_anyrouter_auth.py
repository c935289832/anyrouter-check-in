from unittest.mock import AsyncMock

import httpx
import pytest
from playwright.async_api import Page

import checkin
from utils.browser import BrowserLoginResult, is_logged_in
from utils.config import AccountConfig, AppConfig


@pytest.mark.asyncio
@pytest.mark.parametrize('path', ['/console', '/dashboard/overview', '/profile'])
async def test_current_and_legacy_console_routes(path):
	page = AsyncMock(spec=Page)
	page.url = f'https://example.com{path}'
	assert await is_logged_in(page)
	page.url = f'https://example.com/sign-in?redirect={path}'
	assert not await is_logged_in(page)


@pytest.mark.asyncio
@pytest.mark.parametrize(
	'scenario,expected,post_count',
	[
		('new', True, 1),
		('already', True, 0),
		('disabled', False, 0),
		('unauthorized', False, 0),
		('rejected', False, 1),
		('unconfirmed', False, 1),
		('html', False, 0),
	],
)
async def test_anyrouter_auth_and_checkin_state_transitions(monkeypatch, capsys, scenario, expected, post_count):
	monkeypatch.delenv('PROVIDERS', raising=False)
	requests = []
	checked_in = scenario == 'already'
	login_result = BrowserLoginResult(
		cookies={'session': 'fixture-cookie'}, api_user='123', access_token='fixture-access'
	)
	monkeypatch.setattr(checkin, 'login_with_credentials', AsyncMock(return_value=login_result))

	def handle(request):
		nonlocal checked_in
		requests.append(request)
		assert request.headers['Authorization'] == 'Bearer fixture-access'
		if request.url.path == '/api/user/self':
			return httpx.Response(200, json={'success': True, 'data': {'id': 123, 'quota': 500000, 'used_quota': 0}})
		assert request.url.path == '/api/user/checkin'
		if request.method == 'POST':
			checked_in = scenario not in ('rejected', 'unconfirmed')
			return httpx.Response(200, json={'success': scenario != 'rejected', 'message': 'fixture-response'})
		if scenario == 'html':
			return httpx.Response(200, text='<html>challenge</html>')
		if scenario == 'unauthorized':
			return httpx.Response(401, json={'success': False})
		return httpx.Response(
			200,
			json={
				'success': True,
				'data': {'enabled': scenario != 'disabled', 'stats': {'checked_in_today': checked_in}},
			},
		)

	client_type = httpx.Client
	monkeypatch.setattr(
		checkin.httpx, 'Client', lambda **kwargs: client_type(transport=httpx.MockTransport(handle), **kwargs)
	)
	account = AccountConfig(cookies=None, email='fixture-user', password='fixture-password')
	result = await checkin._check_in_account_once(account, 0, AppConfig.load_from_env())
	assert result[0] is expected
	assert sum(request.method == 'POST' for request in requests) == post_count
	assert 'fixture-access' not in repr(login_result)
	assert 'fixture-access' not in capsys.readouterr().out


def test_provider_override_keeps_new_anyrouter_endpoint(monkeypatch):
	monkeypatch.setenv('PROVIDERS', '{"anyrouter":{"domain":"https://example.com"}}')
	config = AppConfig.load_from_env()
	assert config.providers['anyrouter'].sign_in_path == '/api/user/checkin'
	assert config.providers['agentrouter'].sign_in_path is None


@pytest.mark.asyncio
@pytest.mark.parametrize('success', [True, False])
async def test_browser_session_is_used_and_closed(monkeypatch, success):
	page = AsyncMock(spec=Page)
	page.context = AsyncMock()
	result = BrowserLoginResult(cookies={}, access_token='fixture-access', browser_page=page)
	monkeypatch.setattr(checkin, 'login_with_credentials', AsyncMock(return_value=result))
	runner = AsyncMock(return_value=(success, None, None))
	monkeypatch.setattr(checkin, 'run_browser_check_in_requests', runner)
	account = AccountConfig(cookies=None, email='fixture-user', password='fixture-password')
	assert (await checkin._check_in_account_once(account, 0, AppConfig.load_from_env()))[0] is success
	assert runner.call_args.args[0] is page
	assert runner.call_args.args[3] == 'fixture-access'
	page.context.close.assert_awaited_once()
