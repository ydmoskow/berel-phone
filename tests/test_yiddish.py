"""Yiddish as the third language: TwiML, keypad 3, switch_language("yiddish"), prompt rules."""
import json
import xml.etree.ElementTree as ET

from fastapi.testclient import TestClient

from berel_phone.config import DEFAULT_GREETING, Settings, default_greeting
from berel_phone.languages import DE, EN, HE, YI, build_modes, normalize_language
from berel_phone.llm import TextDelta, ToolCall
from berel_phone.main import create_app
from berel_phone.prompts import build_system_prompt
from berel_phone.session import GOODBYE, SWITCHED
from berel_phone.tools import FILLERS, TOOL_DECLARATIONS
from berel_phone.twiml import build_twiml
from conftest import FakeFactory, drain_until_last, setup_msg


def relay_of(settings):
    xml = build_twiml("wss://berel.example.com/ws", settings)
    return ET.fromstring(xml.split("?>", 1)[1]).find("Connect/ConversationRelay")


def prompt(text, lang="en-US"):
    return json.dumps({"type": "prompt", "voicePrompt": text, "lang": lang, "last": True})


def client(settings, fake_sefaria, scripts):
    factory = FakeFactory(scripts)
    return TestClient(create_app(settings, factory, fake_sefaria)), factory


# ---- configuration / TwiML ------------------------------------------------------------------

def test_default_modes_include_yiddish():
    modes = build_modes(Settings(auto_detect_language=False))
    assert set(modes) == {EN, HE, YI}
    yi = modes[YI]
    assert (yi.tts, yi.stt, yi.script, yi.short) == (EN, DE, "latin", "yi")


def test_twiml_declares_german_recognizer_for_yiddish():
    relay = relay_of(Settings(auto_detect_language=False))
    langs = {l.get("code"): l.attrib for l in relay.findall("Language")}
    assert list(langs) == ["en-US", "he-IL", "de-DE"]
    de = langs["de-DE"]
    assert de["transcriptionProvider"] == "Deepgram" and de["speechModel"] == "nova-3-general"
    assert de["ttsProvider"] == "Google" and de["voice"] == "de-DE-Chirp3-HD-Charon"
    # never a made-up "yi" code: Twilio would reject a language no provider supports
    assert not any(code.startswith("yi") for code in langs)
    assert "press" not in relay.get("welcomeGreeting")  # no phone-tree menu


def test_greeting_follows_enabled_languages():
    assert "press" not in relay_of(Settings(auto_detect_language=False, enable_yiddish=False)).get("welcomeGreeting")
    assert default_greeting(False, False).endswith("learning today?")
    assert "press" not in DEFAULT_GREETING
    # a custom greeting is used verbatim
    assert relay_of(Settings(auto_detect_language=False, welcome_greeting="Hi")).get("welcomeGreeting") == "Hi"


def test_yiddish_reusing_english_recognizer_adds_no_language():
    relay = relay_of(Settings(auto_detect_language=False, yi_transcription_language="en-US"))
    assert [l.get("code") for l in relay.findall("Language")] == ["en-US", "he-IL"]


def test_hebrew_script_yiddish_declares_hebrew_even_if_hebrew_mode_off():
    s = Settings(auto_detect_language=False, enable_hebrew=False, yi_tts_language="he-IL")
    modes = build_modes(s)
    assert set(modes) == {EN, YI} and modes[YI].script == "hebrew" and modes[YI].short == "yi-hebrew"
    codes = [l.get("code") for l in relay_of(s).findall("Language")]
    assert codes == ["en-US", "he-IL", "de-DE"]


def test_unknown_yiddish_tts_falls_back_to_english_voice():
    assert build_modes(Settings(auto_detect_language=False, yi_tts_language="yi-YI"))[YI].tts == EN


def test_settings_from_env(monkeypatch):
    monkeypatch.setenv("AUTO_DETECT_LANGUAGE", "false")
    monkeypatch.setenv("ENABLE_YIDDISH", "false")
    s = Settings.from_env()
    assert s.enable_yiddish is False and "press" not in s.welcome_greeting
    monkeypatch.setenv("ENABLE_YIDDISH", "true")
    monkeypatch.setenv("YI_TTS_LANGUAGE", "he-IL")
    monkeypatch.setenv("YI_TRANSCRIPTION_LANGUAGE", "he-IL")
    s = Settings.from_env()
    assert build_modes(s)[YI].tts == HE and build_modes(s)[YI].stt == HE


