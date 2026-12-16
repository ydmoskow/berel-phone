import json
from fastapi.testclient import TestClient

from berel_phone.llm import TextDelta, ToolCall
from berel_phone.main import create_app
from berel_phone.session import GOODBYE, sanitize
from berel_phone.tools import FILLERS
from conftest import FakeFactory, drain_until_last, setup_msg


def prompt(text):
    return json.dumps({"type": "prompt", "voicePrompt": text, "lang": "en-US", "last": True})


def client(settings, fake_sefaria, scripts):
    factory = FakeFactory(scripts)
    return TestClient(create_app(settings, factory, fake_sefaria)), factory


def test_setup_prompt_streams_text_with_last(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [[TextDelta("So the Gemara asks, "), TextDelta("**why** evening first? "),
                                            TextDelta("Because of the pasuk.")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(prompt("Why does Brachos start with the evening Shema?"))
        msgs = drain_until_last(ws)
    texts = [m for m in msgs if m["type"] == "text"]
    assert texts[-1]["last"] is True
    assert all(m["last"] is False for m in texts[:-1])
    spoken = "".join(m["token"] for m in texts)
    assert "So the Gemara asks" in spoken and "Because of the pasuk." in spoken
    assert "*" not in spoken                               # markdown stripped for TTS
    assert texts[0].get("lang") == "en-US"                  # reply language tagged on first token
    assert f.conversation.user_turns == ["Why does Brachos start with the evening Shema?"]
    assert "chavrusa" in f.system_prompts[0] and "Berel" in f.system_prompts[0]


def test_tool_call_says_filler_and_uses_sefaria(settings, fake_sefaria, requests_seen):
    script = [ToolCall("get_text", {"ref": "Brachos 2a:1"}), TextDelta("The Mishnah opens with Shema at night.")]
    c, f = client(settings, fake_sefaria, [script])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(prompt("Open Brachos two a"))
        filler = ws.receive_json()
        answer = drain_until_last(ws)
    assert filler["type"] == "text" and filler["last"] is True and filler["token"] in FILLERS["en"]
    assert "Shema at night" in "".join(m["token"] for m in answer)
    name, result = f.conversation.tool_results[0]
    assert name == "get_text" and result["ok"] is True
    assert len(result.get("data", "")) <= 4000 or len(result.get("english", "")) <= 1510  # trimmed
    req = requests_seen[0]
    assert "Berakhot" in req.url.path                       # Ashkenazi title normalized
    assert req.headers["x-api-key"] == "test-key-placeholder"


def test_interrupt_cancels_generation(settings, fake_sefaria):
    long_reply = [TextDelta("This is a long answer about the sugya. ")]
    for i in range(40):
        long_reply += [("sleep", 0.05), TextDelta(f"part {i}. ")]
    c, f = client(settings, fake_sefaria, [long_reply, [TextDelta("Okay, your kasha first.")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(prompt("Tell me about the sugya"))
        first = ws.receive_json()
        assert first["type"] == "text" and first["last"] is False
        ws.send_text(json.dumps({"type": "interrupt", "utteranceUntilInterrupt": "This is a long answer",
                                 "durationUntilInterruptMs": 900}))
        ws.send_text(prompt("Wait, I have a kasha"))
        seen = []
        for _ in range(80):
            seen.append(ws.receive_json())
            if "kasha first" in seen[-1].get("token", ""):
                break
        while not (seen[-1].get("type") == "text" and seen[-1].get("last")):
            seen.append(ws.receive_json())
    assert f.conversation.cancelled is True
    assert f.conversation.interrupted_with == ["This is a long answer"]
    assert f.conversation.user_turns == ["Tell me about the sugya", "Wait, I have a kasha"]
    # the old reply never reached its end: far fewer than 40 parts were streamed
    old_parts = [m for m in seen if m.get("type") == "text" and "part " in m.get("token", "")]
    assert len(old_parts) < 40


def test_goodbye_ends_call(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [[ToolCall("end_call", {"reason": "goodbye"}),
                                            TextDelta("this must not be spoken")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(prompt("Thanks Berel, that's all, bye"))
        bye = ws.receive_json()
        end = ws.receive_json()
    assert bye == {"type": "text", "token": GOODBYE["en-US"], "last": True, "lang": "en-US"}
    assert end["type"] == "end" and "goodbye" in end["handoffData"]


def test_dtmf_switches_to_hebrew_and_hebrew_reply(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [[TextDelta("שלום! "), TextDelta("מה לומדים היום?")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(json.dumps({"type": "dtmf", "digit": "2"}))
        lang_msg = ws.receive_json()
        ack = ws.receive_json()
        ws.send_text(json.dumps({"type": "prompt", "voicePrompt": "שלום", "lang": "he-IL", "last": True}))
        reply = drain_until_last(ws)
    assert lang_msg == {"type": "language", "ttsLanguage": "he-IL", "transcriptionLanguage": "he-IL"}
    assert ack["lang"] == "he-IL" and ack["last"] is True
    assert reply[0]["lang"] == "he-IL"
    assert "מה לומדים" in "".join(m["token"] for m in reply)   # Hebrew kept in a Hebrew reply
    assert f.conversation.notes


def test_switch_language_tool(settings, fake_sefaria):
    c, f = client(settings, fake_sefaria, [[ToolCall("switch_language", {"language": "he-IL"}), TextDelta("בסדר, בעברית.")]])
    with c.websocket_connect("/ws") as ws:
        ws.send_text(setup_msg())
        ws.send_text(prompt("Can we speak Hebrew?"))
        lang_msg = ws.receive_json()
        reply = drain_until_last(ws)
    assert lang_msg["type"] == "language" and lang_msg["ttsLanguage"] == "he-IL"
    assert reply[0]["lang"] == "he-IL"


def test_sanitize_strips_hebrew_in_english():
    assert sanitize("Rashi says בראשית **here**", keep_hebrew=False).split() == ["Rashi", "says", "here"]
    assert "בראשית" in sanitize("בראשית ברא", keep_hebrew=True)
