import xml.etree.ElementTree as ET

import pytest
from fastapi.testclient import TestClient

from berel_phone.config import Settings
from berel_phone.main import create_app
from berel_phone.twiml import build_twiml
from conftest import FakeFactory


def test_twiml_structure():
    s = Settings(auto_detect_language=False, welcome_greeting='Shalom & "welcome"')
    xml = build_twiml("wss://berel.example.com/ws", s)
    assert xml.startswith('<?xml version="1.0" encoding="UTF-8"?>')
    root = ET.fromstring(xml.split("?>", 1)[1])
    assert root.tag == "Response"
    relay = root.find("Connect/ConversationRelay")
    assert relay is not None
    assert relay.get("url") == "wss://berel.example.com/ws"
    assert relay.get("welcomeGreeting") == 'Shalom & "welcome"'  # escaped and round-trips
    assert relay.get("ttsProvider") == "Google"
    assert relay.get("voice") == "en-US-Chirp3-HD-Charon"
    assert relay.get("language") == "en-US"
    assert relay.get("interruptible") == "any"
    assert relay.get("dtmfDetection") == "true"
    langs = {l.get("code"): l.attrib for l in relay.findall("Language")}
    assert set(langs) == {"en-US", "he-IL", "de-DE"}   # de-DE = recognizer for Yiddish callers
    assert langs["he-IL"]["voice"] == "he-IL-Wavenet-D"
    assert langs["he-IL"]["ttsProvider"] == "Google"
    assert langs["he-IL"]["transcriptionProvider"] == "Deepgram"


def test_twiml_without_hebrew():
    xml = build_twiml("wss://x.example/ws", Settings(auto_detect_language=False, enable_hebrew=False, enable_yiddish=False))
    relay = ET.fromstring(xml.split("?>", 1)[1]).find("Connect/ConversationRelay")
    assert [l.get("code") for l in relay.findall("Language")] == ["en-US"]


def test_twiml_requires_wss():
    with pytest.raises(ValueError):
        build_twiml("ws://insecure.example/ws", Settings(auto_detect_language=False))


def test_twiml_endpoint_and_health(settings, fake_sefaria):
    app = create_app(settings, FakeFactory([]), fake_sefaria)
    c = TestClient(app)
    r = c.post("/twiml", data={"CallSid": "CA123", "From": "+15550100"})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("application/xml")
    assert 'url="wss://berel.example.com/ws"' in r.text
    h = c.get("/health").json()
    assert h["ok"] is True and h["signature_validation"] is False