def test_normalize_language_aliases():
    for v in ("yiddish", "Yiddish", "yi", "YIDISH", "ייִדיש"):
        assert normalize_language(v) == YI
    assert normalize_language("he-IL") == HE and normalize_language("english") == EN
    assert normalize_language("klingon") is None and normalize_language(None) is None


def test_tool_declaration_accepts_yiddish():
    decl = next(d for d in TOOL_DECLARATIONS if d["name"] == "switch_language")
    assert "yiddish" in decl["parameters"]["properties"]["language"]["enum"]


def test_yiddish_phrases_exist_and_latin_ones_have_no_hebrew_letters():
    for table in (GOODBYE, SWITCHED, FILLERS):
        assert {"en", "he", "yi", "yi-hebrew"} <= set(table)
    latin = [GOODBYE["yi"], SWITCHED["yi"], *FILLERS["yi"]]
    assert all(not any("\u0590" <= ch <= "\u05ff" for ch in t) for t in latin)
    assert all(any("\u0590" <= ch <= "\u05ff" for ch in t) for t in [GOODBYE["yi-hebrew"], *FILLERS["yi-hebrew"]])


# ---- prompt -----------------------------------------------------------------------------------

def test_prompt_has_yiddish_rules():
    p = build_system_prompt(False, build_modes(Settings(auto_detect_language=False)))
    assert '"yiddish"' in p and "by ear" in p and "keypad" in p
    assert "YIVO" in p and "LATIN LETTERS" in p
    assert "GERMAN recognizer" in p and "Daytshmerish" in p
    assert "Rashi zogt" in p                       # sources still cited by name
    assert "Flatbush" in p
    assert "{language_rules}" not in p


def test_prompt_hebrew_script_variant():
    p = build_system_prompt(False, build_modes(Settings(auto_detect_language=False, yi_tts_language="he-IL", yi_transcription_language="he-IL")))
    assert "HEBREW LETTERS" in p and "LATIN LETTERS" not in p and "Hebrew recognizer" in p


def test_prompt_without_yiddish():
    p = build_system_prompt(False, build_modes(Settings(auto_detect_language=False, enable_yiddish=False)))
    assert "yiddish" not in p.split("ENDING THE CALL")[0].lower().replace("yiddish touches", "")
    assert '"he-IL"' in p and "by ear" in p


# ---- call behaviour ---------------------------------------------------------------------------

