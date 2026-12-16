"""TwiML for <Connect><ConversationRelay>.

Reference: https://www.twilio.com/docs/voice/twiml/connect/conversationrelay
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from .config import Settings

EN = "en-US"
HE = "he-IL"


def build_twiml(ws_url: str, settings: Settings) -> str:
    if not ws_url.startswith("wss://"):
        # The docs require the url attribute to begin with wss://
        raise ValueError("ConversationRelay url must begin with wss://")

    response = ET.Element("Response")
    connect = ET.SubElement(response, "Connect")
    attrs = {
        "url": ws_url,
        "welcomeGreeting": settings.welcome_greeting,
        "welcomeGreetingInterruptible": "any",
        "language": EN,
        "ttsProvider": settings.tts_provider,
        "voice": settings.voice,
        "transcriptionProvider": settings.transcription_provider,
        "speechModel": settings.speech_model,
        "interruptible": "any",
        "dtmfDetection": "true",
        # Let a key press (2 = Hebrew, 1 = English) reach us even while Berel is talking.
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
    if settings.enable_hebrew:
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
    body = ET.tostring(response, encoding="unicode")
    return '<?xml version="1.0" encoding="UTF-8"?>' + body
