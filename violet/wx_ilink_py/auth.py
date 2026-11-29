"""Dashboard authentication (single administrator).

Every route except static assets, the login page and /healthz requires either
  * ``Authorization: Bearer <token>`` (scripts such as test_proactive.py), or
  * a session cookie obtained on /auth/login with the admin password (or the admin token).

The token comes from ``VIOLET_ADMIN_TOKEN``; if unset, a random token is created once in
``<data_dir>/admin_token`` (file mode 0600) and reused. Nothing is hardcoded and the token is never logged.

Phase 9.0 (Violet Control Center) hardening:
  * an admin PASSWORD, set with ``python -m tools.violet_admin set-password``, stored only as a werkzeug scrypt hash in
    ``<data_dir>/control/admin.json``; no default password, no registration;
  * a random per-install session secret (``<data_dir>/control/session_secret``) instead of one derived from the token;
  * sessions expire after inactivity (VIOLET_DASHBOARD_IDLE_MINUTES, default 120) and absolutely after
    VIOLET_DASHBOARD_SESSION_HOURS (default 12); a session version in admin.json ends every session at once
    (password change, "log out everywhere");
  * failed logins are limited per client (5 in 15 minutes -> locked 15 minutes) and globally (50 in 15 minutes);
  * security headers on every response, ``Cache-Control: no-store`` on everything that is not a static asset.

Phase 9.0.1:
  * the admin token can be disabled or replaced without a restart (``python -m tools.violet_admin token-disable |
    token-rotate | token-enable``); a rotated token is kept only as a SHA-256 hash in admin.json and overrides
    VIOLET_ADMIN_TOKEN / the admin_token file, so an old token stops working at once; every change ends all sessions;
  * with VIOLET_DASHBOARD_COOKIE_SECURE=1, a request that did not arrive over HTTPS is refused before any credential is
    read -- except a direct, unproxied connection from this machine (SSH tunnel). Forwarded headers are trusted only
    from a proxy on this machine (``trusted_proxy_app``); HTTPS responses carry Strict-Transport-Security.

Cookie-authenticated state-changing requests must also come from the same origin (Origin/Referer check, plus
SameSite=Strict cookies) to stop CSRF.

Violet stage 2 (1Panel-style access):
  * a USERNAME (admin.json "username"; random at install). Password login needs username + password; while no
    username is set (development, tests) any username is accepted, as before. The admin token still logs in alone;
  * a SECURITY ENTRANCE (admin.json "entrance", a random path like ``/k3x9q2m7wz8a``): while one is set, a browser must
    first open ``https://<host>:<port>/<entrance>`` -- that marks its session -- and every other path answers a plain
    404 until then (the login page, the Control Center, static files, the API). Exceptions: ``/healthz`` (the
    installer's checks; it only says that a Violet runs there), signed channel webhooks, and requests with a valid
    Bearer token. The mark survives logout and session expiry (the login page stays reachable in that browser);
    changing the entrance invalidates every mark. Shown by ``violet info``; changed in the Control Center or with
    ``violet reset-entrance``.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit

from flask import Flask, jsonify, make_response, redirect, render_template_string, request, session
from werkzeug.security import check_password_hash, generate_password_hash

from ai.settings import env_bool, env_int

logger = logging.getLogger("violet.dashboard.auth")

TOKEN_FILE_NAME = "admin_token"
CONTROL_DIR_NAME = "control"
PUBLIC_PATHS = {"/auth/login", "/healthz"}
# phase 10: chat platforms post events here; the channel checks its own HMAC signature (and source address) first
PUBLIC_PREFIXES = ("/channels/hook/",)
# phase 10.3: all a session may reach while the initial password still has to be changed
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_SESSION_KEY = "violet_admin"
_ENTRANCE_KEY = "violet_entrance"          # session mark: this browser came in through the security entrance
USERNAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,31}$")
ENTRANCE_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
# first path segments the program itself uses: never an entrance
RESERVED_ENTRANCES = {"auth", "static", "api", "control", "healthz", "channels", "memories", "persona", "images",
                      "web", "reconciliation", "proactive", "dashboard", "login", "logout", "reload-env", "shutdown",
                      "favicon.ico", "robots.txt"}
MIN_PASSWORD_LENGTH = 12
LOCK_AFTER_FAILURES = 5
LOCK_WINDOW_SECONDS = 15 * 60
GLOBAL_FAILURE_LIMIT = 50

_LOGIN_PAGE = """<!doctype html>
<html lang="{{ lang }}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>{{ t("登录") }} · Violet Control Center</title>
<style>
 @property --v-conic-angle{syntax:"<angle>";initial-value:0deg;inherits:false}
 :root,html[data-theme="dark"]{
   --bg:#090910;--bg-elev:#11111d;--surface:rgba(20,20,34,.84);--surface-solid:#151524;
   --surface-2:rgba(30,30,50,.88);--border:rgba(255,255,255,.09);--border-strong:rgba(167,139,250,.32);
   --ink:#f4f4fb;--ink-2:#a5a8c0;--ink-3:#727692;--accent:#8b5cf6;--accent-bright:#a78bfa;
   --accent-2:#ec4899;--accent-3:#38bdf8;--bad:#f87171;--bad-bg:rgba(248,113,113,.13);
   --bad-line:rgba(248,113,113,.36);--sheen:rgba(255,255,255,.15);
   --shadow:0 30px 90px -24px rgba(0,0,0,.72),0 1px 0 rgba(255,255,255,.06) inset;
   --press:inset 0 3px 10px rgba(0,0,0,.52),inset 0 1px 2px rgba(0,0,0,.45);
   --grid-dot:rgba(255,255,255,.065);color-scheme:dark
 }
 @media (prefers-color-scheme:light){
   :root:not([data-theme="dark"]){
     --bg:#f5f5fb;--bg-elev:#ffffff;--surface:rgba(255,255,255,.88);--surface-solid:#ffffff;
     --surface-2:rgba(244,243,252,.94);--border:rgba(31,27,62,.10);--border-strong:rgba(109,40,217,.28);
     --ink:#141326;--ink-2:#4b4a68;--ink-3:#7c7b97;--accent:#7c3aed;--accent-bright:#6d28d9;
     --accent-2:#db2777;--accent-3:#0284c7;--bad:#dc2626;--bad-bg:rgba(220,38,38,.09);
     --bad-line:rgba(220,38,38,.28);--sheen:rgba(139,92,246,.14);
     --shadow:0 28px 72px -24px rgba(52,34,128,.22),0 1px 0 rgba(255,255,255,.95) inset;
     --press:inset 0 3px 9px rgba(24,16,66,.22),inset 0 1px 2px rgba(24,16,66,.18);
     --grid-dot:rgba(31,27,62,.075);color-scheme:light
   }
 }
 html[data-theme="light"]{
   --bg:#f5f5fb;--bg-elev:#ffffff;--surface:rgba(255,255,255,.88);--surface-solid:#ffffff;
   --surface-2:rgba(244,243,252,.94);--border:rgba(31,27,62,.10);--border-strong:rgba(109,40,217,.28);
   --ink:#141326;--ink-2:#4b4a68;--ink-3:#7c7b97;--accent:#7c3aed;--accent-bright:#6d28d9;
   --accent-2:#db2777;--accent-3:#0284c7;--bad:#dc2626;--bad-bg:rgba(220,38,38,.09);
   --bad-line:rgba(220,38,38,.28);--sheen:rgba(139,92,246,.14);
   --shadow:0 28px 72px -24px rgba(52,34,128,.22),0 1px 0 rgba(255,255,255,.95) inset;
   --press:inset 0 3px 9px rgba(24,16,66,.22),inset 0 1px 2px rgba(24,16,66,.18);
   --grid-dot:rgba(31,27,62,.075);color-scheme:light
 }
 *,*::before,*::after{box-sizing:border-box}
 html,body{
   margin:0;padding:0;min-height:100dvh;background:var(--bg);color:var(--ink);
   font:14px/1.55 "Inter","PingFang SC","Microsoft YaHei UI",system-ui,-apple-system,sans-serif;
   -webkit-font-smoothing:antialiased;overflow-x:clip
 }
 body{display:flex;align-items:center;justify-content:center;padding:72px 18px 36px;position:relative}
 .v-ambient{position:fixed;inset:0;pointer-events:none;z-index:0;overflow:hidden}
 .v-grid-bg{
   position:absolute;inset:0;
   background-image:radial-gradient(var(--grid-dot) 1.25px,transparent 1.25px);
   background-size:26px 26px;
   mask-image:radial-gradient(ellipse 70% 65% at 50% 45%,#000 35%,transparent 100%);
   -webkit-mask-image:radial-gradient(ellipse 70% 65% at 50% 45%,#000 35%,transparent 100%)
 }
 .v-orb{position:absolute;border-radius:50%;filter:blur(96px);opacity:.28;animation:v-drift 16s ease-in-out infinite alternate}
 .v-orb-1{width:500px;height:500px;top:-170px;left:12%;background:radial-gradient(circle,var(--accent),transparent 70%)}
 .v-orb-2{width:460px;height:460px;bottom:-180px;right:10%;background:radial-gradient(circle,var(--accent-2),transparent 70%);animation-delay:-6s}
 .v-orb-3{width:340px;height:340px;top:36%;left:54%;background:radial-gradient(circle,var(--accent-3),transparent 72%);opacity:.16;animation-delay:-11s}
 html[data-theme="light"] .v-orb{opacity:.14}
 .v-top-bar{
   position:fixed;top:18px;right:20px;z-index:20;display:flex;align-items:center;gap:8px
 }
 .v-seg{
   display:inline-flex;align-items:center;gap:2px;padding:4px;border-radius:999px;
   background:var(--surface);backdrop-filter:blur(18px);border:1px solid var(--border);
   box-shadow:0 8px 24px -10px rgba(0,0,0,.35)
 }
 .v-seg a{
   text-decoration:none;color:var(--ink-2);font-size:12px;font-weight:550;
   padding:5px 11px;border-radius:999px;transition:background .18s ease,color .18s ease
 }
 .v-seg a:hover{color:var(--ink)}
 .v-seg a[aria-current="true"]{background:var(--accent);color:#fff;box-shadow:0 4px 12px -4px rgba(139,92,246,.7)}
 .v-pill{
   display:inline-flex;align-items:center;justify-content:center;gap:6px;
   border:1px solid var(--border);border-radius:999px;padding:8px 14px;
   background:var(--surface);backdrop-filter:blur(18px);color:var(--ink-2);
   font:inherit;font-size:12px;font-weight:600;cursor:pointer;user-select:none;
   will-change:transform;transition:background .16s ease,color .16s ease,border-color .16s ease,box-shadow .14s ease
 }
 .v-pill:hover{color:var(--ink);border-color:var(--border-strong)}
 .v-pill.is-pressing,.v-btn.is-pressing{box-shadow:var(--press)!important}
 .v-login-wrap{position:relative;z-index:2;width:100%;max-width:424px;isolation:isolate}
 .v-login-glow{
   position:absolute;left:8%;right:8%;bottom:-22px;height:52px;z-index:-1;border-radius:50%;pointer-events:none;
   background:linear-gradient(90deg,var(--accent),var(--accent-2),var(--accent-3));
   filter:blur(34px);opacity:.44;animation:v-breathe 4.4s ease-in-out infinite
 }
 html[data-theme="light"] .v-login-glow{opacity:.24}
 .v-login-card{
   position:relative;border-radius:24px;padding:34px 30px 28px;
   border:1px solid transparent;box-shadow:var(--shadow);
   background:
     linear-gradient(var(--surface-solid),var(--surface-solid)) padding-box,
     conic-gradient(from var(--v-conic-angle),var(--accent) 0deg,var(--accent-2) 115deg,var(--accent-3) 225deg,var(--accent) 360deg) border-box;
   animation:v-conic 7.5s linear infinite;
   will-change:transform;transform-style:preserve-3d;
   --sheen-x:50%;--sheen-y:50%;--sheen-opacity:0;overflow:hidden
 }
 .v-login-card::before{
   content:"";position:absolute;inset:0;border-radius:inherit;pointer-events:none;z-index:2;
   background:radial-gradient(420px circle at var(--sheen-x) var(--sheen-y),var(--sheen),rgba(167,139,250,.06) 35%,transparent 65%);
   opacity:var(--sheen-opacity);transition:opacity .22s ease
 }
 .v-login-card>*{position:relative;z-index:3}
 .v-brand-row{display:flex;align-items:center;gap:14px;margin-bottom:24px}
 .v-mark{
   width:48px;height:48px;border-radius:15px;display:grid;place-items:center;flex-shrink:0;
   font-weight:800;font-size:22px;color:#fff;letter-spacing:-.04em;
   background:linear-gradient(135deg,var(--accent),var(--accent-2));
   box-shadow:0 10px 26px -6px rgba(139,92,246,.65),inset 0 1px 1px rgba(255,255,255,.38)
 }
 .v-title-wrap{min-width:0}
 .v-title-line{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
 h1{margin:0;font-size:23px;font-weight:800;letter-spacing:-.03em;line-height:1.15}
 .v-ver-pill{
   font-size:11px;font-weight:650;letter-spacing:.02em;padding:2px 8px;border-radius:999px;
   background:rgba(139,92,246,.16);border:1px solid var(--border-strong);color:var(--accent-bright)
 }
 .v-sub{margin:4px 0 0;font-size:13px;color:var(--ink-2)}
 .v-err{
   margin:0 0 16px;padding:11px 14px;border-radius:13px;font-size:13px;font-weight:550;
   color:var(--bad);background:var(--bad-bg);border:1px solid var(--bad-line);
   animation:v-shake .36s cubic-bezier(.36,.07,.19,.97)
 }
 .v-field{display:flex;flex-direction:column;gap:6px;margin-bottom:15px}
 .v-label-row{display:flex;align-items:baseline;justify-content:space-between;gap:8px}
 .v-label{font-size:12.5px;font-weight:600;color:var(--ink)}
 .v-opt{font-size:11.5px;color:var(--ink-3)}
 .v-input-wrap{position:relative;display:flex;align-items:center}
 .v-input{
   width:100%;padding:12px 14px;border-radius:13px;border:1px solid var(--border);
   background:var(--bg-elev);color:var(--ink);font:inherit;font-size:14px;outline:none;
   transition:border-color .16s ease,box-shadow .16s ease,background .16s ease
 }
 .v-input-pw{padding-right:64px}
 .v-input:focus{border-color:var(--accent-bright);box-shadow:0 0 0 4px rgba(139,92,246,.2)}
 .v-eye{
   position:absolute;right:8px;border:0;border-radius:9px;padding:5px 10px;
   background:var(--surface-2);color:var(--ink-2);font:inherit;font-size:12px;font-weight:600;
   cursor:pointer;transition:background .15s ease,color .15s ease
 }
 .v-eye:hover{color:var(--ink)}
 .v-btn{
   width:100%;margin-top:6px;padding:13px 18px;border:1px solid rgba(255,255,255,.16);
   border-radius:14px;font:inherit;font-size:15px;font-weight:650;color:#fff;cursor:pointer;
   background:linear-gradient(135deg,var(--accent),#6d28d9);
   box-shadow:0 12px 28px -10px rgba(139,92,246,.75);
   user-select:none;-webkit-tap-highlight-color:transparent;will-change:transform;
   transition:filter .18s ease,box-shadow .14s ease
 }
 .v-btn:hover{filter:brightness(1.08)}
 .v-btn.is-submitting{opacity:.78}
 .v-help-box{
   margin-top:20px;padding-top:16px;border-top:1px solid var(--border);font-size:12.5px;color:var(--ink-2)
 }
 .v-help-box summary{
   cursor:pointer;list-style:none;display:flex;align-items:center;justify-content:space-between;
   color:var(--ink-2);font-weight:550;user-select:none
 }
 .v-help-box summary::-webkit-details-marker{display:none}
 .v-help-box summary::after{content:"+";font-size:15px;color:var(--ink-3);transition:transform .2s ease}
 .v-help-box[open] summary::after{content:"−";color:var(--accent-bright)}
 .v-help-body{margin-top:12px;display:flex;flex-direction:column;gap:8px;color:var(--ink-2);line-height:1.6}
 .v-cmd-row{
   display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;
   padding:8px 10px;border-radius:11px;background:var(--surface-2);border:1px solid var(--border)
 }
 .v-cmd-row code{
   font-family:"JetBrains Mono","Cascadia Code",ui-monospace,SFMono-Regular,monospace;
   font-size:11.5px;color:var(--accent-bright);white-space:nowrap
 }
 .v-cmd-row span{font-size:12px;color:var(--ink-2)}
 .v-step{opacity:0;transform:translate3d(0,14px,0) scale(.99);animation:v-rise .48s cubic-bezier(.22,1.24,.36,1) forwards}
 .v-s1{animation-delay:20ms}.v-s2{animation-delay:65ms}.v-s3{animation-delay:110ms}
 .v-s4{animation-delay:155ms}.v-s5{animation-delay:200ms}
 @keyframes v-conic{to{--v-conic-angle:360deg}}
 @keyframes v-breathe{0%,100%{transform:scaleX(.92) scaleY(.9);opacity:.30}50%{transform:scaleX(1.06) scaleY(1.15);opacity:.56}}
 @keyframes v-drift{0%{transform:translate3d(0,0,0) scale(1)}100%{transform:translate3d(38px,26px,0) scale(1.08)}}
 @keyframes v-rise{to{opacity:1;transform:translate3d(0,0,0) scale(1)}}
 @keyframes v-shake{0%,100%{transform:translateX(0)}20%{transform:translateX(-6px)}45%{transform:translateX(5px)}70%{transform:translateX(-3px)}}
 @media (max-width:480px){
   body{padding:64px 14px 28px}
   .v-login-card{padding:26px 20px 22px;border-radius:20px}
   .v-top-bar{top:12px;right:12px}
 }
 @media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important}}
</style></head><body>
<div class="v-ambient" aria-hidden="true">
  <div class="v-grid-bg"></div>
  <div class="v-orb v-orb-1"></div>
  <div class="v-orb v-orb-2"></div>
  <div class="v-orb v-orb-3"></div>
</div>
<div class="v-top-bar">
  <nav class="v-seg" aria-label="Language">{% for code, name in langs %}<a href="/auth/login?lang={{ code }}{% if next_url %}&amp;next={{ next_url|urlencode }}{% endif %}"{% if code == lang %} aria-current="true"{% endif %} lang="{{ code }}">{{ name }}</a>{% endfor %}</nav>
  <button type="button" class="v-pill" id="v-login-theme" data-label-dark="{{ t('深色') }}" data-label-light="{{ t('浅色') }}">{{ t("浅色") }}</button>
</div>
<main class="v-login-wrap">
  <div class="v-login-glow" aria-hidden="true"></div>
  <section class="v-login-card" id="v-login-card">
    <header class="v-brand-row v-step v-s1">
      <div class="v-mark" aria-hidden="true">V</div>
      <div class="v-title-wrap">
        <div class="v-title-line">
          <h1>Violet</h1>
          <span class="v-ver-pill">Control Center</span>
        </div>
        <p class="v-sub">{{ t("Control Center 管理后台") }}</p>
      </div>
    </header>
    {% if error %}<div class="v-err" role="alert">{{ t(error) }}</div>{% endif %}
    <form method="post" action="/auth/login" id="v-login-form">
      <div class="v-field v-step v-s2">
        <div class="v-label-row">
          <label class="v-label" for="v-login-username">{{ t("用户名") }}</label>
          <span class="v-opt">{{ t("使用令牌登录可留空") }}</span>
        </div>
        <div class="v-input-wrap">
          <input class="v-input" id="v-login-username" type="text" name="username" placeholder="{{ t('用户名') }}" autocomplete="username" maxlength="32" autofocus>
        </div>
      </div>
      <div class="v-field v-step v-s3">
        <div class="v-label-row">
          <label class="v-label" for="v-login-password">{{ t("密码") }}</label>
          <span class="v-opt">{{ t("密码或管理员令牌") }}</span>
        </div>
        <div class="v-input-wrap">
          <input class="v-input v-input-pw" id="v-login-password" type="password" name="password" placeholder="{{ t('密码') }}" autocomplete="current-password" required>
          <button type="button" class="v-eye" id="v-login-eye" data-show="{{ t('显示') }}" data-hide="{{ t('隐藏') }}">{{ t("显示") }}</button>
        </div>
      </div>
      <input type="hidden" name="next" value="{{ next_url }}">
      <button type="submit" class="v-btn v-step v-s4" id="v-login-submit">{{ t("登录") }}</button>
    </form>
    <details class="v-help-box v-step v-s5">
      <summary>{{ t("忘记用户名或密码？") }}</summary>
      <div class="v-help-body">
        <div>{{ t("第一次登录请用安装完成时显示的用户名和密码（随机生成，可以一直用，也可以在“账号安全”里改）。忘记了：在服务器上执行") }}</div>
        <div class="v-cmd-row"><code>/opt/violet/violet info</code><span>{{ t("查看用户名和地址") }}</span></div>
        <div class="v-cmd-row"><code>/opt/violet/violet reset-password</code><span>{{ t("生成新密码") }}</span></div>
      </div>
    </details>
  </section>
</main>
<script type="module" src="/static/app/login.js" defer></script>
</body></html>"""

_NOT_FOUND = "404 Not Found\n"


def resolve_admin_token(data_dir: str | os.PathLike[str]) -> tuple[str, str]:
    """Return (token, source). source is "env" or the token file path."""
    env_token = os.environ.get("VIOLET_ADMIN_TOKEN", "").strip()
    if env_token:
        if len(env_token) < 16:
            logger.warning("VIOLET_ADMIN_TOKEN is shorter than 16 characters; use a long random value")
        return env_token, "env"
    path = Path(data_dir) / TOKEN_FILE_NAME
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token, str(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_urlsafe(32)
    path.write_text(token + "\n", encoding="utf-8")
    _restrict(path)
    logger.warning("generated a new dashboard admin token in %s (read it from that file to log in)", path)
    return token, str(path)


def _restrict(path: Path) -> None:
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".{secrets.token_hex(4)}.tmp")
    tmp.write_text(text, encoding="utf-8")
    _restrict(tmp)
    os.replace(tmp, path)
    _restrict(path)


class AdminStore:
    """<data_dir>/control/admin.json: the password hash and the session version. Never the password itself."""

    def __init__(self, data_dir: str | os.PathLike[str]):
        self.dir = Path(data_dir) / CONTROL_DIR_NAME
        self.path = self.dir / "admin.json"
        self._lock = threading.Lock()

    def load(self) -> dict:
        """The stored settings. A file that exists but cannot be read fails CLOSED: token disabled, no password
        (fix it with ``violet_admin set-password`` / ``token-enable``), so a damaged file never re-enables a token."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            pass
        logger.error("dashboard admin settings %s are unreadable: token and password login disabled until "
                     "`python -m tools.violet_admin set-password` rewrites them", self.path)
        return {"token_mode": "disabled", "unreadable": True}

    def _save(self, data: dict) -> None:
        _atomic_write(self.path, json.dumps(data, ensure_ascii=False, indent=1))

    def has_password(self) -> bool:
        return bool(self.load().get("password_hash"))

    def verify_password(self, password: str) -> bool:
        stored = self.load().get("password_hash")
        return bool(stored and password) and check_password_hash(stored, password)

    def set_password(self, password: str, must_change: bool = False) -> None:
        """must_change (phase 10.3): an initial password made by the installer. Since Violet stage 3 this is only
        shown (account page, setup checklist); nothing is blocked because of it."""
        problem = password_problem(password)
        if problem:
            raise ValueError(problem)
        with self._lock:
            data = self.load()
            data.pop("unreadable", None)
            data.update(password_hash=generate_password_hash(password, method="scrypt"),
                        password_set_at=int(time.time()), session_version=int(data.get("session_version", 0)) + 1,
                        must_change=bool(must_change))
            self._save(data)

    def must_change(self) -> bool:
        return bool(self.load().get("must_change"))

    def session_version(self) -> int:
        return int(self.load().get("session_version", 0))

    def end_all_sessions(self) -> int:
        with self._lock:
            data = self.load()
            data.pop("unreadable", None)
            data["session_version"] = int(data.get("session_version", 0)) + 1
            self._save(data)
            return data["session_version"]

    # -- the admin token (phase 9.0.1)
    def token_mode(self) -> str:
        """default (VIOLET_ADMIN_TOKEN / admin_token file) | rotated (only the hash in admin.json) | disabled."""
        mode = self.load().get("token_mode") or "default"
        return mode if mode in ("default", "rotated", "disabled") else "disabled"

    def token_matches(self, supplied: str, configured: str) -> bool:
        if not supplied:
            return False
        data = self.load()
        mode = data.get("token_mode") or "default"
        if mode == "default":
            return hmac.compare_digest(supplied.encode("utf-8"), configured.encode("utf-8"))
        if mode == "rotated" and data.get("token_hash"):
            return hmac.compare_digest(_token_hash(supplied), str(data["token_hash"]))
        return False

    def _set_token(self, **fields) -> None:
        with self._lock:
            data = self.load()
            data.pop("unreadable", None)
            for key in ("token_mode", "token_hash"):
                data.pop(key, None)
            data.update({k: v for k, v in fields.items() if v is not None}, token_changed_at=int(time.time()),
                        session_version=int(data.get("session_version", 0)) + 1)
            self._save(data)

    def disable_token(self) -> None:
        if not self.has_password():
            raise ValueError("先用 set-password 设置管理员密码，否则禁用令牌后就无法登录")
        self._set_token(token_mode="disabled")

    def rotate_token(self) -> str:
        """A new random token, returned once; only its hash is stored. The old one stops working now."""
        new = secrets.token_urlsafe(32)
        self._set_token(token_mode="rotated", token_hash=_token_hash(new))
        return new

    def enable_default_token(self) -> None:
        self._set_token(token_mode="default")

    # -- username and security entrance (Violet stage 2)
    def username(self) -> str:
        """The admin's username; "" while none was set (then password login accepts any username, as before)."""
        return str(self.load().get("username") or "")

    def username_ok(self, supplied: str | None) -> bool:
        expected = self.username()
        if not expected:
            return True
        return hmac.compare_digest((supplied or "").strip().lower().encode("utf-8"), expected.lower().encode("utf-8"))

    def set_username(self, name: str) -> None:
        name = _validate_username(name)
        with self._lock:
            data = self.load()
            data.pop("unreadable", None)
            data.update(username=name, session_version=int(data.get("session_version", 0)) + 1)
            self._save(data)

    def entrance(self) -> str:
        """The security entrance (a path segment without "/"); "" = none (every path reachable as before)."""
        value = str(self.load().get("entrance") or "")
        return value if ENTRANCE_RE.fullmatch(value) and value.lower() not in RESERVED_ENTRANCES else ""

    def set_entrance(self, value: str | None) -> str:
        """A new entrance (None = a random one; "" = no entrance). Every browser must come in through it again."""
        value = _validate_entrance(value)
        with self._lock:
            data = self.load()
            data.pop("unreadable", None)
            data.update(entrance=value, entrance_changed_at=int(time.time()))
            self._save(data)
        return value

    def update_account(self, *, username: str | None = None, change_username: bool = False,
                       entrance: str | None = None, change_entrance: bool = False,
                       password: str | None = None, change_password: bool = False) -> dict:
        """Validate every requested field before mutating admin.json or incrementing session_version."""
        with self._lock:
            data = self.load()
            cur_username = str(data.get("username") or "")
            cur_entrance_raw = str(data.get("entrance") or "")
            cur_entrance = (cur_entrance_raw
                            if ENTRANCE_RE.fullmatch(cur_entrance_raw) and cur_entrance_raw.lower() not in RESERVED_ENTRANCES
                            else "")

            new_username: str | None = None
            if change_username:
                stripped_user = (username or "").strip()
                if stripped_user != cur_username:
                    new_username = _validate_username(stripped_user)

            new_entrance: str | None = None
            if change_entrance:
                if entrance is None:
                    new_entrance = _validate_entrance(None)
                else:
                    stripped_ent = entrance.strip().strip("/")
                    if stripped_ent != cur_entrance:
                        new_entrance = _validate_entrance(stripped_ent)

            new_password: str | None = None
            if change_password:
                problem = password_problem(password or "")
                if problem:
                    raise ValueError(problem)
                new_password = password or ""

            changed: dict = {}
            if new_username is None and new_entrance is None and new_password is None:
                return changed

            data.pop("unreadable", None)
            bump_session = False
            if new_username is not None:
                data["username"] = new_username
                changed["username"] = new_username
                bump_session = True
            if new_entrance is not None:
                data["entrance"] = new_entrance
                data["entrance_changed_at"] = int(time.time())
                changed["entrance"] = new_entrance
            if new_password is not None:
                data["password_hash"] = generate_password_hash(new_password, method="scrypt")
                data["password_set_at"] = int(time.time())
                data["must_change"] = False
                changed["password"] = True
                bump_session = True
            if bump_session:
                data["session_version"] = int(data.get("session_version", 0)) + 1
            self._save(data)
            return changed

    def session_secret(self) -> bytes:
        path = self.dir / "session_secret"
        try:
            value = path.read_text(encoding="utf-8").strip()
            if len(value) >= 64:
                return bytes.fromhex(value)
        except (OSError, ValueError):
            pass
        value = secrets.token_hex(32)
        _atomic_write(path, value + "\n")
        return bytes.fromhex(value)


def _validate_username(name: str) -> str:
    name = (name or "").strip()
    if not USERNAME_RE.fullmatch(name):
        raise ValueError("用户名要以字母开头，3–32 个字符，只能有字母、数字和 _ . -")
    return name


def _validate_entrance(value: str | None) -> str:
    if value is None:
        value = generate_entrance()
    value = value.strip().strip("/")
    if value and (not ENTRANCE_RE.fullmatch(value) or value.lower() in RESERVED_ENTRANCES):
        raise ValueError("安全入口要 6–64 个字符，只能有字母、数字、_ 和 -，也不能是程序自己用的路径")
    return value


def generate_entrance(length: int = 12) -> str:
    alphabet = "abcdefghijkmnpqrstuvwxyz23456789"           # no 0/o/1/l: read aloud or typed from a screenshot
    while True:
        value = "".join(secrets.choice(alphabet) for _ in range(length))
        if value not in RESERVED_ENTRANCES:
            return value


def generate_username() -> str:
    """A random username like 1Panel's: not "admin", so a password guesser also has to guess it."""
    return "violet_" + "".join(secrets.choice("abcdefghijkmnpqrstuvwxyz23456789") for _ in range(6))


def _token_hash(token: str) -> str:
    # the token is 256 random bits, so a plain SHA-256 is enough (a password needs scrypt, a random token does not)
    return "sha256:" + hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_problem(password: str) -> str | None:
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        return f"密码至少 {MIN_PASSWORD_LENGTH} 个字符"
    if len(set(password)) < 5:
        return "密码太单一了，换一个更难猜的"
    return None


class LoginLimiter:
    """Failed logins per client (and overall). In memory: a restart clears it, which is acceptable for one admin."""

    def __init__(self):
        self._lock = threading.Lock()
        self._fails: dict[str, deque] = {}
        self._all: deque = deque()

    def _trim(self, q: deque, now: float) -> None:
        while q and now - q[0] > LOCK_WINDOW_SECONDS:
            q.popleft()

    def locked_for(self, key: str) -> int:
        """Seconds until this client may try again (0 = not locked)."""
        now = time.monotonic()
        with self._lock:
            q = self._fails.get(key, deque())
            self._trim(q, now)
            self._trim(self._all, now)
            if len(q) >= LOCK_AFTER_FAILURES:
                return int(LOCK_WINDOW_SECONDS - (now - q[-1 - (LOCK_AFTER_FAILURES - 1)])) + 1
            if len(self._all) >= GLOBAL_FAILURE_LIMIT:
                return int(LOCK_WINDOW_SECONDS - (now - self._all[0])) + 1
            return 0

    def failed(self, key: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._fails.setdefault(key, deque()).append(now)
            self._all.append(now)

    def succeeded(self, key: str) -> None:
        with self._lock:
            self._fails.pop(key, None)


def _is_loopback(address: str | None) -> bool:
    try:
        return ipaddress.ip_address((address or "").split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def trusted_proxy_app(wsgi_app):
    """X-Forwarded-For / -Proto / -Host are honoured only when the connection itself comes from this machine (a
    reverse proxy on the same host). A remote client sending those headers keeps its real address and scheme, so it
    cannot dodge the login limits or pretend to be HTTPS."""
    from werkzeug.middleware.proxy_fix import ProxyFix
    fixed = ProxyFix(wsgi_app, x_for=1, x_proto=1, x_host=1)

    def app(environ, start_response):
        if _is_loopback(environ.get("REMOTE_ADDR")):
            return fixed(environ, start_response)
        return wsgi_app(environ, start_response)
    return app


def _fingerprint(token: str) -> str:
    return hashlib.sha256(("violet-admin:" + token).encode("utf-8")).hexdigest()[:32]


def _safe_next(value: str | None) -> str:
    if (value and value.startswith("/") and not value.startswith("//")
            and "\\" not in value and not any(ord(c) < 32 or ord(c) == 127 for c in value)):
        return value
    return "/control"                    # Violet stage 3: the Control Center, not the old dashboard


def _norm_origin_host(scheme: str, netloc: str) -> str:
    s = scheme.lower()
    h = netloc.lower()
    if (s == "http" and h.endswith(":80")) or (s == "https" and h.endswith(":443")):
        h = h.rsplit(":", 1)[0]
    return h


def _origin_matches(source: str) -> bool:
    if not source or source.strip().lower() == "null":
        return False
    parts = urlsplit(source)
    req_scheme = (request.scheme or "").lower()
    if not parts.scheme or parts.scheme.lower() != req_scheme:
        return False
    return _norm_origin_host(parts.scheme, parts.netloc) == _norm_origin_host(req_scheme, request.host or "")


def _same_origin() -> bool:
    source = request.headers.get("Origin") or request.headers.get("Referer")
    return _origin_matches(source or "")


def _wants_html() -> bool:
    best = request.accept_mimetypes.best_match(["text/html", "application/json"])
    return best == "text/html" and request.accept_mimetypes[best] > request.accept_mimetypes["application/json"]


# 2026-11-09: scripts only from our own files -- the pages have no inline script or on...= handler (the Control Center
# builds its DOM with nodes and text), so an injected <script> or onerror= could not run even if one got into a page.
# Styles stay 'unsafe-inline' (the Control Center's stylesheet is inlined, see V14).
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "connect-src 'self'; object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")


def install_auth(app: Flask, token: str, data_dir: str | os.PathLike[str] | None = None) -> None:
    if not token:
        raise ValueError("dashboard admin token must not be empty")
    store = AdminStore(data_dir or os.environ.get("VIOLET_DATA_DIR") or "./data")
    limiter = LoginLimiter()
    app.extensions["violet_admin_store"] = store
    app.extensions["violet_login_limiter"] = limiter
    fingerprint = _fingerprint(token)
    app.secret_key = store.session_secret()
    idle = timedelta(minutes=max(5, env_int("VIOLET_DASHBOARD_IDLE_MINUTES", 120)))
    absolute = timedelta(hours=max(1, env_int("VIOLET_DASHBOARD_SESSION_HOURS", 12)))
    app.config.update(
        SESSION_COOKIE_NAME="violet_admin_session",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=env_bool("VIOLET_DASHBOARD_COOKIE_SECURE", False),
        PERMANENT_SESSION_LIFETIME=absolute,
    )

    require_https = bool(app.config["SESSION_COOKIE_SECURE"])

    def _token_ok(supplied: str) -> bool:
        return store.token_matches(supplied, token)

    def _bearer_ok() -> bool:
        header = request.headers.get("Authorization", "")
        if not header.lower().startswith("bearer "):
            return False
        return _token_ok(header[7:].strip())

    def _https_ok() -> bool:
        """With HTTPS required, only HTTPS requests -- or a direct local connection without forwarded headers
        (an SSH tunnel) -- get past this point. Proxied plain HTTP is refused before any password is read."""
        if not require_https or request.is_secure:
            return True
        forwarded = any(h in request.headers for h in ("X-Forwarded-For", "X-Forwarded-Proto", "Forwarded"))
        return _is_loopback(request.remote_addr) and not forwarded

    def _entrance_mark(entrance: str) -> str:
        # keyed with the session secret: the (signed, not encrypted) cookie must not reveal the entrance
        return hmac.new(app.secret_key, ("entrance:" + entrance).encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def _clear_session() -> None:
        """Log out, but keep "came in through the security entrance" so the login page stays reachable."""
        mark = session.get(_ENTRANCE_KEY)
        session.clear()
        if mark:
            session[_ENTRANCE_KEY] = mark

    def _session_ok() -> bool:
        if session.get(_SESSION_KEY) != fingerprint or session.get("v") != store.session_version():
            return False
        now = int(time.time())
        if now - int(session.get("iat", 0)) > absolute.total_seconds() or now - int(session.get("seen", 0)) > idle.total_seconds():
            _clear_session()
            return False
        if now - int(session.get("seen", 0)) > 60:              # refresh the idle clock at most once a minute
            session["seen"] = now
        return True

    def _start_session() -> None:
        _clear_session()
        now = int(time.time())
        session.update({_SESSION_KEY: fingerprint, "v": store.session_version(), "iat": now, "seen": now})
        session.permanent = True

    def _mark_entrance(entrance: str) -> None:
        session[_ENTRANCE_KEY] = _entrance_mark(entrance) if entrance else None

    def _entrance_gate():
        """None when the request may go on; a response (404, or the redirect after the entrance) otherwise."""
        entrance = store.entrance()
        if not entrance:
            return None
        if request.path.rstrip("/") == "/" + entrance:
            _mark_entrance(entrance)
            return redirect("/control" if _session_ok() else "/auth/login?next=/control")
        if session.get(_ENTRANCE_KEY) == _entrance_mark(entrance):
            return None
        return app.response_class(_NOT_FOUND, status=404, mimetype="text/plain")

    def _client_key() -> str:
        return request.remote_addr or "unknown"

    app.extensions["violet_start_session"] = _start_session

    @app.before_request
    def _require_admin():
        if not _https_ok():
            return jsonify({"error": "HTTPS required"}), 403
        if request.path == "/healthz":
            return None
        if request.method == "POST" and request.path.startswith(PUBLIC_PREFIXES) and \
                request.endpoint == "channel_webhook":
            return None
        if _bearer_ok():
            request.environ["violet.auth"] = "bearer"
            return None
        blocked = _entrance_gate()
        if blocked is not None:
            return blocked
        if request.endpoint == "static" or request.path in PUBLIC_PATHS:
            return None
        if _session_ok():
            if request.method not in SAFE_METHODS and not _same_origin():
                logger.warning("blocked cross-origin %s %s", request.method, request.path)
                return jsonify({"error": "cross-origin request rejected"}), 403
            request.environ["violet.auth"] = "session"
            # Violet stage 3: the installer's random 20-character password is no longer forced to be changed (the
            # user's choice -- it is stronger than most chosen ones); `must_change` only says it is still in use
            return None
        if request.method == "GET" and _wants_html():
            return redirect(f"/auth/login?next={quote(request.full_path.rstrip('?'), safe='/')}")
        return jsonify({"error": "unauthorized"}), 401

    @app.after_request
    def _security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        response.headers.setdefault("Content-Security-Policy", CSP)
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        if request.is_secure:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
        return response

    def _login_page(error, next_url, lang=None):
        from wx_ilink_py import i18n          # 2026-11-09: the login page in the admin's language too
        lang = lang or i18n.pick(request)
        return render_template_string(_LOGIN_PAGE, error=error, next_url=next_url, lang=lang, t=i18n.translator(lang),
                                      langs=i18n.NAMES)

    @app.get("/auth/login")
    def auth_login_page():
        """?lang=<code> (the links under the form): show the page in that language and remember it (cookie
        violet_lang, the same one the menu's picker writes) -- 2026-11-09, user: the page followed a browser whose
        first language was Russian, choose before logging in."""
        from wx_ilink_py import i18n
        chosen = i18n.normalize(request.args.get("lang"))
        response = make_response(_login_page(None, _safe_next(request.args.get("next")), chosen))
        if chosen:
            response.set_cookie(i18n.COOKIE, chosen, max_age=i18n.YEAR, path="/", samesite="Strict",
                                secure=request.is_secure)
        return response

    @app.post("/auth/login")
    def auth_login():
        origin = request.headers.get("Origin")
        if origin is not None and not _origin_matches(origin):
            return jsonify({"error": "cross-origin request rejected"}), 403
        next_url = _safe_next(request.form.get("next"))
        key = _client_key()
        wait = limiter.locked_for(key)
        if wait:
            logger.warning("dashboard login locked for %s (%ss)", key, wait)
            return _login_page(f"尝试次数太多，请 {wait // 60 + 1} 分钟后再试", next_url), 429
        supplied = (request.form.get("password") or request.form.get("token") or "").strip()
        # the admin token logs in on its own; the password needs the username too (both checked, no early exit)
        user_ok = store.username_ok(request.form.get("username"))
        ok = bool(supplied) and (_token_ok(supplied) or (store.verify_password(supplied) and user_ok))
        if ok:
            limiter.succeeded(key)
            _start_session()
            return redirect(next_url)
        limiter.failed(key)
        time.sleep(0.3)
        logger.warning("failed dashboard login from %s", key)
        return _login_page("用户名或密码不正确", next_url), 401

    @app.post("/auth/logout")
    def auth_logout():
        _clear_session()
        return redirect("/auth/login")

    @app.post("/auth/logout-all")
    def auth_logout_all():
        store.end_all_sessions()
        _clear_session()
        return jsonify({"ok": True})

    @app.post("/auth/account")
    def auth_change_account():
        """Username and / or security entrance; the current password (or token) is asked again."""
        body = request.get_json(silent=True) or {}
        key = _client_key()
        if limiter.locked_for(key):
            return jsonify({"error": "尝试次数太多，请稍后再试"}), 429
        current = str(body.get("current") or "")
        if not (_token_ok(current) or store.verify_password(current)):
            limiter.failed(key)
            return jsonify({"error": "当前密码不正确"}), 403
        change_username = "username" in body
        change_entrance = bool(body.get("entrance_random")) or ("entrance" in body)
        new_entrance = None if body.get("entrance_random") else str(body.get("entrance") or "")
        change_password = "password" in body and body.get("password") is not None
        try:
            changed = store.update_account(
                username=str(body["username"]) if change_username else None,
                change_username=change_username,
                entrance=new_entrance,
                change_entrance=change_entrance,
                password=str(body["password"]) if change_password else None,
                change_password=change_password,
            )
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if "entrance" in changed:
            _mark_entrance(changed["entrance"])                      # this browser keeps its access
        if ("username" in changed or "password" in changed) and request.environ.get("violet.auth") == "session":
            _start_session()
        if changed:
            logger.warning("dashboard account changed: %s", ", ".join(sorted(changed)))
        return jsonify({"ok": True, "changed": sorted(changed), "username": store.username(),
                        "entrance": store.entrance()})

    @app.post("/auth/password")
    def auth_change_password():
        body = request.get_json(silent=True) or {}
        current, new = str(body.get("current") or ""), str(body.get("new") or "")
        key = _client_key()
        if limiter.locked_for(key):
            return jsonify({"error": "尝试次数太多，请稍后再试"}), 429
        if not (_token_ok(current) or store.verify_password(current)):
            limiter.failed(key)
            return jsonify({"error": "当前密码或令牌不正确"}), 403
        if new != str(body.get("confirm") or ""):
            return jsonify({"error": "两次输入的新密码不一致"}), 400
        try:
            store.set_password(new)                      # also ends every other session
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        if request.environ.get("violet.auth") == "session":
            _start_session()
        logger.warning("dashboard admin password changed")
        return jsonify({"ok": True})

    @app.get("/auth/status")
    def auth_status():
        data = store.load()
        return jsonify({"password_set": bool(data.get("password_hash")), "password_set_at": data.get("password_set_at"),
                        "must_change": bool(data.get("must_change")),
                        "via": request.environ.get("violet.auth"), "idle_minutes": int(idle.total_seconds() // 60),
                        "session_hours": int(absolute.total_seconds() // 3600),
                        "cookie_secure": bool(app.config["SESSION_COOKIE_SECURE"]),
                        "token_mode": store.token_mode(), "https": request.is_secure,
                        "username": store.username(), "entrance": store.entrance(),
                        "port": env_int("VIOLET_DASHBOARD_PORT", 0) or None})

    @app.get("/healthz")
    def healthz():
        # "service" lets the installer tell this Violet from another program on the same port (no version, no state)
        return jsonify({"ok": True, "service": "violet"})
