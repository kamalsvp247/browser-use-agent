from unittest.mock import AsyncMock, Mock, patch

from starlette.testclient import TestClient

from docker import railway_service as service


def test_railway_service(monkeypatch):
	client = TestClient(service.app)
	monkeypatch.delenv('BROWSER_SERVICE_TOKEN', raising=False)
	assert client.get('/').json() == {
		'service': 'browser-use',
		'health': '/health',
		'task_endpoint': 'POST /run',
		'live_endpoint': 'WebSocket /live',
		'live_ui': '/live-ui',
	}
	assert client.get('/browser-user').json() == client.get('/').json()
	assert 'QIWA_PREVIEW_TOKEN' in client.get('/live-ui').text
	assert client.get('/health').json() == {'ok': True}
	assert client.post('/run').status_code == 503
	monkeypatch.setenv('BROWSER_SERVICE_TOKEN', 'test-token')
	assert client.post('/run').status_code == 401
	client.headers['Authorization'] = 'Bearer test-token'
	monkeypatch.delenv('BROWSER_USE_API_KEY', raising=False)
	assert client.post('/run').status_code == 503
	monkeypatch.setenv('BROWSER_USE_API_KEY', 'mock')
	assert client.post('/run', json={'task': ' '}).status_code == 400
	assert client.post('/run', content=b'x' * 65537).status_code == 413
	result = Mock(status='completed')
	result.final_result.return_value = 'hello'
	agent = Mock()
	agent.return_value.run = AsyncMock(return_value=result)
	monkeypatch.setattr(service, 'Agent', agent)
	response = client.post('/run', json={'task': 'Say hello'})
	assert response.json() == {'status': 'completed', 'result': 'hello'}
	assert agent.call_args.args == ('Say hello',)


def test_private_preview(monkeypatch):
	client = TestClient(service.app)
	monkeypatch.setenv('QIWA_PREVIEW_TOKEN', 'preview-test')
	assert client.post('/qiwa/login').status_code == 401
	client.headers['Authorization'] = 'Bearer preview-test'
	assert client.post('/qiwa/other').status_code == 400
	assert client.post('/run').status_code in (401, 503)
	process = Mock(returncode=0)
	process.communicate = AsyncMock(return_value=(b'{"status":"verification"}', None))
	spawn = AsyncMock(return_value=process)
	monkeypatch.setattr(service.asyncio, 'create_subprocess_exec', spawn)
	assert client.post('/qiwa/login').json() == {'status': 'verification'}
	assert spawn.call_args.args[-1] == 'login'
	assert 'QIWA_PREVIEW_TOKEN' not in spawn.call_args.kwargs['env']


def test_live_browser_uses_remote_cdp_url_when_configured(monkeypatch):
	from docker.live import live_browser

	cdp_url = 'wss://browser.example.test/connect?apiKey=secret'
	monkeypatch.setenv('REMOTE_BROWSER_CDP_URL', cdp_url)
	with patch('docker.live.Browser') as browser:
		assert live_browser('https://example.test') is browser.return_value
	browser.assert_called_once_with(cdp_url=cdp_url, allowed_domains=['https://example.test'])


def test_live_browser_defaults_to_local_chromium(monkeypatch):
	from docker.live import live_browser

	monkeypatch.delenv('REMOTE_BROWSER_CDP_URL', raising=False)
	with patch('docker.live.Browser') as browser:
		assert live_browser('https://example.test') is browser.return_value
	browser.assert_called_once_with('chromium', headless=True, allowed_domains=['https://example.test'])


def test_live_passes_remote_cdp_url_only_to_browser_worker(monkeypatch):
	class Input:
		def write(self, data):
			pass

		async def drain(self):
			pass

		def close(self):
			pass

	class Output:
		async def readline(self):
			return b'{"image":"","status":"manual"}\n'

	process = Mock(returncode=0, stdin=Input(), stdout=Output())
	process.wait = AsyncMock(return_value=0)
	spawn = AsyncMock(return_value=process)
	remote_url = 'wss://browser.example.test/connect?apiKey=secret'
	monkeypatch.setenv('QIWA_PREVIEW_TOKEN', 'preview-test')
	monkeypatch.setenv('REMOTE_BROWSER_CDP_URL', remote_url)
	monkeypatch.setattr(service, 'live_count', 0)
	monkeypatch.setattr(service.asyncio, 'create_subprocess_exec', spawn)

	with TestClient(service.app) as client:
		with client.websocket_connect('/live', headers={'Authorization': 'Bearer preview-test'}) as ws:
			ws.send_json([])
			assert ws.receive_json()['status'] == 'manual'

	child_env = spawn.call_args.kwargs['env']
	assert child_env['REMOTE_BROWSER_CDP_URL'] == remote_url
	assert 'QIWA_PREVIEW_TOKEN' not in child_env
	assert 'BROWSER_USE_API_KEY' not in child_env


