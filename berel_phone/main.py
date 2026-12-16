"""FastAPI app: POST /twiml, GET /health, WS /ws.

Run locally:  uvicorn berel_phone.main:app --port 8080
"""
from __future__ import annotations

import logging
import os
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, PlainTextResponse, Response

from .config import Settings
from .languages import YI, build_modes
from .llm import GeminiFactory, LLMFactory
from .prompts import build_system_prompt
from .security import validate_signature
from .sefaria import SefariaClient
from .session import CallSession
from .tools import TOOL_DECLARATIONS, SefariaTools
from .twiml import build_twiml

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("berel")


def _external_url(scope_url: str, headers, settings: Settings, scheme: str) -> str:
    """The URL Twilio used, for signature checks. Prefer PUBLIC_BASE_URL (Cloud Run / ngrok)."""
    parts = urlsplit(scope_url)
    if settings.public_base_url:
        base = urlsplit(settings.public_base_url)
        host = base.netloc
    else:
        host = headers.get("x-forwarded-host") or headers.get("host") or parts.netloc
    return urlunsplit((scheme, host, parts.path, parts.query, ""))


def create_app(
    settings: Settings | None = None,
    llm_factory: LLMFactory | None = None,
    sefaria: SefariaClient | None = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    app = FastAPI(title="Berel Phone", version="0.1.0")
    app.state.settings = settings
    app.state.sefaria = sefaria or SefariaClient(
        settings.sefaria_base_url, settings.sefaria_api_key, settings.sefaria_diaspora
    )
    app.state.llm_factory = llm_factory
    modes = build_modes(settings)

    if not settings.twilio_auth_token:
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
                "signature_validation": bool(settings.twilio_auth_token)}

    def ws_url_for(request: Request) -> str:
        if settings.public_base_url:
            host = urlsplit(settings.public_base_url).netloc
        else:
            host = request.headers.get("x-forwarded-host") or request.headers.get("host")
        return f"wss://{host}/ws"

    @app.post("/twiml")
    async def twiml(request: Request):
        body = (await request.body()).decode("utf-8", "replace")
        params = parse_qsl(body, keep_blank_values=True)
        if settings.twilio_auth_token:
            url = _external_url(str(request.url), request.headers, settings, "https")
            ok = validate_signature(settings.twilio_auth_token, request.headers.get("x-twilio-signature"),
                                    [url], params)
            if not ok:
                log.warning("rejected /twiml: bad X-Twilio-Signature (url=%s)", url)
                return PlainTextResponse("invalid signature", status_code=403)
        xml = build_twiml(ws_url_for(request), settings)
        return Response(content=xml, media_type="application/xml")

    @app.websocket("/ws")
    async def ws(websocket: WebSocket):
        if settings.twilio_auth_token:
            path_url = str(websocket.url)
            urls = [_external_url(path_url, websocket.headers, settings, s) for s in ("wss", "https")]
            if not validate_signature(settings.twilio_auth_token,
                                      websocket.headers.get("x-twilio-signature"), urls):
                log.warning("rejected /ws handshake: bad X-Twilio-Signature")
                await websocket.close(code=1008)
                return
        await websocket.accept()
        conversation = get_llm().new_conversation(build_system_prompt(settings.sefaria_diaspora, modes))

        async def send(msg: dict) -> None:
            await websocket.send_json(msg)

        session = CallSession(send, conversation, SefariaTools(app.state.sefaria),
                              hebrew_enabled=settings.enable_hebrew,
                              end_call_delay_s=settings.end_call_delay_s, modes=modes)
        try:
            while True:
                raw = await websocket.receive_text()
                await session.handle(raw)
        except WebSocketDisconnect:
            log.info("call %s disconnected", session.call_sid)
        finally:
            await session.close()

    @app.exception_handler(RuntimeError)
    async def runtime_error(_request, exc):  # pragma: no cover
        return JSONResponse({"error": str(exc)}, status_code=500)

    return app


app = create_app()
