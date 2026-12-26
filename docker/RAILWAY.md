# Standalone Railway service

Deploy this repository from its root. Railway reads railway.toml and starts the
HTTP server. The Docker entrypoint dispatches Railway's Python start command
directly while preserving the `browser-use` CLI as the default container command.
Remove any conflicting custom start command. The service reads PORT and listens
on all interfaces.

Use an isolated service for a single trusted operator. Agents write and execute
Python and can access resources on the service network. Keep it private, avoid
unrelated secrets or volumes, and never forward untrusted users' tasks.

Opening the service root or `/browser-user` returns a small JSON index. Use
`/health` to check whether the process is running. Open `/live-ui` for the
interactive Qiwa browser: enter `QIWA_PREVIEW_TOKEN`, then click and type into
the screenshot. A teal outline indicates that keyboard input goes to the remote browser.
Use Tab to advance, Esc to release focus and the optional Send text control for mobile or IME input. The UI exchanges the bearer token for a short-lived,
single-use WebSocket ticket. Each valid ticket connection creates a paid Browser Use
Cloud v4 browser with BROWSER_USE_API_KEY (30 minute limit, no proxy, automatic
CAPTCHA solving and recording disabled). Disconnect requests a provider stop.
Wait for “Cloud session stopped”. If unconfirmed, check active browsers and
stop any remaining session in Browser Use Cloud. A hard process kill may leave
a browser running until timeout. Only share access with a trusted operator.
Install the railway extra for dashboard development. Docker installs all extras. Keep the token private; the browser is temporary,
and you must handle OTP and booking/payment confirmation yourself.

Set two private Railway variables before submitting tasks.

- BROWSER_SERVICE_TOKEN is a long random bearer token you generate for your client.
- BROWSER_USE_API_KEY pays for the default model. Chromium runs locally.
- REMOTE_BROWSER_CDP_URL is optional for direct bearer WebSocket clients only. The dashboard ignores it. Set it to a remote browser's WebSocket CDP URL to use that browser for
  `/live`; otherwise `/live` launches local Chromium. Store the complete URL, including any query-string key, as a
  private Railway variable. The live flow still pauses for you to handle CAPTCHA, OTP, and booking-review steps.

GET /health returns {"ok":true} for a running process even without keys.
POST /run accepts one task at a time per replica. Use a client timeout longer
than the 120 second agent budget. Check the returned status as well as HTTP status.

```sh
curl --fail-with-body "$SERVICE_URL/run" \
  -H "Authorization: Bearer $BROWSER_SERVICE_TOKEN" \
  -H 'Content-Type: application/json' \
  -d '{"task":"Open https://example.com and return the page title"}'
```

Missing configuration returns 503, invalid authorization returns 401, and
concurrent requests return 429. This API is independent of the Maintakamal
dashboard, which launches its own Python worker.

## Manual verification on /live-ui

Enter the login details, choose **Sign in after CAPTCHA** and complete the
challenge yourself. The live worker waits up to three minutes for the same
disabled Sign in button on the labor login page to become enabled. It never
reads the challenge response. It clicks once, then pauses for manual OTP.
Use **Stop waiting** to cancel before verification. Keyboard edits also cancel.
If verification cannot be detected, sign in manually. After submitting OTP
yourself, use **I submitted OTP** to resume menu navigation. The operator
reviews and confirms any booking or payment.
