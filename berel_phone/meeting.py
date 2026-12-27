"""Meeting Berel: Berel joins a Zoom / Google Meet / Teams call and answers when someone says his name.

    meeting link --> POST /api/meet/join --> Recall.ai bot "Berel" joins the meeting
    the bot's camera is a webpage we serve (GET /meet/page?t=...); inside the bot, that page's microphone
    is the meeting audio and anything it plays is heard in the meeting
    the page uses the Twilio Voice JavaScript SDK (token from GET /api/meet/token) to call our TwiML App
    TwiML App Voice URL = POST /twiml/meet --> <Connect><ConversationRelay url="wss://.../ws/meet">
    Conversation Relay does the listening (Deepgram), turn-taking, barge-in and speaking (Google voice);
    /ws/meet (meet_session.MeetingSession) decides when Berel answers, runs Gemini + Sefaria tools, and
    pushes source cards to the page as Voice SDK user-defined messages.

Recall.ai "custom meeting agent" guide: https://docs.recall.ai/docs/meeting-agents-build-a-custom-meeting-agent
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse

from .twilio_api import TwilioCreds, TwilioRest, TwilioStore, voice_access_token

log = logging.getLogger("berel.meeting")

STATIC = Path(os.getenv("STATIC_DIR") or Path(__file__).resolve().parent.parent / "static")
MEETING_URL_RX = re.compile(
    r"^https://(?:[\w-]+\.)*(?:zoom\.us|meet\.google\.com|teams\.microsoft\.com|teams\.live\.com|webex\.com)/\S+$",
    re.IGNORECASE)
APP_NAME = "Berel Meeting (Conversation Relay)"
KEY_NAME = "berel-meet voice sdk"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


class PageTokens:
    """Signed, expiring tokens naming one meeting (mid). They let the bot's webpage fetch a Voice SDK token,
    and prove to /twiml/meet that a call belongs to a meeting we started."""

    def __init__(self, key: bytes):
        self.key = key

    def make(self, mid: str, ttl_s: float) -> str:
        body = _b64(json.dumps({"m": mid, "e": int(time.time() + ttl_s)}, separators=(",", ":")).encode())
        return body + "." + _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest()[:18])

    def check(self, token: str) -> str | None:
        try:
            body, sig = (token or "").split(".", 1)
            good = _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest()[:18])
            if not hmac.compare_digest(sig, good):
                return None
            data = json.loads(_unb64(body))
            return str(data["m"]) if data.get("e", 0) > time.time() else None
        except Exception:  # noqa: BLE001
            return None


class Recall:
    def __init__(self, api_key: str, base: str, transport: httpx.AsyncBaseTransport | None = None):
        self.api_key, self.base, self.transport = api_key, base.rstrip("/"), transport

    async def call(self, method: str, path: str, body: dict | None = None) -> httpx.Response:
        async with httpx.AsyncClient(timeout=30, transport=self.transport) as c:
            return await c.request(method, f"{self.base}{path}", json=body,
                                   headers={"Authorization": f"Token {self.api_key}", "accept": "application/json"})

    async def create_bot(self, meeting_url: str, page_url: str, bot_name: str, mid: str) -> dict:
        body = {
            "meeting_url": meeting_url,
            "bot_name": bot_name,
            "variant": {k: "web_4_core" for k in ("zoom", "google_meet", "microsoft_teams", "webex")},
            "output_media": {"camera": {"kind": "webpage", "config": {"url": page_url}}},
            "recording_config": {"retention": {"type": "timed", "hours": 1}},
            "automatic_leave": {"waiting_room_timeout": 600, "noone_joined_timeout": 600,
                                "everyone_left_timeout": {"timeout": 30}},
            "metadata": {"berel_phone_mid": mid},
        }
        r = await self.call("POST", "/bot/", body)
        if r.status_code >= 300:
            log.warning("recall create bot %s: %s", r.status_code, r.text[:300])
            return {"error": r.status_code, "detail": r.text[:300]}
        return {"bot_id": r.json().get("id")}

    async def status(self, bot_id: str) -> dict:
        r = await self.call("GET", f"/bot/{bot_id}/")
        if r.status_code != 200:
            return {"code": "unknown", "http": r.status_code}
        ch = r.json().get("status_changes") or []
        last = ch[-1] if ch else {}
        return {"code": last.get("code") or "starting", "sub_code": last.get("sub_code") or "",
                "at": last.get("created_at") or "", "history": [c.get("code") for c in ch][-8:]}

    async def leave(self, bot_id: str) -> bool:
        r = await self.call("POST", f"/bot/{bot_id}/leave_call/")
        if r.status_code in (200, 201, 202, 204):
            return True
        r = await self.call("DELETE", f"/bot/{bot_id}/")
        return r.status_code in (200, 204)


class Meetings:
    """Meetings this instance started (in memory; deploy with max-instances=1)."""

    def __init__(self):
        self.by_mid: dict[str, dict] = {}

    def started_today(self) -> int:
        day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        return sum(1 for m in self.by_mid.values() if m["created"].startswith(day))

    def add(self, mid: str, url: str) -> dict:
        rec = {"mid": mid, "meeting_url": url, "created": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "bot_id": "", "call_sid": "", "questions": 0, "left": False}
        self.by_mid[mid] = rec
        return rec


def install_meeting(app: FastAPI, settings, store: TwilioStore, base_url_for, *,
                    recall_transport=None, twilio_transport=None) -> None:
    admin_code = os.getenv("ADMIN_CODE", "").strip()
    signing_src = os.getenv("MEET_SIGNING_KEY", "").strip() or (("berel-meet|" + admin_code) if admin_code else "")
    signing = signing_src.encode() if signing_src else secrets.token_bytes(32)
    tokens = PageTokens(hashlib.sha256(signing).digest())
    recall_key = os.getenv("RECALL_API_KEY", "").strip()
    recall = Recall(recall_key, os.getenv("RECALL_BASE", "https://us-west-2.recall.ai/api/v1"), recall_transport)
    meetings = Meetings()
    bot_name = os.getenv("MEETING_BOT_NAME", "Berel").strip() or "Berel"
    app.state.meetings = meetings
    app.state.page_tokens = tokens

    async def require_admin(request: Request) -> None:
        """x-admin-code (the service's ADMIN_CODE), or the account's Auth Token (x-twilio-auth-token), or the
        saved Voice SDK API Key as "SID:SECRET" (x-twilio-api-key)."""
        code = request.headers.get("x-admin-code", "")
        if admin_code and code and hmac.compare_digest(code, admin_code):
            return
        creds = await store.load()
        tok = request.headers.get("x-twilio-auth-token", "")
        if tok and creds.auth_token and hmac.compare_digest(tok, creds.auth_token):
            return
        key = request.headers.get("x-twilio-api-key", "")
        if key and creds.api_key_secret and hmac.compare_digest(key, f"{creds.api_key_sid}:{creds.api_key_secret}"):
            return
        raise HTTPException(status_code=401, detail="admin code required")

    def rest(creds: TwilioCreds) -> TwilioRest:
        return TwilioRest.from_creds(creds, twilio_transport)

    @app.get("/meet")
    async def meet_join_form():
        return FileResponse(STATIC / "join.html", media_type="text/html")

    @app.get("/meet/page")
    async def meet_page(t: str = ""):
        if not tokens.check(t):
            return HTMLResponse("<h1>This meeting link has expired.</h1>", status_code=403)
        return FileResponse(STATIC / "meet.html", media_type="text/html",
                            headers={"Cache-Control": "no-store"})

    @app.get("/api/meet/token")
    async def meet_token(t: str = ""):
        mid = tokens.check(t)
        if not mid:
            raise HTTPException(status_code=403, detail="bad token")
        creds = await store.load()
        if not creds.can_sign_tokens:
            raise HTTPException(status_code=503, detail="twilio voice sdk not configured")
        jwt = voice_access_token(creds.account_sid, creds.api_key_sid, creds.api_key_secret,
                                 identity=f"berel-meet-{mid}", app_sid=creds.app_sid, ttl=3600)
        return {"token": jwt, "name": bot_name, "max_minutes": settings.meeting_max_minutes}

    @app.post("/api/meet/leave")
    async def meet_leave(t: str = ""):
        """The page calls this when its call ends: take the bot out of the meeting."""
        mid = tokens.check(t)
        if not mid:
            raise HTTPException(status_code=403, detail="bad token")
        return {"ok": await leave_meeting(mid)}

    @app.post("/api/meet/log")
    async def meet_log(request: Request, t: str = ""):
        """A short event line from the bot's page (connect, accept, errors) for the service log."""
        mid = tokens.check(t)
        if not mid:
            raise HTTPException(status_code=403, detail="bad token")
        try:
            j = json.loads((await request.body())[:2000] or b"{}")
        except ValueError:
            j = {}
        log.info("meeting %s page: %s %s", mid, str(j.get("ev", ""))[:40], str(j.get("detail", ""))[:300])
        return {"ok": True}

    async def leave_meeting(mid: str) -> bool:
        rec = meetings.by_mid.get(mid)
        if not rec or rec["left"] or not rec["bot_id"] or not recall_key:
            return False
        rec["left"] = True
        ok = await recall.leave(rec["bot_id"])
        log.info("meeting %s: bot %s leave -> %s", mid, rec["bot_id"], ok)
        return ok

    app.state.leave_meeting = leave_meeting

    @app.post("/api/meet/join")
    async def meet_join(request: Request):
        await require_admin(request)
        body = await request.json()
        url = str(body.get("meeting_url", "")).strip()
        if not MEETING_URL_RX.match(url):
            raise HTTPException(status_code=400, detail="paste a Zoom, Google Meet, Teams or Webex link")
        if not recall_key:
            raise HTTPException(status_code=503, detail="RECALL_API_KEY is not set")
        creds = await store.load()
        if not creds.can_sign_tokens:
            raise HTTPException(status_code=503, detail="run /api/admin/twilio-setup first")
        if meetings.started_today() >= settings.meeting_max_bots_per_day:
            raise HTTPException(status_code=429, detail="daily meeting cap reached")
        mid = secrets.token_urlsafe(9)
        rec = meetings.add(mid, url)
        ttl = settings.meeting_max_minutes * 60 + 1800
        page = f"{base_url_for(request)}/meet/page?t={tokens.make(mid, ttl)}"
        res = await recall.create_bot(url, page, bot_name, mid)
        if res.get("error"):
            meetings.by_mid.pop(mid, None)
            return JSONResponse({"error": "recall", "status": res["error"], "detail": res.get("detail", "")},
                                status_code=502)
        rec["bot_id"] = res["bot_id"]
        log.info("meeting %s: bot %s for %s", mid, rec["bot_id"], re.sub(r"\?.*", "", url))
        return {"ok": True, "mid": mid, "bot_id": rec["bot_id"]}

    @app.get("/api/meet/status")
    async def meet_status(request: Request, bot: str = ""):
        await require_admin(request)
        if bot:
            return await recall.status(bot)
        return {"meetings": list(meetings.by_mid.values())[-10:]}

    @app.post("/api/meet/stop")
    async def meet_stop(request: Request):
        await require_admin(request)
        body = await request.json()
        mid = str(body.get("mid", ""))
        if mid in meetings.by_mid:
            return {"ok": await leave_meeting(mid)}
        bot_id = str(body.get("bot_id", ""))
        return {"ok": bool(bot_id) and await recall.leave(bot_id)}

    @app.post("/api/admin/twilio-setup")
    async def twilio_setup(request: Request):
        """One-time setup: the Voice SDK API Key and the TwiML App, saved to Secret Manager.

        Two ways to authenticate, both proven against Twilio itself (so only the account owner can do it):
          * header x-twilio-auth-token: the account's Auth Token. The server creates the API Key and the
            TwiML App, and keeps the Auth Token (which also turns on X-Twilio-Signature checks); or
          * JSON body {"api_key_sid", "api_key_secret"}: an API Key the owner created with the Twilio REST
            API. The server checks it works for TWILIO_ACCOUNT_SID and creates the TwiML App with it.
        """
        creds = await store.load(force=True)
        account = creds.account_sid
        if not re.fullmatch(r"AC[0-9a-f]{32}", account or ""):
            raise HTTPException(status_code=503, detail="TWILIO_ACCOUNT_SID is not set")
        token = request.headers.get("x-twilio-auth-token", "").strip()
        try:
            body = await request.json()
        except ValueError:
            body = {}
        body = body if isinstance(body, dict) else {}
        new = TwilioCreds(account_sid=account, auth_token=creds.auth_token, api_key_sid=creds.api_key_sid,
                          api_key_secret=creds.api_key_secret, app_sid=creds.app_sid)
        created_key = False
        if token:
            admin = TwilioRest(account, account, token, twilio_transport)
            if not await admin.account_ok():
                raise HTTPException(status_code=401, detail="Twilio rejected that auth token")
            new.auth_token = token
            if request.query_params.get("force") == "1" or not (new.api_key_sid and new.api_key_secret):
                new.api_key_sid, new.api_key_secret = await admin.create_api_key(KEY_NAME)
                created_key = True
        elif body.get("api_key_sid") and body.get("api_key_secret"):
            sid, secret = str(body["api_key_sid"]).strip(), str(body["api_key_secret"]).strip()
            admin = TwilioRest(account, sid, secret, twilio_transport)
            probe = await admin.request("GET", "/Applications.json?PageSize=1")
            if not re.fullmatch(r"SK[0-9a-f]{32}", sid) or probe.status_code != 200:
                raise HTTPException(status_code=401, detail="Twilio rejected that API key")
            new.api_key_sid, new.api_key_secret = sid, secret
        else:
            raise HTTPException(status_code=401, detail="send x-twilio-auth-token or an API key")
        new.app_sid = await admin.ensure_twiml_app(APP_NAME, f"{base_url_for(request)}/twiml/meet")
        saved = await store.save(new)
        if not saved and store.secret_name:
            log.warning("twilio setup: secret not saved; credentials live in memory only until restart")
        return {"ok": True, "saved": saved, "created_key": created_key, **new.public()}

    @app.get("/api/meet/health")
    async def meet_health():
        creds = await store.load()
        return {"recall": bool(recall_key), "admin": bool(admin_code), **creds.public(),
                "meetings_today": meetings.started_today()}
