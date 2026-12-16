"""The call's language modes: English, Hebrew and Yiddish.

A *mode* is what the caller chose (keypad 1/2/3 or by voice). Each mode maps to the two codes
Twilio Conversation Relay actually knows: a TTS language (which declared voice reads the reply)
and a transcription language (which declared recognizer hears the caller). Twilio's switch
language message sets the two separately:
https://www.twilio.com/docs/voice/conversationrelay/websocket-messages#switch-language-message

No STT or TTS provider that Conversation Relay offers (Google, Deepgram, Amazon, ElevenLabs)
lists Yiddish (see README, "Yiddish"), so Yiddish is a mode built from supported codes:
  * TTS: by default the English voice (en-US) reading Yiddish written in YIVO-style Latin
    transliteration; optionally the Hebrew voice (he-IL) reading Yiddish in Hebrew letters.
  * STT: by default a German recognizer (de-DE, Deepgram nova-3), the closest supported language to
    Yiddish's Germanic core; Gemini reads the German-looking transcript as the Yiddish it was.
"YI" is an internal mode id only; it is never sent to Twilio.
"""
from __future__ import annotations

from dataclasses import dataclass

EN, HE, YI = "en-US", "he-IL", "yi"
DE = "de-DE"
MULTI = "multi"  # Deepgram multilingual recognizer (automatic language detection)

# Keypad shortcuts (DTMF). Work even while Berel is talking (reportInputDuringAgentSpeech="dtmf").
DTMF_KEYS = {"1": EN, "2": HE, "3": YI}

# The voices a Yiddish reply can be read by, and the script Berel then writes Yiddish in.
YIDDISH_TTS_SCRIPTS = {EN: "latin", HE: "hebrew"}


@dataclass(frozen=True)
class LanguageMode:
    key: str      # EN / HE / YI
    name: str     # "English" / "Hebrew" / "Yiddish" (for notes to the model)
    tts: str      # Twilio ttsLanguage code: a declared <Language>
    stt: str      # Twilio transcriptionLanguage code: a declared <Language>
    script: str   # "latin" or "hebrew": how Berel writes in this mode

    @property
    def short(self) -> str:
        """Key into the fixed phrase tables (GOODBYE, SWITCHED, FILLERS)."""
        if self.key == YI:
            return "yi-hebrew" if self.script == "hebrew" else "yi"
        return "he" if self.key == HE else "en"


def yiddish_tts_language(settings) -> str:
    code = (getattr(settings, "yi_tts_language", EN) or EN).strip()
    return code if code in YIDDISH_TTS_SCRIPTS else EN


def build_modes(settings) -> dict[str, LanguageMode]:
    """The modes this deployment offers, from Settings (ENABLE_HEBREW, ENABLE_YIDDISH, YI_*)."""
    modes = {EN: LanguageMode(EN, "English", EN, EN, "latin")}
    if getattr(settings, "enable_hebrew", True):
        modes[HE] = LanguageMode(HE, "Hebrew", HE, HE, "hebrew")
    if getattr(settings, "enable_yiddish", False):
        tts = yiddish_tts_language(settings)
        stt = (getattr(settings, "yi_transcription_language", DE) or DE).strip()
        modes[YI] = LanguageMode(YI, "Yiddish", tts, stt, YIDDISH_TTS_SCRIPTS[tts])
    if getattr(settings, "auto_detect_language", False):
        # One multilingual recognizer for every mode: only the voice changes on a switch.
        modes = {k: LanguageMode(m.key, m.name, m.tts, MULTI, m.script) for k, m in modes.items()}
    return modes


_ALIASES = {
    "en": EN, "en-us": EN, "english": EN, "eng": EN,
    "he": HE, "he-il": HE, "iw": HE, "iw-il": HE, "hebrew": HE, "ivrit": HE, "עברית": HE,
    "yi": YI, "yid": YI, "yiddish": YI, "yidish": YI, "idish": YI, "jiddisch": YI, "ייִדיש": YI,
    "יידיש": YI, "אידיש": YI,
}


def normalize_language(value) -> str | None:
    """'yiddish', 'yi', 'he-IL', 'Hebrew', ... -> mode key, or None if unknown."""
    if not isinstance(value, str):
        return None
    return _ALIASES.get(value.strip().lower())
