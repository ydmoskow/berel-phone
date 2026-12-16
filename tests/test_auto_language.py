"""Automatic language detection (Deepgram nova-3 "multi" recognizer)."""
import xml.etree.ElementTree as ET

from berel_phone.config import Settings
from berel_phone.languages import EN, HE, MULTI, YI, build_modes
from berel_phone.prompts import build_system_prompt
from berel_phone.twiml import build_twiml


def relay_of(settings):
    root = ET.fromstring(build_twiml("wss://berel.example.com/ws", settings).split("?>", 1)[1])
    return root.find("Connect/ConversationRelay")


def test_auto_detect_is_default_and_every_mode_hears_multi():
    modes = build_modes(Settings())
    assert {m.stt for m in modes.values()} == {MULTI}
    assert modes[EN].tts == EN and modes[HE].tts == HE and modes[YI].tts == EN


def test_twiml_speaks_english_and_hears_multi():
    relay = relay_of(Settings())
    assert relay.get("language") is None
    assert relay.get("ttsLanguage") == EN and relay.get("transcriptionLanguage") == MULTI
    langs = {l.get("code"): l.attrib for l in relay.findall("Language")}
    assert set(langs) == {EN, HE, MULTI}  # no de-DE needed: multi hears Yiddish too
    m = langs[MULTI]
    assert m["ttsProvider"] == "ElevenLabs" and m["transcriptionProvider"] == "Deepgram"
    assert m["speechModel"] == "nova-3-general" and m["voice"]
    assert "press" not in relay.get("welcomeGreeting")


def test_prompt_follows_language_by_ear_without_menu():
    p = build_system_prompt(False, build_modes(Settings()))
    assert "by ear" in p and "multilingual recognizer" in p
    assert "can also press" not in p


def test_env_switch_off(monkeypatch):
    monkeypatch.setenv("AUTO_DETECT_LANGUAGE", "false")
    s = Settings.from_env()
    assert s.auto_detect_language is False
    assert build_modes(s)[HE].stt == HE
