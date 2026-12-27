"""Meeting Berel: name detection, meeting session behaviour, TwiML, tokens, join + setup endpoints."""
import asyncio
import base64
import hashlib
import hmac
import json
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from berel_phone.llm import TextDelta, ToolCall
from berel_phone.main import create_app
from berel_phone.meet_session import MEETING_GOODBYE, MeetingSession, source_card, strip_name, NAME_RX
from berel_phone.tools import SefariaTools
from berel_phone.twilio_api import TwilioCreds, TwilioStore, voice_access_token
from conftest import FakeConversation, FakeFactory

ACC = "AC" + "0" * 32
TOKEN = "test-auth-token-placeholder"


def creds(**kw):
    base = dict(account_sid=ACC, auth_token="", api_key_sid="SK" + "1" * 32,
                api_key_secret="sk-secret-placeholder", app_sid="AP" + "2" * 32)
    base.update(kw)
    return TwilioCreds(**base)


class MemStore(TwilioStore):
    def __init__(self, c):
        super().__init__(secret_name="")
        self.creds = c
        self.saved = []

    async def load(self, force=False):
        return self.creds

    async def save(self, c):
        self.creds = c
        self.saved.append(c)
        return True


# ---------- names ----------
@pytest.mark.parametrize("text,named,rest", [
    ("Berel, what is this week's parsha?", True, "what is this week's parsha?"),
    ("Barrel what does Rashi say", True, "what does Rashi say"),
    ("בערל, מה הפרשה?", True, "מה הפרשה?"),
    ("Berel?", True, ""),
    ("So what does the Gemara say", False, None),
])
def test_name_detection(text, named, rest):
    assert bool(NAME_RX.search(text)) is named
    if named:
        assert strip_name(text) == rest


# ---------- session ----------
class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make_session(fake_sefaria, scripts, notes, sent, left):
    conv = FakeConversation(scripts)

    async def send(m):
        sent.append(m)

    async def notify(m):
        notes.append(m)

    async def on_leave(mid):
        left.append(mid)

    clock = Clock()
    s = MeetingSession(send, conv, SefariaTools(fake_sefaria), hebrew_enabled=False, end_call_delay_s=0.01,
                       notify=notify, on_leave=on_leave, clock=clock)
    return s, conv, clock


def prompt(text):
    return json.dumps({"type": "prompt", "voicePrompt": text, "last": True})


async def settle(s):
    if s.task:
        await s.task
    await asyncio.sleep(0.02)


async def test_meeting_listens_quietly_then_answers_with_context(fake_sefaria):
    notes, sent, left = [], [], []
    s, conv, _ = make_session(fake_sefaria, [[TextDelta("This week is Vayigash.")]], notes, sent, left)
    await s.handle(json.dumps({"type": "setup", "callSid": "CA1", "customParameters": {"mid": "m1"}}))
    await s.handle(prompt("I think we should start with the Mishnah."))
    await s.handle(prompt("Okay, sounds good."))
    assert conv.user_turns == [] and not [m for m in sent if m["type"] == "text"]
    await s.handle(prompt("Berel, what's this week's parsha?"))
    await settle(s)
    turn = conv.user_turns[0]
    assert "start with the Mishnah" in turn and "[Said to you now] Berel, what's this week's parsha?" in turn
    assert "Vayigash" in "".join(m.get("token", "") for m in sent)
    assert any(n.get("t") == "state" and n.get("s") == "thinking" for n in notes)
    assert any(n.get("t") == "said" for n in notes)


async def test_name_alone_says_yes_then_next_words_are_the_question(fake_sefaria):
    notes, sent, left = [], [], []
    s, conv, clock = make_session(fake_sefaria, [[TextDelta("Rashi says...")]], notes, sent, left)
    await s.handle(prompt("Berel?"))
    assert sent[-1]["token"] == "Yes?"
    clock.t += 4
    await s.handle(prompt("What does Rashi say on the first posuk?"))
    await settle(s)
    assert conv.user_turns and "Rashi" in conv.user_turns[0]
    # much later, unaddressed talk is not for him
    clock.t += 120
    await s.handle(prompt("Can you pass the salt"))
    assert len(conv.user_turns) == 1


async def test_followup_right_after_answer_goes_to_him(fake_sefaria):
    notes, sent, left = [], [], []
    s, conv, clock = make_session(fake_sefaria, [[TextDelta("Here it is.")], [TextDelta("Tosfos asks...")]],
                                  notes, sent, left)
    await s.handle(prompt("Berel, open Brachos 2a"))
    await settle(s)
    clock.t += 5
    await s.handle(prompt("And what about Tosfos there?"))
    await settle(s)
    assert len(conv.user_turns) == 2


