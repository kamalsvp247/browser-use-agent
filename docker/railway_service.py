"""Single-tenant Railway API. Only trusted operators may submit tasks."""

import asyncio
import hmac
import json
import logging
import os
import secrets
import signal
import sys
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory

import anyio
import uvicorn
from pydantic import BaseModel, Field, ValidationError
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from browser_use import Agent, Browser

busy = asyncio.Lock()
live_tickets: dict[str, float] = {}


class Task(BaseModel):
	task: str = Field(min_length=1, max_length=8000, pattern=r'\S')


async def health(request: Request) -> JSONResponse:
	return JSONResponse({'ok': True})


async def index(request: Request) -> JSONResponse:
	return JSONResponse(
		{
			'service': 'browser-use',
			'health': '/health',
			'task_endpoint': 'POST /run',
			'live_endpoint': 'WebSocket /live',
			'live_ui': '/live-ui',
		}
	)


async def live_ui(request: Request) -> HTMLResponse:
	return HTMLResponse(
		"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Qiwa live browser</title>
<style>
body{font:16px system-ui;max-width:900px;margin:2rem auto;padding:0 1rem;color:#17202a}
input,button{font:inherit;padding:.55rem;margin:.2rem}#screen{display:block;width:100%;height:auto;border:1px solid #888;touch-action:none}
#status{font-weight:600}.controls{margin:.5rem 0}.warning{color:#7a2c00}
#screen:focus{outline:3px solid #00766c;outline-offset:3px}
#keyboard{font-weight:600;color:#00655c}
</style>
<h1>Qiwa live browser</h1>
<div id="block" role="alert" class="warning" hidden></div>
<p><a href="https://svp-international.qiwa.sa/auth/login?role=labor" target="_blank" rel="noopener noreferrer">Sign in directly on Qiwa ↗</a>
 · Opens a separate session on your device. Your login stays in that tab.</p>
<p>Connect starts a paid Browser Use Cloud session for up to 30 minutes. Disconnect to stop billing.
Complete CAPTCHA yourself. Browser Use processes this remote session.</p>
<p>Enter the QIWA_PREVIEW_TOKEN. The browser session is temporary. You control
the page; credentials are sent through this service to the browser. Never share
this page or token. Verify OTP and all booking/payment details yourself.</p>
<div class="controls">
  <input id="token" type="password" autocomplete="off" placeholder="QIWA_PREVIEW_TOKEN">
  <button id="connect">Connect</button>
  <span id="status" role="status">Disconnected</span>
</div>
<p id="keyboard">Click a field in the remote screen and type directly. Tab moves between fields. Esc releases the keyboard.</p>
<div class="controls">
  <button id="armLogin" disabled>Sign in after CAPTCHA</button>
  <button id="stopWait" disabled>Stop waiting</button>
  <p>Enter email and password first. Choose Sign in after CAPTCHA, then solve it yourself.
  When Qiwa enables Sign in, the browser clicks once. Editing text cancels the wait. Submit OTP and confirm bookings yourself.</p>
</div>
<img id="screen" tabindex="-1" draggable="false" aria-describedby="keyboard" alt="Live Qiwa browser screen">
<div class="controls">
  <input type="password" id="text" maxlength="256" autocomplete="off" placeholder="Optional text input">
  <button id="type">Send text</button>
  <button data-key="Tab">Tab</button><button data-key="Enter">Enter</button>
  <button data-key="Backspace">Backspace</button>
  <input id="choice" maxlength="120" autocomplete="off" placeholder="Exact visible option">
  <button id="select">Select option</button>
</div>
<div class="controls">
  <button id="continue">Continue safe step</button>
  <button id="otp">I submitted OTP; continue</button>
  <button id="cancel">Disconnect</button>
</div>
<p class="warning">Click the screenshot to interact. The service will not read credentials,
submit OTPs, or confirm a booking/payment for you.</p>
<script>
const $=id=>document.getElementById(id), screen=$('screen'), status=$('status');
let socket=null, busy=false, refresh, pending;
function send(events){
  if(!socket||socket.readyState!==WebSocket.OPEN||socket.stopping)return;
  clearTimeout(refresh);
  // Keep clicks and typing ordered while a screenshot is in flight.
  const queue=socket.queue;
  for(const event of events){
    const last=queue.at(-1);
    if(last?.kind==='text' && event.kind==='text' && last.text.length+event.text.length<=256)
      last.text+=event.text;
    else queue.push(event);
  }
  if(busy)return;
  busy=true;
  socket.send(JSON.stringify(queue.splice(0,8)));
}
async function connect(){
  if(socket && socket.readyState!==WebSocket.CLOSED)return;
  $('connect').disabled=true;
  pending=new AbortController();
  socket=null;
  busy=false;
  clearTimeout(refresh);
  $('block').hidden=true;
  screen.removeAttribute('src');
  status.textContent='Authenticating…';
  const token=$('token').value;
  $('token').value='';
  try{
    const response=await fetch('/live/session',{signal:pending.signal,method:'POST',headers:{Authorization:'Bearer '+token}});
    if(!response.ok)throw new Error(response.status===401?'Unauthorized token':'Session request failed: '+response.status);
    const {ticket}=await response.json();
    pending=null;
    status.textContent='Starting cloud browser…';
    socket=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/live');
    socket.queue=[];
    socket.stopping=false;
    socket.onopen=event=>{if(event.target!==socket)return;socket.send(JSON.stringify({ticket}));send([]);};
    socket.onmessage=event=>{
      if(event.target!==socket)return;
      if(socket.stopping)return;
      busy=false;
      const frame=JSON.parse(event.data);
      if(frame.status==='blocked'){
        $('block').textContent='Qiwa blocked this remote session. Contact Qiwa support'+
          (frame.support_id?' with Support ID '+frame.support_id:'')+'.';
        $('block').hidden=false;
        socket.queue.length=0;
        socket.stopping=true;
        screen.blur();
        status.textContent='Blocked';
        screen.removeAttribute('src');
        $('text').value='';
        clearTimeout(refresh);
        return;
      }
      const waiting=frame.status==='captcha';
      $('armLogin').disabled=waiting||['submitted','otp','review','booking','waiting'].includes(frame.status);
      $('stopWait').disabled=!waiting;
      status.textContent=({
        captcha:'Waiting up to 3 minutes for manual CAPTCHA verification',
        unarmed:'Cannot verify the waiting state. Please sign in manually.',
        submitted:'Sign in clicked once. Waiting for the next screen.',
        otp:'Enter and submit your OTP yourself.',
        review:'Review and confirm the booking yourself.'
      })[frame.status]||frame.status||'Connected';
      if(frame.image)screen.src='data:image/jpeg;base64,'+frame.image;
      if(socket.queue.length){send([]);return;}
      refresh=setTimeout(()=>{if(event.target===socket)send([]);},1500);
    };
    socket.onclose=event=>{
      if(event.target!==socket)return;
      clearTimeout(refresh);
      busy=false;
      socket.queue.length=0;
      screen.blur();
      $('armLogin').disabled=true;
      $('stopWait').disabled=true;
      $('connect').disabled=false;
      $('text').value='';
      screen.removeAttribute('src');
      status.textContent=event.reason==='stopped'?'Cloud session stopped':
        event.code===1008?'Session ticket expired':event.code===1013?'All sessions busy':
        event.reason==='missing key'?'Set BROWSER_USE_API_KEY on Railway':
        event.reason==='create failed'?'Cloud start failed. Check API key, credits and active sessions.':
        'Stop unconfirmed. Check Browser Use Cloud.';
    };
    socket.onerror=()=>{status.textContent='WebSocket error';};
  }catch(error){$('connect').disabled=false;status.textContent=error.message;}
}
$('connect').onclick=connect;
const editingKeys=new Set(['Tab','Backspace','Delete','ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Enter']);
screen.onkeydown=event=>{
  if(event.isComposing||event.ctrlKey||event.metaKey||event.altKey)return;
  if(event.key==='Escape'){screen.blur();return;}
  if(!screen.hasAttribute('src'))return;
  if(editingKeys.has(event.key)){
    if(event.shiftKey)return;
    event.preventDefault();
    send([{kind:'key',key:event.key}]);
  }else if(Array.from(event.key).length===1){
    event.preventDefault();
    send([{kind:'text',text:event.key}]);
  }
};
screen.onclick=event=>{
  if(!screen.naturalWidth)return;
  screen.focus({preventScroll:true});
  const r=screen.getBoundingClientRect();
  send([{kind:'click',x:Math.round((event.clientX-r.left)*screen.naturalWidth/r.width),
    y:Math.round((event.clientY-r.top)*screen.naturalHeight/r.height)}]);
};
screen.onwheel=event=>{
  event.preventDefault();
  const r=screen.getBoundingClientRect();
  send([{kind:'scroll',x:Math.round((event.clientX-r.left)*screen.naturalWidth/r.width),
    y:Math.round((event.clientY-r.top)*screen.naturalHeight/r.height),dy:Math.round(event.deltaY)}]);
};
$('type').onclick=()=>{const text=$('text').value;if(text){send([{kind:'text',text}]);$('text').value='';}};
document.querySelectorAll('[data-key]').forEach(button=>button.onclick=()=>send([{kind:'key',key:button.dataset.key}]));
$('select').onclick=()=>{const choice=$('choice').value;if(choice)send([{kind:'select',choice}]);};
$('armLogin').onclick=()=>send([{kind:'armLogin'}]);
$('stopWait').onclick=()=>send([{kind:'cancel'}]);
$('continue').onclick=()=>send([{kind:'continue'}]);
$('otp').onclick=()=>send([{kind:'afterOtp'}]);
$('cancel').onclick=()=>{
  pending?.abort();
  if(socket?.readyState===WebSocket.CONNECTING){socket.close();return;}
  if(!socket||socket.stopping||socket.readyState!==WebSocket.OPEN)return;
  clearTimeout(refresh);
  status.textContent='Stopping…';
  socket.queue.length=0;
  socket.stopping=true;
  socket.send("null");
};
window.addEventListener('pagehide',()=>socket?.close());
</script></html>""",
		headers={'Cache-Control': 'no-store'},
	)


async def live_session(request: Request) -> JSONResponse:
	token = os.getenv('QIWA_PREVIEW_TOKEN')
	if not token or not hmac.compare_digest(request.headers.get('authorization', '').encode(), f'Bearer {token}'.encode()):
		return JSONResponse({'error': 'Unauthorized'}, 401)
	now = asyncio.get_running_loop().time()
	for ticket, expires_at in list(live_tickets.items()):
		if expires_at <= now:
			live_tickets.pop(ticket, None)
	ticket = secrets.token_urlsafe(32)
	live_tickets[ticket] = now + 60
	return JSONResponse({'ticket': ticket}, headers={'Cache-Control': 'no-store'})


async def run_task(request: Request) -> JSONResponse:
	token = os.getenv('BROWSER_SERVICE_TOKEN')
	if not token:
		return JSONResponse({'error': 'Service token not configured'}, 503)
	if not hmac.compare_digest(request.headers.get('authorization', '').encode(), f'Bearer {token}'.encode()):
		return JSONResponse({'error': 'Unauthorized'}, 401)
	if not os.getenv('BROWSER_USE_API_KEY'):
		return JSONResponse({'error': 'Model key not configured'}, 503)
	body = bytearray()
	async for chunk in request.stream():
		if len(body) + len(chunk) > 65536:
			return JSONResponse({'error': 'Request too large'}, 413)
		body.extend(chunk)
	try:
		task = Task.model_validate_json(body)
	except ValidationError:
		return JSONResponse({'error': 'Expected JSON with a nonempty task string'}, 400)

	if busy.locked():
		return JSONResponse({'error': 'Browser busy'}, 429)
	async with busy:
		with TemporaryDirectory() as workspace:
			agent = Agent(task.task, browser=Browser('chromium', headless=True), workspace=workspace)
			result = await agent.run(max_steps=20, timeout=120)
			return JSONResponse({'status': result.status, 'result': result.final_result()})


async def preview(request: Request) -> JSONResponse:
	token = os.getenv('QIWA_PREVIEW_TOKEN')
	if not token or not hmac.compare_digest(request.headers.get('authorization', '').encode(), f'Bearer {token}'.encode()):
		return JSONResponse({'error': 'Unauthorized'}, 401)
	page = request.path_params['page']
	if page not in {'login', 'register', 'result', 'certificate'}:
		return JSONResponse({'error': 'Unknown page'}, 400)
	if busy.locked():
		return JSONResponse({'status': 'busy'}, 429)
	async with busy:
		with TemporaryDirectory() as tmp:
			# Keep harness state and credentials isolated from the service process.
			env = {k: os.environ[k] for k in ('PATH', 'LANG', 'SSL_CERT_FILE', 'SSL_CERT_DIR') if k in os.environ}
			env.update(HOME=tmp, BH_HOME=tmp, TMPDIR=tmp, ANONYMIZED_TELEMETRY='false', BROWSER_USE_AUTO_LOGIN='0')
			proc = await asyncio.create_subprocess_exec(
				sys.executable,
				'-I',
				str(Path(__file__).with_name('qiwa.py').resolve()),
				page,
				cwd=tmp,
				env=env,
				stdout=asyncio.subprocess.PIPE,
				start_new_session=True,
			)
			try:
				output, _ = await asyncio.wait_for(proc.communicate(), 35)
			except TimeoutError:
				return JSONResponse({'status': 'timeout'})
			finally:
				if proc.returncode is None:
					with suppress(ProcessLookupError):
						os.killpg(proc.pid, signal.SIGKILL)
					await proc.wait()
			if proc.returncode or len(output) > 1_501_000:
				return JSONResponse({'status': 'unavailable'}, 502)
			return JSONResponse(json.loads(output))


live_count = 0


async def live(ws: WebSocket):
	global live_count
	token = os.getenv('QIWA_PREVIEW_TOKEN')
	if not token:
		await ws.close()
		return
	await ws.accept()
	authorization = ws.headers.get('authorization', '')
	managed = not hmac.compare_digest(authorization.encode(), f'Bearer {token}'.encode())
	if managed:
		try:
			message = await asyncio.wait_for(ws.receive_json(), 5)
		except (TimeoutError, WebSocketDisconnect, ValueError):
			await ws.close(code=1008)
			return
		ticket = message.get('ticket') if isinstance(message, dict) else None
		expires_at = live_tickets.pop(ticket, None) if isinstance(ticket, str) else None
		if expires_at is None or expires_at <= asyncio.get_running_loop().time():
			await ws.close(code=1008)
			return
	if live_count >= 2:
		await ws.close(code=1013)
		return
	live_count += 1
	try:
		if managed:
			await managed_live(ws)
		else:
			await stream_live(ws, os.getenv('REMOTE_BROWSER_CDP_URL'))
	finally:
		live_count -= 1
		with suppress(RuntimeError, OSError, WebSocketDisconnect):
			await ws.close()


def create_cloud():
	from browser_use_sdk.v4 import BrowserUse

	# Never retry a billable create after an ambiguous network failure.
	with BrowserUse(timeout=25, max_retries=0) as client:
		return client.browsers.create(timeout=30, proxy_country_code=None, solve_captchas=False, enable_recording=False)


def stop_cloud(session_id):
	from browser_use_sdk.v4 import BrowserUse

	with BrowserUse(timeout=8, max_retries=2) as client:
		result = client.browsers.stop(session_id)
		return result.status.value == 'stopped'


async def managed_live(ws: WebSocket):
	if not os.getenv('BROWSER_USE_API_KEY'):
		await ws.close(code=1011, reason='missing key')
		return
	try:
		with anyio.CancelScope(shield=True):
			session = await anyio.to_thread.run_sync(create_cloud)
	except Exception:
		# SDK exceptions can include session URLs.
		await ws.close(code=1011, reason='create failed')
		return
	try:
		if session.cdp_url:
			await stream_live(ws, session.cdp_url)
	finally:
		with anyio.CancelScope(shield=True):
			stopped = False
			with suppress(Exception):
				stopped = await anyio.to_thread.run_sync(stop_cloud, session.id)
			if not stopped:
				logging.error('Cloud stop unconfirmed. Check active browsers in Browser Use Cloud.')
			with suppress(RuntimeError, OSError, WebSocketDisconnect):
				await ws.close(code=1000 if stopped else 1011, reason='stopped' if stopped else 'stop failed')


async def stream_live(ws: WebSocket, remote_cdp_url: str | None):
	with TemporaryDirectory() as tmp:
		env = dict(
			PATH=os.environ['PATH'],
			HOME=tmp,
			BH_HOME=tmp,
			TMPDIR=tmp,
			ANONYMIZED_TELEMETRY='false',
			BROWSER_USE_AUTO_LOGIN='0',
		)
		if remote_cdp_url:
			env['REMOTE_BROWSER_CDP_URL'] = remote_cdp_url
		proc = await asyncio.create_subprocess_exec(
			sys.executable,
			'-I',
			str(Path(__file__).with_name('live.py').resolve()),
			cwd=tmp,
			env=env,
			stdin=asyncio.subprocess.PIPE,
			stdout=asyncio.subprocess.PIPE,
			stderr=asyncio.subprocess.DEVNULL,
			start_new_session=True,
			limit=2_000_000,
		)
		try:
			loop = asyncio.get_running_loop()
			deadline = loop.time() + 1800
			idle = loop.time() + 300
			while loop.time() < min(idle, deadline):
				events = await asyncio.wait_for(ws.receive_json(), 45)
				if not isinstance(events, list) or len(events) > 64 or len(json.dumps(events)) > 16384:
					break
				if events:
					idle = loop.time() + 300
				proc.stdin.write(json.dumps(events).encode() + b'\n')
				await proc.stdin.drain()
				frame = await asyncio.wait_for(proc.stdout.readline(), 30)
				if not frame:
					break
				await ws.send_text(frame.decode())
				if json.loads(frame).get('status') == 'blocked':
					break
		except (WebSocketDisconnect, TimeoutError, ValueError, BrokenPipeError):
			pass
		finally:
			with anyio.CancelScope(shield=True):
				proc.stdin.close()
				try:
					await asyncio.wait_for(proc.wait(), 3)
				except TimeoutError:
					with suppress(ProcessLookupError):
						os.killpg(proc.pid, signal.SIGKILL)
					await proc.wait()


app = Starlette(
	routes=[
		Route('/', index),
		Route('/browser-user', index),
		Route('/live-ui', live_ui),
		Route('/live/session', live_session, methods=['POST']),
		WebSocketRoute('/live', live),
		Route('/qiwa/{page}', preview, methods=['POST']),
		Route('/health', health),
		Route('/run', run_task, methods=['POST']),
	]
)

if __name__ == '__main__':
	uvicorn.run(app, host='0.0.0.0', port=int(os.getenv('PORT', '8080')))
