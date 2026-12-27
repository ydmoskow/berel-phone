"""FastAPI app: POST /twiml, GET /health, WS /ws.

Run locally:  uvicorn berel_phone.main:app --port 8080
"""
from __future__ import annotations

import logging
import os
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from .config import Settings
from .languages import YI, build_modes
from .llm import GeminiFactory, LLMFactory
from .meet_session import MeetingSession
from .meeting import STATIC, install_meeting
from .prompts import build_meeting_prompt, build_system_prompt
from .security import validate_signature
from .sefaria import SefariaClient
from .session import CallSession
from .tools import TOOL_DECLARATIONS, SefariaTools
from .twilio_api import TwilioRest, TwilioStore
from .twiml import build_twiml

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("berel")


def _external_url(scope_url: str, headers, settings: Settings, scheme: str) -> str:
    """The URL Twilio used, for signature checks. Prefer PUBLIC_BASE_URL (Cloud Run / ngrok)."""
    return _external_urls(scope_url, headers, settings, scheme)[0]


def _external_urls(scope_url: str, headers, settings: Settings, scheme: str) -> list[str]:
    """Candidate URLs Twilio may have signed: PUBLIC_BASE_URL's host first, then the Host the request came
    in on (a Cloud Run service answers on two hostnames; the webhook may be set to either)."""
    parts = urlsplit(scope_url)
    hosts = []
    if settings.public_base_url:
        hosts.append(urlsplit(settings.public_base_url).netloc)
    hosts.append(headers.get("x-forwarded-host") or headers.get("host") or parts.netloc)
    return [urlunsplit((scheme, h, parts.path, parts.query, "")) for h in dict.fromkeys(hosts) if h]