async def test_source_card_is_pushed_to_page(fake_sefaria):
    notes, sent, left = [], [], []
    script = [ToolCall("get_text", {"ref": "Brachos 2a:1"}), TextDelta("It's on my screen.")]
    s, conv, _ = make_session(fake_sefaria, [script], notes, sent, left)
    await s.handle(json.dumps({"type": "setup", "callSid": "CA1", "customParameters": {"mid": "m1"}}))
    await s.handle(prompt("Berel, show us the first Mishnah in Brachos"))
    await settle(s)
    cards = [n for n in notes if n.get("t") == "card"]
    assert cards and cards[0]["ref"] == "Berakhot 2a:1" and "שמע" in cards[0]["he"]
    assert len(json.dumps(cards[0], ensure_ascii=True)) < 4000


def test_copyrighted_translation_is_not_shown():
    card = source_card({"ok": True, "ref": "X 1", "hebrew": "א ב", "english": "text",
                        "english_license": "Copyright: Some Press"})
    assert "en" not in card and "lock" in card and card["he"]
    card = source_card({"ok": True, "ref": "Mishnah Berakhot 1:1", "hebrew": "מאימתי", "hebrew_license": "Copyright",
                        "english": "From when", "english_license": "CC-BY-NC"})
    assert "he" not in card and card["en"] == "From when" and card["lock"].startswith("Hebrew edition")


async def test_stop_and_leave(fake_sefaria):
    notes, sent, left = [], [], []
    long = [TextDelta("A long answer. ")] + [("sleep", 0.05), TextDelta("more. ")] * 30
    s, conv, _ = make_session(fake_sefaria, [long], notes, sent, left)
    await s.handle(json.dumps({"type": "setup", "callSid": "CA1", "customParameters": {"mid": "m9"}}))
    await s.handle(prompt("Berel, explain the sugya"))
    await asyncio.sleep(0.12)
    await s.handle(prompt("Wait, wait."))
    await asyncio.sleep(0.02)
    assert conv.cancelled
    await s.handle(prompt("Berel, please leave the meeting"))
    texts = [m for m in sent if m["type"] == "text"]
    assert texts[-1]["token"] == MEETING_GOODBYE["en"]
    assert sent[-1]["type"] == "end" and left == ["m9"]


# ---------- HTTP ----------
def recall_transport(calls):
    def handler(req: httpx.Request):
        calls.append(req)
        if req.method == "POST" and req.url.path.endswith("/bot/"):
            return httpx.Response(201, json={"id": "bot-123"})
        if req.url.path.endswith("/leave_call/"):
            return httpx.Response(200, json={})
        return httpx.Response(200, json={"status_changes": [{"code": "in_call_recording", "created_at": "x"}]})
    return httpx.MockTransport(handler)


@pytest.fixture
def meet_app(settings, fake_sefaria, monkeypatch):
    monkeypatch.setenv("ADMIN_CODE", "admin-placeholder")
    monkeypatch.setenv("RECALL_API_KEY", "recall-placeholder")
    calls = []
    store = MemStore(creds())
    app = create_app(settings, FakeFactory([[TextDelta("Okay.")]]), fake_sefaria, twilio_store=store,
                     recall_transport=recall_transport(calls))
    return TestClient(app), app, calls, store


def test_join_requires_admin_and_creates_bot(meet_app):
    c, app, calls, _ = meet_app
    assert c.post("/api/meet/join", json={"meeting_url": "https://meet.google.com/abc-defg-hij"}).status_code == 401
    r = c.post("/api/meet/join", json={"meeting_url": "https://meet.google.com/abc-defg-hij"},
               headers={"x-admin-code": "admin-placeholder"})
    assert r.status_code == 200 and r.json()["bot_id"] == "bot-123"
    body = json.loads(calls[0].content)
    assert body["bot_name"] == "Berel" and body["variant"]["google_meet"] == "web_4_core"
    page = body["output_media"]["camera"]["config"]["url"]
    assert page.startswith("https://berel.example.com/meet/page?t=")
    t = parse_qs(urlsplit(page).query)["t"][0]
    # the page loads, gets a Voice SDK token, and its call gets meeting TwiML
    assert c.get("/meet/page", params={"t": t}).status_code == 200
    assert c.get("/meet/page", params={"t": t + "x"}).status_code == 403
    tok = c.get("/api/meet/token", params={"t": t}).json()["token"]
    head, payload, sig = tok.split(".")
    pad = lambda s: s + "=" * (-len(s) % 4)  # noqa: E731
    good = base64.urlsafe_b64encode(hmac.new(b"sk-secret-placeholder", f"{head}.{payload}".encode(),
                                             hashlib.sha256).digest()).rstrip(b"=").decode()
    assert sig == good
    grants = json.loads(base64.urlsafe_b64decode(pad(payload)))["grants"]
    assert grants["voice"]["outgoing"]["application_sid"] == "AP" + "2" * 32
    xml = c.post("/twiml/meet", data={"t": t, "CallSid": "CA5"}).text
    assert 'url="wss://berel.example.com/ws/meet"' in xml and '<Parameter name="mid"' in xml
    assert "welcomeGreeting" not in xml and 'interruptible="speech"' in xml
    assert "<Reject" in c.post("/twiml/meet", data={"t": "nope"}).text
    # bad links are refused
    r = c.post("/api/meet/join", json={"meeting_url": "https://evil.example.com/x"},
               headers={"x-admin-code": "admin-placeholder"})
    assert r.status_code == 400


