"""One disposable Browser Use profile per authenticated live connection."""

import asyncio
import contextlib
import json
import os
import sys
import time

from browser_use import Browser

ORIGIN = 'https://svp-international.qiwa.sa'
LOGIN = '/auth/login?role=labor'
WIDTH, HEIGHT = 1024, 768

# Only the operator can arm a login attempt. Never inspect a challenge frame,
# read credentials, submit OTPs, or confirm a booking or payment.
REVIEW = r"""/confirm (?:your )?(?:booking|appointment|reservation)|payment|(?:booking|reservation|appointment) (?:summary|review|confirmation)|pay now|review (?:your )?(?:appointment|booking|reservation)/i.test(document.body?.innerText || '')"""

# Observe only the site's own sign-in control. Never enter a challenge iframe.
LOGIN_STEP = r"""(mode => {
 const visible = el => el.getClientRects().length && getComputedStyle(el).visibility === 'visible';
 const text = document.body?.innerText || '';
 if (REVIEW_PAGE) return 'review';
 if ([...document.querySelectorAll('input[autocomplete=one-time-code],input[name*=otp i]')].some(visible) ||
     /one.time (password|code)|enter (the )?(otp|verification code)/i.test(text)) return 'otp';
 if (mode === 'observe') return 'submitted';
 if (location.pathname !== '/auth/login' || location.search !== '?role=labor' ||
     ![...document.querySelectorAll('input[type=password]')].some(visible)) return 'manual';
 const buttons = [...document.querySelectorAll('button')].filter(el =>
   visible(el) && /^(sign in|log in|login)$/i.test(el.innerText.trim()));
 if (buttons.length !== 1) return 'manual';
 const button = buttons[0];
 if (button.form && new URL(button.formAction || button.form.action, location.href).origin !== location.origin)
   return 'manual';
 const disabled = button.matches(':disabled') || button.getAttribute('aria-disabled') === 'true';
 if (mode === 'arm') {
   const widget = [...document.querySelectorAll('.g-recaptcha,iframe[title*="recaptcha" i],iframe[src*="/recaptcha/"]')]
     .some(visible);
   if (!widget || !disabled) return 'unarmed';
   button.__liveWaiting = true;
   button.addEventListener('click', () => { button.__liveWaiting = false; }, {once:true});
   return 'captcha';
 }
 if (!button.__liveWaiting) return 'manual';
 if (disabled) return 'captcha';
 button.__liveWaiting = false;
 button.click();
 return 'submitted';
})""".replace('REVIEW_PAGE', REVIEW)


ADVANCE = r"""(() => {
 if (REVIEW_PAGE) return 'review';
 const visible = el => el.getClientRects().length && !el.disabled && el.getAttribute('aria-disabled') !== 'true';
 const controls = [...document.querySelectorAll('a,button,[role=button]')].filter(visible);
 const text = document.body?.innerText || '';
 if (/access denied|request blocked|verify you are human|checking your browser/i.test(text)) return 'manual';
 if ([...document.querySelectorAll('input[autocomplete=one-time-code],input[name*=otp i]')].some(visible) ||
     /one.time (password|code)|enter (the )?(otp|verification code)/i.test(text)) return 'otp';
 const login = [...document.querySelectorAll('input[type=password]')].some(visible);
 if (login && (!ALLOW_LOGIN || location.pathname !== '/auth/login')) return 'manual';
 const label = login ? /^(sign in|log in|login)$/i : /^(book (an? )?(exam|test|assessment)|exam booking|schedule (an? )?(exam|test))$/i;
 const matches = controls.filter(el => label.test(el.innerText.trim()) &&
   (!el.href || el.origin === location.origin) && el.target !== '_blank' &&
   (login || (!el.closest('form') && (el.matches('a[href]') || el.closest('nav,[role=navigation]')))));
 if (matches.length !== 1) return 'manual';
 matches[0].click();
 return login ? 'submitted' : 'booking';
})()""".replace('REVIEW_PAGE', REVIEW)


# Match only available, explicitly named options. Never guess a slot.
SELECT = r"""(wanted => {
 if (REVIEW_PAGE) return 'review';
 if (/verify you are human|checking your browser|enter (the )?(otp|verification code)/i.test(document.body?.innerText || '')) return 'manual';
 const norm = s => s.trim().replace(/\s+/g,' ').toLowerCase();
 if (document.querySelector('input[type=password],input[autocomplete=one-time-code]')) return 'manual';
 const choices = [...document.querySelectorAll('select')].filter(el =>
    !el.disabled && el.getClientRects().length && !el.multiple &&
    /cent(er|re)|exam|session|slot|date|time|location/i.test(
      [el.name,el.id,el.getAttribute('aria-label'),...[...el.labels].map(l=>l.innerText)].join(' ')));
 const options = choices.flatMap(el => [...el.options].filter(o =>
    !o.matches(':disabled') && !o.hidden && o.value && norm(o.text)===norm(wanted)));
 if (options.length !== 1) return 'manual';
 const el = options[0].closest('select');
 el.selectedIndex = options[0].index;
 for (const name of ['input','change']) el.dispatchEvent(new Event(name,{bubbles:true}));
 return 'selected';
})""".replace('REVIEW_PAGE', REVIEW)


def live_browser(origin: str) -> Browser:
	if cdp_url := os.environ.get('REMOTE_BROWSER_CDP_URL'):
		return Browser(cdp_url=cdp_url, allowed_domains=[origin])
	return Browser('chromium', headless=True, allowed_domains=[origin])