def create_app(
    settings: Settings | None = None,
    llm_factory: LLMFactory | None = None,
    sefaria: SefariaClient | None = None,
    twilio_store: TwilioStore | None = None,
    recall_transport=None,
    twilio_transport=None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="Berel Phone", version="0.1.0")
    app.state.settings = settings
    app.state.sefaria = sefaria or SefariaClient(
        settings.sefaria_base_url, settings.sefaria_api_key, settings.sefaria_diaspora
    )
    app.state.llm_factory = llm_factory
    modes = build_modes(settings)

    store = twilio_store or TwilioStore(settings.twilio_auth_token)
    app.state.twilio_store = store

    async def auth_token() -> str:
        """The Auth Token used for X-Twilio-Signature checks: env, or the saved Meeting Berel config."""
        if os.getenv("SIGNATURE_VALIDATION", "").strip().lower() in ("off", "false", "0"):
            return ""
        return (await store.load()).auth_token

    if not settings.twilio_auth_token and not store.secret_name:
        log.warning("!!! TWILIO_AUTH_TOKEN is not set: X-Twilio-Signature validation is DISABLED. "
                    "Anyone can hit /twiml and /ws. Set it before exposing this service. !!!")

    def get_llm() -> LLMFactory:
        if app.state.llm_factory is None:
            if not settings.gemini_api_key:
                raise RuntimeError("GEMINI_API_KEY is not set")
            app.state.llm_factory = GeminiFactory(
                settings.gemini_api_key, settings.gemini_model, TOOL_DECLARATIONS,
                settings.gemini_thinking_level, settings.max_tool_rounds,
            )
        return app.state.llm_factory

    @app.get("/health")
    async def health():
        return {"ok": True, "model": settings.gemini_model, "voice": settings.voice,
                "hebrew": settings.enable_hebrew,
                "yiddish": ({"tts": modes[YI].tts, "stt": modes[YI].stt, "script": modes[YI].script}
                            if YI in modes else False),
                "signature_validation": bool(await auth_token()),
                "meeting": bool((await store.load()).can_sign_tokens)}

    def host_for(request: Request) -> str:
        if settings.public_base_url:
            return urlsplit(settings.public_base_url).netloc
        return request.headers.get("x-forwarded-host") or request.headers.get("host")

    def ws_url_for(request: Request, path: str = "/ws") -> str:
        return f"wss://{host_for(request)}{path}"

    def base_url_for(request: Request) -> str:
        return settings.public_base_url or f"https://{host_for(request)}"

    async def checked_params(request: Request):
        """Form params of a Twilio webhook, or None if X-Twilio-Signature is wrong."""
        body = (await request.body()).decode("utf-8", "replace")
        params = parse_qsl(body, keep_blank_values=True)
        token = await auth_token()
        if token:
            urls = _external_urls(str(request.url), request.headers, settings, "https")
            if not validate_signature(token, request.headers.get("x-twilio-signature"), urls, params):
                log.warning("rejected %s: bad X-Twilio-Signature (url=%s)", request.url.path, urls[0])
                return None
        return params

    @app.post("/twiml")
    async def twiml(request: Request):
        if await checked_params(request) is None:
            return PlainTextResponse("invalid signature", status_code=403)
        xml = build_twiml(ws_url_for(request), settings)
        return Response(content=xml, media_type="application/xml")

    @app.post("/twiml/meet")
    async def twiml_meet(request: Request):
        """Voice URL of the TwiML App the meeting webpage calls with the Voice SDK."""
        params = await checked_params(request)
        if params is None:
            return PlainTextResponse("invalid signature", status_code=403)
        mid = app.state.page_tokens.check(dict(params).get("t", ""))
        if not mid:
            return Response(content='<?xml version="1.0" encoding="UTF-8"?><Response><Reject/></Response>',
                            media_type="application/xml")
        rec = app.state.meetings.by_mid.get(mid)
        if rec is not None:
            rec["call_sid"] = dict(params).get("CallSid", "")
        xml = build_twiml(ws_url_for(request, "/ws/meet"), settings, meeting=True, parameters={"mid": mid})
        return Response(content=xml, media_type="application/xml")

    async def ws_checked(websocket: WebSocket) -> bool:
        token = await auth_token()
        if token:
            urls = [u for s in ("wss", "https") for u in _external_urls(str(websocket.url), websocket.headers, settings, s)]
            if not validate_signature(token, websocket.headers.get("x-twilio-signature"), urls):
                log.warning("rejected %s handshake: bad X-Twilio-Signature", websocket.url.path)
                await websocket.close(code=1008)
                return False
        return True

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if not await ws_checked(websocket):
            return
        await websocket.accept()
        conversation = get_llm().new_conversation(build_system_prompt(settings.sefaria_diaspora, modes))

        async def send(msg: dict) -> None:
            await websocket.send_json(msg)

        session = CallSession(send, conversation, SefariaTools(app.state.sefaria),
                              hebrew_enabled=settings.enable_hebrew,
                              end_call_delay_s=settings.end_call_delay_s, modes=modes)
        await run_session(websocket, session)

    @app.websocket("/ws/meet")
    async def ws_meet(websocket: WebSocket):
        """Conversation Relay session of a Meeting Berel call (see meet_session.py)."""
        if not await ws_checked(websocket):
            return
        await websocket.accept()
        conversation = get_llm().new_conversation(build_meeting_prompt(settings.sefaria_diaspora, modes))

        async def send(msg: dict) -> None:
            await websocket.send_json(msg)

        session: MeetingSession

        async def notify(msg: dict) -> None:
            creds = await store.load()
            if session.call_sid and creds.account_sid:
                await TwilioRest.from_creds(creds, twilio_transport).send_user_message(session.call_sid, msg)

        session = MeetingSession(send, conversation, SefariaTools(app.state.sefaria),
                                 hebrew_enabled=settings.enable_hebrew,
                                 end_call_delay_s=settings.end_call_delay_s, modes=modes,
                                 notify=notify, on_leave=app.state.leave_meeting)
        try:
            await run_session(websocket, session)
        finally:
            rec = app.state.meetings.by_mid.get(session.mid)
            if rec is not None:
                rec["questions"] = session.questions
            log.info("meeting %s call %s ended after %d questions", session.mid, session.call_sid,
                     session.questions)

    async def run_session(websocket: WebSocket, session: CallSession) -> None:
        try:
            while True:
                raw = await websocket.receive_text()
                await session.handle(raw)
        except WebSocketDisconnect:
            log.info("call %s disconnected", session.call_sid)
        finally:
            await session.close()

    install_meeting(app, settings, store, base_url_for,
                    recall_transport=recall_transport, twilio_transport=twilio_transport)
    if STATIC.is_dir():
        app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.exception_handler(RuntimeError)
    async def runtime_error(_request, exc):  # pragma: no cover
        return JSONResponse({"error": str(exc)}, status_code=500)

    return app


app = create_app()