def test_twilio_setup_creates_key_and_app(settings, fake_sefaria, monkeypatch):
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path))
        if req.url.path.endswith(f"/Accounts/{ACC}.json"):
            ok = req.headers.get("authorization") == "Basic " + base64.b64encode(f"{ACC}:{TOKEN}".encode()).decode()
            return httpx.Response(200 if ok else 401, json={})
        if req.url.path.endswith("/Keys.json"):
            return httpx.Response(201, json={"sid": "SK" + "9" * 32, "secret": "new-secret-placeholder"})
        if req.url.path.endswith("/Applications.json") and req.method == "GET":
            return httpx.Response(200, json={"applications": []})
        if req.url.path.endswith("/Applications.json"):
            return httpx.Response(201, json={"sid": "AP" + "8" * 32})
        return httpx.Response(404, json={})

    store = MemStore(TwilioCreds(account_sid=ACC))
    app = create_app(settings, FakeFactory([]), fake_sefaria, twilio_store=store,
                     twilio_transport=httpx.MockTransport(handler))
    c = TestClient(app)
    assert c.post("/api/admin/twilio-setup", headers={"x-twilio-auth-token": "wrong"}).status_code == 401
    r = c.post("/api/admin/twilio-setup", headers={"x-twilio-auth-token": TOKEN})
    j = r.json()
    assert r.status_code == 200 and j["voice_sdk_ready"] and j["app_sid"] == "AP" + "8" * 32
    assert "secret" not in json.dumps(j).lower().replace("api_key_sid", "")
    assert store.creds.auth_token == TOKEN and store.creds.api_key_secret == "new-secret-placeholder"
    # once saved, the auth token turns on signature validation for the phone line too
    assert c.post("/twiml", data={"CallSid": "CA1"}).status_code == 403


def test_access_token_shape():
    tok = voice_access_token(ACC, "SKx", "s", "berel-meet-1", "APx", ttl=60, now=100)
    head = json.loads(base64.urlsafe_b64decode(tok.split(".")[0] + "=="))
    assert head["cty"] == "twilio-fpa;v=1" and head["alg"] == "HS256"


def test_twilio_setup_with_api_key(settings, fake_sefaria):
    key, secret = "SK" + "7" * 32, "key-secret-placeholder"

    def handler(req: httpx.Request):
        ok = req.headers.get("authorization") == "Basic " + base64.b64encode(f"{key}:{secret}".encode()).decode()
        if not ok:
            return httpx.Response(401, json={})
        if req.url.path.endswith("/Applications.json") and req.method == "GET":
            return httpx.Response(200, json={"applications": [{"sid": "AP" + "6" * 32, "friendly_name": "Berel Meeting (Conversation Relay)",
                                                               "voice_url": "https://berel.example.com/twiml/meet"}]})
        return httpx.Response(404, json={})

    store = MemStore(TwilioCreds(account_sid=ACC))
    c = TestClient(create_app(settings, FakeFactory([]), fake_sefaria, twilio_store=store,
                              twilio_transport=httpx.MockTransport(handler)))
    assert c.post("/api/admin/twilio-setup", json={"api_key_sid": key, "api_key_secret": "bad"}).status_code == 401
    r = c.post("/api/admin/twilio-setup", json={"api_key_sid": key, "api_key_secret": secret})
    assert r.status_code == 200 and r.json()["app_sid"] == "AP" + "6" * 32 and store.creds.api_key_secret == secret
    # the saved key now also works as an admin credential
    assert c.get("/api/meet/status", headers={"x-twilio-api-key": f"{key}:{secret}"}).status_code == 200
    assert c.get("/api/meet/status", headers={"x-twilio-api-key": f"{key}:nope"}).status_code == 401
