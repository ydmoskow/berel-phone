"""TwiML for <Connect><ConversationRelay>.

Reference: https://www.twilio.com/docs/voice/twiml/connect/conversationrelay
"""
from __future__ import annotations

import xml.etree.ElementTree as ET

from .config import DEFAULT_GREETING, Settings, default_greeting
from .languages import EN, HE, MULTI, YI, build_modes


MEETING_HINTS = "Berel,Reb Berel,בערל"


def build_twiml(ws_url: str, settings: Settings, meeting: bool = False,
                parameters: dict[str, str] | None = None) -> str:
    """TwiML for a phone call, or (meeting=True) for Meeting Berel: the Voice SDK call placed by the meeting
    bot's webpage. In a meeting there is no greeting and no keypad; speech barges in (medium sensitivity,
    backchannels like "uh-huh" ignored) and speech said over Berel is still reported, so "Berel, stop" works."""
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
        # Unannounced keypad shortcuts (1 = English, 2 = Hebrew, 3 = Yiddish), even while Berel talks.
        "reportInputDuringAgentSpeech": "dtmf",
        "hints": settings.hints,
    }
    if settings.auto_detect_language:
        # Speak English, but hear the caller in any language (TTS and STT languages set separately).
        del attrs["language"]
        attrs["ttsLanguage"] = EN
        attrs["transcriptionLanguage"] = MULTI
    if meeting:
        for k in ("welcomeGreeting", "welcomeGreetingInterruptible", "dtmfDetection"):
            attrs.pop(k, None)
        if settings.meeting_greeting:
            attrs["welcomeGreeting"] = settings.meeting_greeting
            attrs["welcomeGreetingInterruptible"] = "speech"
        attrs["interruptible"] = "speech"
        attrs["interruptSensitivity"] = settings.meeting_interrupt_sensitivity
        attrs["ignoreBackchannel"] = "true"
        attrs["reportInputDuringAgentSpeech"] = "speech"
        attrs["hints"] = MEETING_HINTS + "," + settings.hints
    relay = ET.SubElement(connect, "ConversationRelay", {k: v for k, v in attrs.items() if v})
    for name, value in (parameters or {}).items():
        ET.SubElement(relay, "Parameter", {"name": name, "value": value})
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
    if MULTI in needed:
        # Twilio: code "multi" needs ElevenLabs TTS and Deepgram STT. The voice is never used.
        ET.SubElement(
            relay,
            "Language",
            {
                "code": MULTI,
                "ttsProvider": "ElevenLabs",
                "voice": settings.multi_tts_voice,
                "transcriptionProvider": "Deepgram",
                "speechModel": "nova-3-general",
            },
        )
    if YI in modes and modes[YI].stt not in (EN, HE, MULTI):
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
