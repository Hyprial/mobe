"""Private HTTPS fixture for login-retry.mjs, never used by the client outside this journey.

Only this instance serves an interactive device page. The two challenges
identify different synthetic accounts. A late approval remains valid at the
issuer, so a stale client poll would actually log the wrong account in.
"""

from dataclasses import replace
from html import escape
import json
from urllib.parse import urlsplit

from _signin_stand_in import DEVICE_GRANT, Issuer, Reject, Request, _Handler


class LoginIssuer(Issuer):
    def __init__(self, mode):
        super().__init__()
        self.mode = mode
        self.witness = {
            "attempts": 0, "grants": [], "denied": False, "lateApproval": False,
            "pendingAfterLate": False, "interrupted": False, "resumed": False,
        }
        self.route("POST", "/test/session", self.sign_in_fixture)
        self.route("POST", "/test/deny", self.deny)
        self.route("GET", "/test/events", self.events)
        self.route("POST", "/test/restore", self.restore)

    def device_code(self, request):
        status, body = super().device_code(request)
        self.witness["attempts"] += 1
        self.devices[body["device_code"]]["attempt"] = self.witness["attempts"]
        return status, body

    def sign_in_fixture(self, request):
        self.same_origin(request)
        entry = self.pending_device(request.fields("userCode")[0])
        account = self.accounts[entry["attempt"] - 1]
        data = {"email": account.email, "password": account.password}
        return self.sign_in(replace(request, body=json.dumps(data).encode()))

    def deny(self, request):
        self.same_origin(request)
        entry = self.pending_device(request.fields("userCode")[0])
        if entry["account"] is not None or entry.get("denied"):
            raise Reject(400, "invalid_request")
        entry["denied"] = True
        return 200, {"success": True}

    def device_approve(self, request):
        entry = self.pending_device(request.fields("userCode")[0])
        if entry.get("denied"):
            raise Reject(400, "access_denied")
        result = super().device_approve(request)
        if entry["attempt"] == 1 and self.witness["attempts"] == 2:
            self.witness["lateApproval"] = True
        return result

    def events(self, request):
        return 200, {key: value for key, value in self.witness.items() if isinstance(value, bool)}

    def restore(self, request):
        self.same_origin(request)
        if not self.witness["interrupted"]:
            raise Reject(400, "invalid_request")
        self.witness["resumed"] = True
        return 200, {"success": True}

    def answer(self, method, target, headers, body):
        if self.mode == "recover" and method == "POST" and target == "/api/auth/oauth2/token":
            form = Request((), {}, headers, body).form()
            with self.lock:
                entry = self.devices.get(form.get("device_code"))
                if (entry and entry["attempt"] == 2 and entry["account"] is not None
                        and not self.witness["resumed"]):
                    self.witness["interrupted"] = True
                    raise ConnectionAbortedError
        return super().answer(method, target, headers, body)

    def token(self, request):
        form = request.form()
        entry = self.devices.get(form.get("device_code"))
        if not entry or form.get("grant_type") != DEVICE_GRANT:
            return super().token(request)
        if entry.get("denied"):
            self.witness["denied"] = True
            raise Reject(400, "access_denied")
        if self.witness["lateApproval"] and entry["attempt"] == 2 and entry["account"] is None:
            self.witness["pendingAfterLate"] = True
        response = super().token(request)
        current = entry["attempt"] == 2 and entry["account"] == self.accounts[1]
        self.witness["grants"].append("current" if current else "old")
        return response


PAGE = """<!doctype html><meta charset="utf-8"><title>Test device</title>
<output id="code">{code}</output>
<button id="deny">取消登录</button><button id="approve">确认登录</button>
<output id="result"></output>
<script>
async function submit(path) {{
  const userCode = document.querySelector('#code').textContent;
  const reply = await fetch(path, {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{ userCode }}),
  }});
  if (!reply.ok) throw new Error('test decision refused');
  return reply.json();
}}
document.querySelector('#deny').onclick = async () => {{
  if ((await submit('/test/deny')).success) document.querySelector('#result').textContent = 'denied';
}};
document.querySelector('#approve').onclick = async () => {{
  await submit('/test/session');
  if ((await submit('/api/auth/device/approve')).success) document.querySelector('#result').textContent = 'approved';
}};
</script>"""


class VerificationPage(_Handler):
    def do_GET(self):
        if urlsplit(self.path).path != "/device":
            return super().do_GET()
        _, status, body, _ = self.server.issuer.answer("GET", "/api/auth" + self.path, self.headers, b"")
        if status != 200 or body.get("status") != "pending":
            self.send_error(400)
            return
        html = PAGE.format(code=escape(body["user_code"])).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(html)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(html)

    def do_POST(self):
        try:
            super().do_POST()
        except ConnectionAbortedError:
            self.close_connection = True
