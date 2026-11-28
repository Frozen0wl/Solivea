"""Password gate for the hosted site (solivea.melihy.net). Not used in local development.

nginx asks GET /check on every request (auth_request). Without a valid cookie the browser is sent
to /login, a small form. The right password sets a signed cookie that lasts GATE_DAYS (default 2).

Settings (server .env, no defaults: the gate fails closed when they are missing):
  GATE_PASSWORD   the shared password
  GATE_SECRET     random key that signs the cookie (python -c "import secrets;print(secrets.token_hex(32))")
  GATE_TOKEN      optional: a long random token for a sign-in link without typing the password,
                  /login?token=<GATE_TOKEN>&next=/presentation/intro.html (used for the pitch deck).
                  Treat the link like the password; change the token after the event.

Run:  uvicorn gate:app --host 127.0.0.2 --port 8292
"""

import asyncio
import hashlib
import hmac
import html
import os
import secrets
import time

from fastapi import FastAPI, Form, Request, Response
from fastapi.responses import HTMLResponse, RedirectResponse

PASSWORD = os.environ.get("GATE_PASSWORD", "")
SECRET = os.environ.get("GATE_SECRET", "").encode()
TOKEN = os.environ.get("GATE_TOKEN", "")
DAYS = float(os.environ.get("GATE_DAYS", "2"))
COOKIE = "solivea_gate"

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


def _sign(exp: str) -> str:
    return hmac.new(SECRET, exp.encode(), hashlib.sha256).hexdigest()


def _valid(value: str | None) -> bool:
    if not (SECRET and value and "." in value):
        return False
    exp, sig = value.split(".", 1)
    return exp.isdigit() and int(exp) > time.time() and hmac.compare_digest(sig, _sign(exp))


def _safe_next(nxt: str | None) -> str:
    """Only same-site paths, so the form can't be used to redirect elsewhere."""
    if not nxt or not nxt.startswith("/") or nxt.startswith("//") or "\\" in nxt:
        return "/"
    return nxt


@app.get("/check")
def check(request: Request):
    return Response(status_code=204 if _valid(request.cookies.get(COOKIE)) else 401)


PAGE = """<!doctype html>
<html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Solivea · Sign in</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Plus+Jakarta+Sans:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root {{ --bg:#f4f7f8; --card:#fff; --ink:#1d2b33; --muted:#6b7c85; --line:#e3eaed;
          --teal:#2a9d8f; --teal-deep:#1f7a6f; --teal-soft:#e2f3f0; --bad:#c2410c; }}
  * {{ box-sizing:border-box; }}
  body {{ margin:0; min-height:100vh; display:grid; place-items:center; padding:16px;
         font-family:'Plus Jakarta Sans',system-ui,-apple-system,sans-serif; color:var(--ink);
         background:radial-gradient(1200px 600px at 20% -10%, var(--teal-soft), transparent 60%), var(--bg); }}
  .card {{ width:100%; max-width:380px; background:var(--card); border:1px solid var(--line);
          border-radius:20px; padding:32px 28px; box-shadow:0 10px 40px rgba(29,43,51,.06); }}
  .brand {{ display:flex; align-items:center; gap:10px; font-weight:700; font-size:18px; margin-bottom:24px; }}
  .logo {{ width:32px; height:32px; border-radius:10px; display:grid; place-items:center; color:#fff;
          background:linear-gradient(135deg,var(--teal),#4bb8a9); }}
  h1 {{ font-size:22px; margin:0 0 6px; }}
  p {{ margin:0 0 20px; color:var(--muted); font-size:14px; }}
  label {{ display:block; font-size:13px; font-weight:600; margin-bottom:6px; }}
  input {{ width:100%; font:inherit; padding:12px 14px; border:1px solid var(--line); border-radius:12px;
          outline:none; background:#fbfcfc; }}
  input:focus {{ border-color:var(--teal); box-shadow:0 0 0 3px var(--teal-soft); }}
  button {{ width:100%; margin-top:16px; font:inherit; font-weight:600; color:#fff; background:var(--teal);
           border:0; border-radius:12px; padding:12px; cursor:pointer; }}
  button:hover {{ background:var(--teal-deep); }}
  .err {{ color:var(--bad); font-size:13px; margin:10px 0 0; }}
</style></head>
<body><main class="card">
  <div class="brand"><span class="logo">
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M11 2v2"/><path d="M5 2v2"/><path d="M5 3H4a2 2 0 0 0-2 2v4a6 6 0 0 0 12 0V5a2 2 0 0 0-2-2h-1"/><path d="M8 15a6 6 0 0 0 12 0v-3"/><circle cx="20" cy="10" r="2"/></svg>
  </span>Solivea</div>
  <h1>Welcome</h1>
  <p>Enter the password to continue.</p>
  <form method="post" action="/login">
    <input type="hidden" name="next" value="{next}">
    <label for="pw">Password</label>
    <input id="pw" name="password" type="password" autocomplete="current-password" autofocus required>
    {error}
    <button type="submit">Continue</button>
  </form>
</main></body></html>"""


def _page(nxt: str, error: bool = False) -> HTMLResponse:
    err = '<p class="err">Wrong password. Try again.</p>' if error else ""
    return HTMLResponse(PAGE.format(next=html.escape(nxt), error=err), status_code=401 if error else 200,
                        headers={"Cache-Control": "no-store"})


@app.get("/login")
async def login_page(request: Request, next: str | None = None, token: str | None = None):
    nxt = _safe_next(next)
    if token is not None:  # sign-in link: /login?token=...&next=...
        if TOKEN and SECRET and secrets.compare_digest(token.encode(), TOKEN.encode()):
            return _signed_in(request, nxt)
        await asyncio.sleep(1)  # slow down guessing
        return _page(nxt, error=True)
    if _valid(request.cookies.get(COOKIE)):
        return RedirectResponse(nxt, status_code=303)
    return _page(nxt)


@app.post("/login")
async def login(request: Request, password: str = Form(""), next: str = Form("/")):
    nxt = _safe_next(next)
    if not (PASSWORD and SECRET and secrets.compare_digest(password.encode(), PASSWORD.encode())):
        await asyncio.sleep(1)  # slow down guessing
        return _page(nxt, error=True)
    return _signed_in(request, nxt)


def _signed_in(request: Request, nxt: str) -> RedirectResponse:
    """Set the signed cookie and send the browser on to nxt."""
    exp = str(int(time.time() + DAYS * 86400))
    value, max_age = f"{exp}.{_sign(exp)}", int(DAYS * 86400)
    r = RedirectResponse(nxt, status_code=303)
    if request.headers.get("sec-fetch-dest") == "iframe":
        # Signed in inside a frame (the pitch deck in presentation/ embeds the demo). Browsers drop a
        # SameSite=Lax cookie in a cross-site frame; SameSite=None + Partitioned (CHIPS) is kept, and only
        # for that one embedding site. Written by hand: Starlette's partitioned= needs Python 3.14.
        r.headers.append("set-cookie", f"{COOKIE}={value}; Max-Age={max_age}; Path=/; Secure; HttpOnly; "
                                       "SameSite=None; Partitioned")
    else:
        r.set_cookie(COOKIE, value, max_age=max_age, httponly=True, secure=True, samesite="lax", path="/")
    return r