def test_dtmf_3_switches_to_yiddish(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [[TextDelta("Gut, lomir lernen. "), TextDelta("Vos lernt ir haynt?")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(json.dumps({"type": "dtmf", "digit": "3"}))
        lang_msg = ws.receive_json()
        ack = ws.receive_json()
        ws.send_text(prompt("Ich will lernen Gemore", lang="de-DE"))
        reply = drain_until_last(ws)
    # TTS stays on the English voice (Latin Yiddish); the caller is heard by the German recognizer
    assert lang_msg == {"type": "language", "ttsLanguage": "en-US", "transcriptionLanguage": "de-DE"}
    assert ack == {"type": "text", "token": SWITCHED["yi"], "last": True, "lang": "en-US"}
    assert reply[0]["lang"] == "en-US"
    assert "Vos lernt ir haynt?" in "".join(m["token"] for m in reply)
    assert any("Yiddish" in n for n in f.conversation.notes)


def test_switch_language_tool_yiddish_then_filler_and_goodbye_in_yiddish(settings, fake_sefaria):
    scripts = [
        [ToolCall("switch_language", {"language": "yiddish"}), TextDelta("Avade, mir kenen redn Yidish.")],
        [ToolCall("get_text", {"ref": "Brachos 2a:1"}), TextDelta("Di Mishne heybt on mit krias shma.")],
        [ToolCall("end_call", {})],
    ]
    c, f = client(settings, fake_sefaria, scripts)
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(prompt("Can we talk in Yiddish?"))
        lang_msg = ws.receive_json()
        drain_until_last(ws)
        ws.send_text(prompt("Lomir lernen Brokhes", lang="de-DE"))
        filler = ws.receive_json()
        drain_until_last(ws)
        ws.send_text(prompt("A dank, zay gezunt", lang="de-DE"))
        bye = ws.receive_json()
        end = ws.receive_json()
    assert lang_msg["transcriptionLanguage"] == "de-DE" and lang_msg["ttsLanguage"] == "en-US"
    assert f.conversation.tool_results[0] == ("switch_language", {"ok": True, "language": "Yiddish"})
    assert filler["token"] in FILLERS["yi"]
    assert bye["token"] == GOODBYE["yi"]
    assert end["type"] == "end"


def test_yiddish_latin_reply_strips_hebrew_letters(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [[TextDelta("Rashi zogt **dos** iz a groyser khidesh, בראשית.")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(json.dumps({"type": "dtmf", "digit": "3"}))
        ws.receive_json(); ws.receive_json()
        ws.send_text(prompt("Vos zogt Rashi?", lang="de-DE"))
        reply = drain_until_last(ws)
    spoken = "".join(m["token"] for m in reply)
    assert "בראשית" not in spoken and "*" not in spoken and "groyser khidesh" in spoken


def test_back_to_english_from_yiddish(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(json.dumps({"type": "dtmf", "digit": "3"}))
        ws.receive_json(); ws.receive_json()
        ws.send_text(json.dumps({"type": "dtmf", "digit": "1"}))
        lang_msg = ws.receive_json()
        ack = ws.receive_json()
    assert lang_msg == {"type": "language", "ttsLanguage": "en-US", "transcriptionLanguage": "en-US"}
    assert ack["token"] == SWITCHED["en"]


def test_hebrew_script_yiddish_mode_uses_hebrew_voice(fake_sefaria):
    s = Settings(auto_detect_language=False, public_base_url="https://berel.example.com", end_call_delay_s=0.05, yi_tts_language="he-IL")
    c, f = client(s, fake_sefaria, [[TextDelta("גוט, לאמיר לערנען. "), TextDelta("וואס לערנט איר היינט?")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(json.dumps({"type": "dtmf", "digit": "3"}))
        lang_msg = ws.receive_json()
        ack = ws.receive_json()
        ws.send_text(prompt("איך וויל לערנען", lang="de-DE"))
        reply = drain_until_last(ws)
    assert lang_msg == {"type": "language", "ttsLanguage": "he-IL", "transcriptionLanguage": "de-DE"}
    assert ack["token"] == SWITCHED["yi-hebrew"] and ack["lang"] == "he-IL"
    assert reply[0]["lang"] == "he-IL" and "וואס לערנט" in "".join(m["token"] for m in reply)


def test_yiddish_disabled_ignores_key_3_and_tool(fake_sefaria):
    s = Settings(auto_detect_language=False, public_base_url="https://berel.example.com", end_call_delay_s=0.05, enable_yiddish=False)
    c, f = client(s, fake_sefaria, [[ToolCall("switch_language", {"language": "yiddish"}), TextDelta("Okay.")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(json.dumps({"type": "dtmf", "digit": "3"}))   # ignored: nothing is sent
        ws.send_text(prompt("Yiddish please"))
        reply = drain_until_last(ws)
    assert reply[0]["type"] == "text"                             # no language message came first
    assert f.conversation.tool_results[0][1]["ok"] is False


def test_health_reports_yiddish(settings, fake_sefaria):
    c, _ = client(settings, fake_sefaria, [])
    h = c.get("/health").json()
    assert h["yiddish"] == {"tts": "en-US", "stt": "de-DE", "script": "latin"}


def test_yiddish_titles_map_to_sefaria():
    from berel_phone.sefaria import normalize_ref
    assert normalize_ref("Toysfes on Brokhes 2a") == "Tosafot on Berakhot 2a"
    assert normalize_ref("Rashi on Bereyshis 1:1") == "Rashi on Genesis 1:1"
    assert normalize_ref("Kesubes 2a") == "Ketubot 2a"
    assert normalize_ref("Mishne Brure 1:1") == "Mishnah Berurah 1:1"