def apply(h, event):
	kind = event['kind']
	if kind == 'text':
		text = event['text']
		if isinstance(text, str) and 0 < len(text) <= 256:
			h.cdp('Input.insertText', text=text)
	elif kind == 'key':
		key = event['key']
		keys = {
			'Backspace': 8,
			'Tab': 9,
			'Enter': 13,
			'Escape': 27,
			'ArrowLeft': 37,
			'ArrowUp': 38,
			'ArrowRight': 39,
			'ArrowDown': 40,
			'Delete': 46,
		}
		if key in keys:
			for phase in ('keyDown', 'keyUp'):
				h.cdp(
					'Input.dispatchKeyEvent',
					type=phase,
					key=key,
					code=key,
					windowsVirtualKeyCode=keys[key],
					text='\r' if key == 'Enter' and phase == 'keyDown' else '',
				)
	elif kind in ('click', 'scroll'):
		x, y = int(event['x']), int(event['y'])
		if 0 <= x < WIDTH and 0 <= y < HEIGHT:
			if kind == 'scroll':
				h.cdp(
					'Input.dispatchMouseEvent',
					type='mouseWheel',
					x=x,
					y=y,
					deltaX=0,
					deltaY=max(-700, min(700, int(event['dy']))),
				)
			else:
				for phase in ('mousePressed', 'mouseReleased'):
					h.cdp('Input.dispatchMouseEvent', type=phase, x=x, y=y, button='left', clickCount=1)


def report_block(h) -> bool:
	# Return only a numeric support reference, never page text or field values.
	ref = h.js(r"""(() => {
		const text = document.body?.innerText || '';
		if (!/your request was blocked|request rejected|403 forbidden/i.test(text)) return null;
		return text.match(/support id\s*:?\s*([0-9]{1,32})\b/i)?.[1] || '';
	})()""")
	if ref is None:
		return False
	print(json.dumps({'status': 'blocked', 'support_id': ref}), file=sys.__stdout__, flush=True)
	return True


async def run(origin=ORIGIN):
	browser = live_browser(origin)
	try:
		os.environ.update(await browser.start())
		from browser_harness import helpers as h

		if h.NAME != os.environ['BU_NAME']:
			raise RuntimeError('Browser isolation failed')
		h.new_tab(origin + LOGIN)
		h.cdp('Emulation.setDeviceMetricsOverride', width=WIDTH, height=HEIGHT, deviceScaleFactor=1, mobile=False)
		until = 0
		choices: list[str] = []
		status = 'manual'
		for line in sys.stdin:
			events = json.loads(line)
			if h.js('location.origin') != origin or report_block(h):
				break
			if events:
				# Any manual interaction interrupts unattended dropdown selection.
				choices.clear()
				if status not in ('waiting', 'captcha', 'submitted'):
					until = 0
					status = 'manual'
				for event in events:
					if event['kind'] == 'plan':
						requested = event.get('choices')
						if (
							status == 'manual'
							and isinstance(requested, list)
							and 1 <= len(requested) <= 6
							and all(isinstance(c, str) and 0 < len(c.strip()) <= 120 for c in requested)
						):
							choices = requested.copy()
							until, status = time.monotonic() + 60, 'selecting'
						break
					if event['kind'] == 'armLogin':
						if status not in ('waiting', 'captcha', 'submitted'):
							status = h.js(LOGIN_STEP + "('arm')")
							until = time.monotonic() + 180 if status == 'captcha' else 0
						break
					if status in ('captcha', 'submitted') and event['kind'] in ('continue', 'afterOtp', 'select'):
						break
					if status == 'captcha' and event['kind'] in ('text', 'key'):
						until, status = 0, 'manual'
					if event['kind'] == 'afterOtp':
						# Only navigate the menu. The operator submits the code.
						until = time.monotonic() + 120
						status = 'waiting'
						break
					if event['kind'] == 'cancel':
						until, status = 0, 'manual'
						break
					if status == 'waiting' and event['kind'] in ('continue', 'select'):
						break
					if event['kind'] == 'select':
						choice = event['choice']
						if isinstance(choice, str) and 0 < len(choice.strip()) <= 120:
							status = h.js(SELECT + '(' + json.dumps(choice) + ')')
						break
					if event['kind'] == 'continue':
						status = h.js(ADVANCE.replace('ALLOW_LOGIN', 'true'))
						if status == 'submitted':
							until = time.monotonic() + 15
						break
					apply(h, event)
			elif until:
				if time.monotonic() >= until:
					until, status = 0, 'manual'
				elif status == 'selecting':
					if h.js(REVIEW):
						until, status = 0, 'review'
					elif not choices:
						until, status = 0, 'selected'
					else:
						result = h.js(SELECT + '(' + json.dumps(choices[0]) + ')')
						if result == 'selected':
							choices.pop(0)
						else:
							until, status = 0, result
				elif status in ('captcha', 'submitted'):
					previous = status
					mode = 'poll' if status == 'captcha' else 'observe'
					status = h.js(LOGIN_STEP + f"('{mode}')")
					if previous == 'captcha' and status == 'submitted':
						until = time.monotonic() + 20
					elif status not in ('captcha', 'submitted'):
						until = 0
				else:
					next_step = h.js(ADVANCE.replace('ALLOW_LOGIN', 'false'))
					if next_step in ('booking', 'review') or (next_step == 'otp' and status != 'waiting'):
						until, status = 0, next_step
			image = h.cdp('Page.captureScreenshot', format='jpeg', quality=70)['data']
			if h.js('location.origin') != origin or report_block(h):
				break
			print(json.dumps({'image': image, 'status': status}), file=sys.__stdout__, flush=True)
	finally:
		await browser.stop()


if __name__ == '__main__':
	with contextlib.redirect_stdout(sys.stderr):
		asyncio.run(run())
