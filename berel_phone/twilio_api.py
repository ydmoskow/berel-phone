"""Twilio credentials for Meeting Berel, Twilio REST helpers, and Voice SDK access tokens.

Meeting Berel needs, besides the phone line's Auth Token:
  * an API Key SID + Secret, to sign Voice SDK Access Tokens for the meeting webpage, and
  * a TwiML App whose Voice URL is POST /twiml/meet (the Voice SDK calls that app).

They come from environment variables (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_API_KEY_SID,
TWILIO_API_KEY_SECRET, TWILIO_TWIML_APP_SID) or, on Google Cloud Run, from one JSON secret in Secret
Manager (TWILIO_CONFIG_SECRET, read and written with the service account through the metadata server).
POST /api/admin/twilio-setup creates the key and the app with the Twilio REST API and saves them there,
so no secret ever passes through a terminal or the repository.

Access Token format: https://www.twilio.com/docs/iam/access-tokens (HS256 JWT, cty "twilio-fpa;v=1",
grants.voice.outgoing.application_sid).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import time
from dataclasses import asdict, dataclass

import httpx
from urllib.parse import quote

log = logging.getLogger("berel.twilio")

API = "https://api.twilio.com/2010-04-01"
METADATA = "http://metadata.google.internal/computeMetadata/v1"
SECRETS = "https://secretmanager.googleapis.com/v1"


@dataclass
class TwilioCreds:
    account_sid: str = ""
    auth_token: str = ""
    api_key_sid: str = ""
    api_key_secret: str = ""
    app_sid: str = ""

    @property
    def can_sign_tokens(self) -> bool:
        return bool(self.account_sid and self.api_key_sid and self.api_key_secret and self.app_sid)

    def public(self) -> dict:
        """Safe to show: SIDs only, never secrets."""
        return {"account": bool(self.account_sid), "auth_token": bool(self.auth_token),
                "api_key_sid": self.api_key_sid, "app_sid": self.app_sid,
                "voice_sdk_ready": self.can_sign_tokens}


class TwilioStore:
    """Holds the current Twilio credentials: env first, then the Secret Manager JSON fills the gaps."""

    def __init__(self, env_auth_token: str = "", secret_name: str | None = None,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.env = TwilioCreds(
            account_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
            auth_token=env_auth_token or os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
            api_key_sid=os.getenv("TWILIO_API_KEY_SID", "").strip(),
            api_key_secret=os.getenv("TWILIO_API_KEY_SECRET", "").strip(),
            app_sid=os.getenv("TWILIO_TWIML_APP_SID", "").strip(),
        )
        self.secret_name = (os.getenv("TWILIO_CONFIG_SECRET", "") if secret_name is None else secret_name).strip()
        self.creds = TwilioCreds(**asdict(self.env))
        self._loaded_at = 0.0
        self._transport = transport
        self._project = os.getenv("GOOGLE_CLOUD_PROJECT", "").strip()

    # ---- Secret Manager (Cloud Run service account via the metadata server) ----
    async def _gcp_token(self, c: httpx.AsyncClient) -> str:
        r = await c.get(f"{METADATA}/instance/service-accounts/default/token",
                        headers={"Metadata-Flavor": "Google"})
        r.raise_for_status()
        return r.json()["access_token"]

    async def _project_id(self, c: httpx.AsyncClient) -> str:
        if not self._project:
            r = await c.get(f"{METADATA}/project/project-id", headers={"Metadata-Flavor": "Google"})
            r.raise_for_status()
            self._project = r.text.strip()
        return self._project

    def _merge(self, data: dict) -> None:
        c = TwilioCreds(**asdict(self.env))
        for k in asdict(c):
            if not getattr(c, k) and data.get(k):
                setattr(c, k, str(data[k]))
        self.creds = c

    async def load(self, force: bool = False) -> TwilioCreds:
        """Refresh from Secret Manager at most once a minute (or when forced)."""
        if not self.secret_name or (not force and time.monotonic() - self._loaded_at < 60):
            return self.creds
        self._loaded_at = time.monotonic()
        try:
            async with httpx.AsyncClient(timeout=8, transport=self._transport) as c:
                tok, proj = await self._gcp_token(c), await self._project_id(c)
                r = await c.get(f"{SECRETS}/projects/{proj}/secrets/{self.secret_name}/versions/latest:access",
                                headers={"Authorization": f"Bearer {tok}"})
                if r.status_code == 404:
                    return self.creds  # no version saved yet
                r.raise_for_status()
                data = json.loads(base64.b64decode(r.json()["payload"]["data"]).decode("utf-8"))
                self._merge(data)
        except Exception as exc:  # noqa: BLE001 - local runs have no metadata server
            log.info("twilio config secret not loaded: %s", type(exc).__name__)
        return self.creds

    async def save(self, creds: TwilioCreds) -> bool:
        self.creds = creds
        if not self.secret_name:
            return False
        try:
            async with httpx.AsyncClient(timeout=8, transport=self._transport) as c:
                tok, proj = await self._gcp_token(c), await self._project_id(c)
                payload = base64.b64encode(json.dumps(asdict(creds)).encode("utf-8")).decode("ascii")
                r = await c.post(f"{SECRETS}/projects/{proj}/secrets/{self.secret_name}:addVersion",
                                 headers={"Authorization": f"Bearer {tok}"},
                                 json={"payload": {"data": payload}})
                if r.status_code >= 300:
                    log.warning("saving twilio config secret failed: HTTP %s", r.status_code)
                    return False
                self._loaded_at = time.monotonic()
                return True
        except Exception as exc:  # noqa: BLE001
            log.warning("saving twilio config secret failed: %s", type(exc).__name__)
            return False


# ---- Twilio REST ----
class TwilioRest:
    def __init__(self, account_sid: str, username: str, password: str,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.account_sid = account_sid
        self._auth = (username, password)
        self._transport = transport

    @classmethod
    def from_creds(cls, c: TwilioCreds, transport=None) -> "TwilioRest":
        if c.api_key_sid and c.api_key_secret:
            return cls(c.account_sid, c.api_key_sid, c.api_key_secret, transport)
        return cls(c.account_sid, c.account_sid, c.auth_token, transport)

    async def request(self, method: str, path: str, data: dict | None = None) -> httpx.Response:
        url = path if path.startswith("http") else f"{API}/Accounts/{self.account_sid}{path}"
        async with httpx.AsyncClient(timeout=15, auth=self._auth, transport=self._transport) as c:
            return await c.request(method, url, data=data)

    async def account_ok(self) -> bool:
        r = await self.request("GET", ".json")
        return r.status_code == 200

    async def create_api_key(self, name: str) -> tuple[str, str]:
        r = await self.request("POST", "/Keys.json", {"FriendlyName": name})
        r.raise_for_status()
        j = r.json()
        return j["sid"], j["secret"]

    async def delete_api_key(self, sid: str) -> None:
        await self.request("DELETE", f"/Keys/{sid}.json")

    async def ensure_twiml_app(self, name: str, voice_url: str) -> str:
        """Find the TwiML App by name (update its Voice URL) or create it."""
        r = await self.request("GET", f"/Applications.json?FriendlyName={quote(name)}")
        r.raise_for_status()
        for app in r.json().get("applications", []):
            if app.get("friendly_name") == name:
                if app.get("voice_url") != voice_url:
                    u = await self.request("POST", f"/Applications/{app['sid']}.json",
                                           {"VoiceUrl": voice_url, "VoiceMethod": "POST"})
                    u.raise_for_status()
                return app["sid"]
        r = await self.request("POST", "/Applications.json",
                               {"FriendlyName": name, "VoiceUrl": voice_url, "VoiceMethod": "POST"})
        r.raise_for_status()
        return r.json()["sid"]

    async def send_user_message(self, call_sid: str, content: dict) -> bool:
        """Voice SDK Call Message Events: a JSON message to the SDK end of an active call."""
        r = await self.request("POST", f"/Calls/{call_sid}/UserDefinedMessages.json",
                               {"Content": json.dumps(content, ensure_ascii=True)})  # Twilio turned raw Hebrew into "?"
        if r.status_code >= 300:
            log.info("user defined message failed: HTTP %s %s", r.status_code, r.text[:160])
        return r.status_code < 300


# ---- Access Token (JWT) ----
def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def voice_access_token(account_sid: str, api_key_sid: str, api_key_secret: str, identity: str,
                       app_sid: str, ttl: int = 3600, params: dict | None = None,
                       now: int | None = None) -> str:
    """A Voice SDK Access Token that may only place calls to one TwiML App (no incoming calls)."""
    now = int(now if now is not None else time.time())
    header = {"typ": "JWT", "alg": "HS256", "cty": "twilio-fpa;v=1"}
    outgoing: dict = {"application_sid": app_sid}
    if params:
        outgoing["params"] = params
    payload = {
        "jti": f"{api_key_sid}-{now}",
        "iss": api_key_sid,
        "sub": account_sid,
        "iat": now,
        "nbf": now,
        "exp": now + ttl,
        "grants": {"identity": identity, "voice": {"outgoing": outgoing, "incoming": {"allow": False}}},
    }
    signing = _b64url(json.dumps(header, separators=(",", ":")).encode()) + "." + \
        _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = hmac.new(api_key_secret.encode(), signing.encode(), hashlib.sha256).digest()
    return signing + "." + _b64url(sig)
