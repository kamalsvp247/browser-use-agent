"""Optional Playwright Chromium check. Runs against an in-memory dashboard with a fake WebSocket."""

import shutil

from playwright.sync_api import sync_playwright
from railway_service import app
from starlette.testclient import TestClient

url = 'http://localhost/live-ui'
html = TestClient(app).get('/live-ui').text
with sync_playwright() as p:
	b = p.chromium.launch(chromium_sandbox=True, executable_path=shutil.which('chromium'))
	page = b.new_page()
	page.route(url, lambda route: route.fulfill(body=html, content_type='text/html'))
	page.route('**/live/session', lambda r: r.fulfill(json={'ticket': 'fixture'}))
	page.add_init_script("""window.events=[];
 window.WebSocket=class {
 static OPEN=1;
 readyState=1;
 constructor(){setTimeout(()=>this.onopen({target:this}),5)}
 send(msg){
 const data=JSON.parse(msg);
 if(data===null){this.readyState=3;this.onclose({target:this,reason:'stopped'});return}
 if(data.ticket)return;
 events.push(...data);
 setTimeout(()=>this.onmessage({target:this,data:JSON.stringify({status:'manual',image:'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVQIW2NkYGD4DwABBAEAHnOcQAAAAABJRU5ErkJggg=='})}),180)
 }
 close(){}
 };""")
	page.goto(url)
	page.click('#connect')
	page.wait_for_selector('#screen[src]')
	page.locator('#screen').click()
	page.keyboard.type('sample+123@test.invalid')
	page.keyboard.press('Tab')
	page.keyboard.type('Test!23#x')
	page.keyboard.press('Backspace')
	page.wait_for_timeout(1100)
	page.keyboard.press('Escape')
	assert not page.locator('#screen').evaluate('el=>el===document.activeElement')
	page.locator('#token').fill('local')
	page.keyboard.type('only')
	page.wait_for_timeout(400)
	events = page.evaluate('events')
	assert [e.get('key', e['kind']) for e in events if e['kind'] != 'text'] == ['click', 'Tab', 'Backspace']
	assert ''.join(e['text'] for e in events if e['kind'] == 'text') == 'sample+123@test.invalidTest!23#x'
	page.locator('#screen').click()
	page.keyboard.type('second')
	page.wait_for_timeout(700)
	assert page.evaluate("events.filter(e=>e.kind==='text').map(e=>e.text).join('').endsWith('second')")
	page.click('#cancel')
	assert page.locator('#status').inner_text() == 'Cloud session stopped'
	print('keyboard, input order, editing, focus isolation and disconnect passed')
	b.close()