def test_live_requires_private_bearer(monkeypatch):
	monkeypatch.setenv('QIWA_PREVIEW_TOKEN', 'private-test')
	with TestClient(service.app) as client:
		with client.websocket_connect('/live') as ws:
			ws.send_json({'ticket': 'invalid'})
			assert ws.receive()['code'] == 1008
		monkeypatch.setattr(service, 'live_count', 2)
		with client.websocket_connect('/live', headers={'Authorization': 'Bearer private-test'}) as ws:
			assert ws.receive()['code'] == 1013


def test_live_ui_uses_single_use_ticket(monkeypatch):
	class Input:
		def write(self, data):
			pass

		async def drain(self):
			pass

		def close(self):
			pass

	class Output:
		async def readline(self):
			return b'{"image":"","status":"manual"}\n'

	process = Mock(returncode=0, stdin=Input(), stdout=Output())
	process.wait = AsyncMock(return_value=0)
	spawn = AsyncMock(return_value=process)
	monkeypatch.setenv('QIWA_PREVIEW_TOKEN', 'preview-test')
	monkeypatch.setattr(service, 'live_count', 0)
	service.live_tickets.clear()
	monkeypatch.setenv('BROWSER_USE_API_KEY', 'mock')
	create = Mock(return_value=Mock(id='owned', cdp_url='https://session.test'))
	stop = Mock(return_value=True)
	monkeypatch.setattr(service, 'create_cloud', create)
	monkeypatch.setattr(service, 'stop_cloud', stop)
	monkeypatch.setattr(service.asyncio, 'create_subprocess_exec', spawn)

	with TestClient(service.app) as client:
		assert client.post('/live/session').status_code == 401
		response = client.post('/live/session', headers={'Authorization': 'Bearer preview-test'})
		assert response.headers['cache-control'] == 'no-store'
		ticket = response.json()['ticket']
		with client.websocket_connect('/live') as ws:
			ws.send_json({'ticket': ticket})
			ws.send_json([])
			assert ws.receive_json()['status'] == 'manual'
			ws.send_json(None)
			assert ws.receive()['reason'] == 'stopped'
		with client.websocket_connect('/live') as ws:
			ws.send_json({'ticket': ticket})
			assert ws.receive()['code'] == 1008
	create.assert_called_once_with()
	stop.assert_called_once_with('owned')
	env = spawn.call_args.kwargs['env']
	assert env['REMOTE_BROWSER_CDP_URL'] == 'https://session.test'
	assert 'BROWSER_USE_API_KEY' not in env
	assert spawn.await_count == 1


async def test_managed_live_stops_on_failure(monkeypatch):
	import pytest

	monkeypatch.setenv('BROWSER_USE_API_KEY', 'mock')
	monkeypatch.setattr(service, 'create_cloud', Mock(return_value=Mock(id='owned', cdp_url='https://session.test')))
	monkeypatch.setattr(service, 'stream_live', AsyncMock(side_effect=OSError))
	stop = Mock(return_value=True)
	monkeypatch.setattr(service, 'stop_cloud', stop)
	with pytest.raises(OSError):
		await service.managed_live(AsyncMock())
	stop.assert_called_once_with('owned')


async def test_managed_live_missing_key(monkeypatch):
	monkeypatch.delenv('BROWSER_USE_API_KEY', raising=False)
	ws = AsyncMock()
	with patch.object(service, 'create_cloud') as create:
		await service.managed_live(ws)
	create.assert_not_called()
	ws.close.assert_awaited_once_with(code=1011, reason='missing key')


async def test_managed_live_missing_url_stop_failure(monkeypatch):
	monkeypatch.setenv('BROWSER_USE_API_KEY', 'mock')
	ws = AsyncMock()
	with (
		patch.object(service, 'create_cloud', return_value=Mock(id='owned', cdp_url=None)),
		patch.object(service, 'stop_cloud', side_effect=TimeoutError) as stop,
		patch.object(service, 'stream_live') as stream,
	):
		await service.managed_live(ws)
	stream.assert_not_called()
	stop.assert_called_once_with('owned')
	ws.close.assert_awaited_once_with(code=1011, reason='stop failed')
