import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from berel_phone.config import Settings
from berel_phone.main import create_app
from berel_phone.security import compute_signature, validate_signature
from conftest import FakeFactory, setup_msg

TOKEN = "12345"  # the example auth token used in Twilio's published signature example
PARAMS = [("CallSid", "CA1234567890ABCDE"), ("Caller", "+12349013030"), ("Digits", "1234"),
          ("From", "+12349013030"), ("To", "+18005551212")]


def test_known_vector():
    # Twilio's long-standing documentation example for request validation.
    url = "https://mycompany.com/myapp.php?foo=1&bar=2"
    assert compute_signature(TOKEN, url, PARAMS) == "0/KCTR6DLpKmkAf8muzZqo1nDgQ="


def test_validate_good_bad_and_port_variant():
    url = "https://berel.example.com/twiml"
    sig = compute_signature(TOKEN, url, PARAMS)
    assert validate_signature(TOKEN, sig, [url], PARAMS)
    assert not validate_signature(TOKEN, sig, [url], PARAMS[:-1])        # tampered params
    assert not validate_signature("other-token", sig, [url], PARAMS)
    assert not validate_signature(TOKEN, None, [url], PARAMS)
    sig_port = compute_signature(TOKEN, "https://berel.example.com:443/twiml", PARAMS)
    assert validate_signature(TOKEN, sig_port, [url], PARAMS)


def _app(fake_sefaria):
    s = Settings(public_base_url="https://berel.example.com", twilio_auth_token=TOKEN, end_call_delay_s=0.01)
    return create_app(s, FakeFactory([]), fake_sefaria)


def test_twiml_endpoint_rejects_and_accepts(fake_sefaria):
    c = TestClient(_app(fake_sefaria))
    form = dict(PARAMS)
    assert c.post("/twiml", data=form).status_code == 403
    assert c.post("/twiml", data=form, headers={"X-Twilio-Signature": "bogus"}).status_code == 403
    sig = compute_signature(TOKEN, "https://berel.example.com/twiml", PARAMS)
    r = c.post("/twiml", data=form, headers={"X-Twilio-Signature": sig})
    assert r.status_code == 200 and "<ConversationRelay" in r.text


def test_ws_handshake_signature(fake_sefaria):
    c = TestClient(_app(fake_sefaria))
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect("/ws") as ws:
            ws.receive_text()
    sig = compute_signature(TOKEN, "wss://berel.example.com/ws")
    with c.websocket_connect("/ws", headers={"X-Twilio-Signature": sig}) as ws:
        ws.send_text(setup_msg())  # accepted: no exception
