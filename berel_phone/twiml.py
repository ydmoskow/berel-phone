"""TwiML for <Connect><ConversationRelay>.

Reference: https://www.twilio.com/docs/voice/twiml/connect/conversationrelay
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from .config import DEFAULT_GREETING, Settings, default_greeting
from .languages import EN, HE, YI, build_modes


def build_twiml(ws_url: str, settings: Settings) -> str:
    if not ws_url.startswith("wss://"):
        # The docs require the url attribute to begin with wss://
        raise ValueError("ConversationRelay url must begin with wss://")

    modes = build_modes(settings)
    greeting = settings.welcome_greeting
    if greeting == DEFAULT_GREETING:  # keep the keypad hint true to what is enabled
        greeting = default_greeting(HE in modes, YI in modes)

    response = ET.Element("Response")
    connect = ET.SubElement(response, "Connect")
    attrs = {
        "url": ws_url,
        "welcomeGreeting": greeting,
        "welcomeGreetingInterruptible": "any",
        "language": EN,
        "ttsProvider": settings.tts_provider,
        "voice": settings.voice,
        "transcriptionProvider": settings.transcription_provider,
        "speechModel": settings.speech_model,
        "interruptible": "any",
        "dtmfDetection": "true",
        # Let a key press (1 = English, 2 = Hebrew, 3 = Yiddish) reach us even while Berel is talking.
        "reportInputDuringAgentSpeech": "dtmf",
        "hints": settings.hints,
    }
    relay = ET.SubElement(connect, "ConversationRelay", {k: v for k, v in attrs.items() if v})
    ET.SubElement(
        relay,
        "Language",
        {
            "code": EN,
            "ttsProvider": settings.tts_provider,
            "voice": settings.voice,
            "transcriptionProvider": settings.transcription_provider,
            "speechModel": settings.speech_model,
        },
    )
    # Every code a mode can switch TTS or STT to must be declared with <Language> first.
    needed = {code for m in modes.values() for code in (m.tts, m.stt)}
    if HE in needed:
        ET.SubElement(
            relay,
            "Language",
            {
                "code": HE,
                "ttsProvider": settings.he_tts_provider,
                "voice": settings.he_voice,
                "transcriptionProvider": settings.he_transcription_provider,
                "speechModel": settings.he_speech_model,
            },
        )
    if YI in modes and modes[YI].stt not in (EN, HE):
        # The recognizer Yiddish callers are heard with (default de-DE, Deepgram nova-3).
        # Its voice is required by the element but never used: replies are not tagged with it.
        ET.SubElement(
            relay,
            "Language",
            {
                "code": modes[YI].stt,
                "ttsProvider": settings.yi_tts_provider,
                "voice": settings.yi_voice,
                "transcriptionProvider": settings.yi_transcription_provider,
                "speechModel": settings.yi_speech_model,
            },
        )
    body = ET.tostring(response, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>' + body
