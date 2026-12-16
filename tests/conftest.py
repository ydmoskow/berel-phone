import asyncio
import json
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from berel_phone.config import Settings  # noqa: E402
from berel_phone.llm import TextDelta, ToolCall  # noqa: E402
from berel_phone.sefaria import SefariaClient  # noqa: E402


class FakeConversation:
    """Scripted stand-in for GeminiConversation. Each reply script is a list of events;
    ("sleep", seconds) entries slow the stream down so interrupts can land mid-reply."""

    def __init__(self, scripts):
        self.scripts = list(scripts)
        self.user_turns = []
        self.tool_results = []
        self.interrupted_with = []
        self.notes = []
        self.cancelled = False

    async def stream_reply(self, user_text, execute_tool):
        self.user_turns.append(user_text)
        script = self.scripts.pop(0) if self.scripts else [TextDelta("Okay.")]
        try:
            for ev in script:
                if isinstance(ev, tuple) and ev[0] == "sleep":
                    await asyncio.sleep(ev[1])
                    continue
                yield ev
                if isinstance(ev, ToolCall):
                    self.tool_results.append((ev.name, await execute_tool(ev.name, ev.args)))
        except asyncio.CancelledError:
            self.cancelled = True
            raise

    def mark_interrupted(self, spoken_text):
        self.interrupted_with.append(spoken_text)

    def add_note(self, text):
        self.notes.append(text)


class FakeFactory:
    def __init__(self, scripts):
        self.conversation = FakeConversation(scripts)
        self.system_prompts = []

    def new_conversation(self, system_prompt):
        self.system_prompts.append(system_prompt)
        return self.conversation


def fake_sefaria_handler(request: httpx.Request) -> httpx.Response:
    path = request.url.path
    if path.startswith("/api/v3/texts/"):
        if "Nonexistent" in path:
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={
            "ref": "Berakhot 2a:1", "heRef": "ברכות ב׳ א:א׳",
            "versions": [
                {"language": "en", "versionTitle": "Test EN", "text": "From when does one recite <b>Shema</b> in the evening? " + "x " * 2000},
                {"language": "he", "versionTitle": "Test HE", "text": "מאימתי קורין את שמע בערבין"},
            ],
        })
    if path == "/api/search-wrapper":
        return httpx.Response(200, json={"hits": {"hits": [
            {"_id": "Genesis 1:1 (Tanakh [he])", "highlight": {"exact": ["<b>בראשית</b> ברא"]}},
        ]}})
    if path.startswith("/api/links/"):
        return httpx.Response(200, json=[
            {"ref": "Rashi on Genesis 1:1:1", "category": "Commentary", "collectiveTitle": {"en": "Rashi"}},
            {"ref": "Rashi on Genesis 1:1:2", "category": "Commentary", "collectiveTitle": {"en": "Rashi"}},
            {"ref": "Shabbat 88a", "category": "Talmud", "collectiveTitle": {"en": "Talmud"}},
        ])
    if path == "/api/calendars":
        return httpx.Response(200, json={"calendar_items": [
            {"title": {"en": "Parashat Hashavua"}, "displayValue": {"en": "Vayigash"}, "ref": "Genesis 44:18-47:27"},
        ]})
    if path.startswith("/api/name/"):
        return httpx.Response(200, json={"is_ref": False, "completion_objects": [{"title": "Ketubot", "key": "Ketubot", "type": "ref"}]})
    return httpx.Response(404, json={})


@pytest.fixture
def requests_seen():
    return []


@pytest.fixture
def fake_sefaria(requests_seen):
    def handler(request):
        requests_seen.append(request)
        return fake_sefaria_handler(request)
    return SefariaClient(api_key="test-key-placeholder", transport=httpx.MockTransport(handler))


@pytest.fixture
def settings():
    return Settings(public_base_url="https://berel.example.com", twilio_auth_token="",
                    gemini_api_key="", end_call_delay_s=0.05,
                    auto_detect_language=False)


def drain_until_last(ws, limit=50):
    """Receive messages until a text message with last=true arrives. Returns all messages."""
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if m.get("type") == "text" and m.get("last"):
            return msgs
    raise AssertionError(f"no last=true message in {msgs}")


def setup_msg():
    return json.dumps({"type": "setup", "sessionId": "VX00000000000000000000000000000000",
                       "callSid": "CA00000000000000000000000000000000", "from": "+15550100",
                       "to": "+15550101", "direction": "inbound", "customParameters": {}})
