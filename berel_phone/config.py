"""Runtime configuration. Everything comes from environment variables; nothing is hard-coded secret."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "") or default)
    except ValueError:
        return default


def default_greeting(hebrew: bool = True, yiddish: bool = True) -> str:
    """Welcome line spoken by the English voice. No keypad menu: Berel follows the caller's
    language by ear (the keypad 1/2/3 shortcuts still work silently)."""
    return "Shalom, this is Berel. So, what are we learning today?"


DEFAULT_GREETING = default_greeting(True, True)
DEFAULT_HINTS = (
    "Gemara,Mishnah,Rashi,Tosfos,Rambam,Ramban,Rashba,Ritva,Maharsha,Shulchan Aruch,"
    "Mishnah Berurah,Bereishis,Shemos,Vayikra,Bamidbar,Devarim,parsha,daf yomi,sugya,"
    "kasha,teirutz,svara,halacha,Shabbos,Brachos,Kesubos,Bava Kamma,Bava Metzia,Bava Basra,"
    "Sefaria,Berel,Yiddish,Gemore,Toysfes"
)


@dataclass
class Settings:
    # Public base URL of this service, e.g. https://berel-phone-xyz.a.run.app (no trailing slash).
    # Used to build the wss:// URL in TwiML and to validate Twilio signatures behind proxies.
    public_base_url: str = ""
    twilio_auth_token: str = ""

    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"
    gemini_thinking_level: str = ""  # optional: e.g. "low"; empty = model default

    sefaria_api_key: str = ""
    sefaria_base_url: str = "https://www.sefaria.org"
    sefaria_diaspora: bool = False  # False = Israel calendar

    # Voice / language (values from Twilio's Conversation Relay docs)
    tts_provider: str = "Google"
    voice: str = "en-US-Chirp3-HD-Charon"
    transcription_provider: str = "Deepgram"
    speech_model: str = "nova-3-general"
    # Automatic language detection: the caller is heard with Deepgram nova-3 "multi" (multilingual,
    # includes Hebrew and German), so Berel notices when the caller changes language and follows.
    # Twilio requires a TTS voice on the declared multi <Language> and only allows ElevenLabs there;
    # that voice is never used, because replies are always spoken in en-US or he-IL.
    auto_detect_language: bool = True
    multi_tts_voice: str = "ygiXC2Oa1BiHksD3WkJZ"
    enable_hebrew: bool = True
    he_tts_provider: str = "Google"
    he_voice: str = "he-IL-Wavenet-D"
    he_transcription_provider: str = "Deepgram"
    # Twilio rejected google/he-IL/long with error 64101 (2026-12-16); Deepgram nova-3 supports Hebrew.
    he_speech_model: str = "nova-3-general"
    # Yiddish: no Conversation Relay provider supports it natively (see README "Yiddish").
    # TTS reuses a declared voice: en-US = English voice reading YIVO-style Latin Yiddish
    # (default), he-IL = Hebrew voice reading Yiddish in Hebrew letters.
    # STT uses a supported recognizer: de-DE (German, Deepgram nova-3) by default.
    enable_yiddish: bool = True
    yi_tts_language: str = "en-US"
    yi_transcription_language: str = "de-DE"
    yi_transcription_provider: str = "Deepgram"
    yi_speech_model: str = "nova-3-general"
    # TTS settings for the extra <Language> entry the Yiddish recognizer needs (Twilio requires a
    # voice per declared language; Berel never tags replies with it).
    yi_tts_provider: str = "Google"
    yi_voice: str = "de-DE-Chirp3-HD-Charon"

    welcome_greeting: str = DEFAULT_GREETING
    hints: str = DEFAULT_HINTS
    end_call_delay_s: float = 6.0
    max_tool_rounds: int = 5
    # Meeting Berel (Recall.ai bot webpage -> Twilio Voice SDK -> Conversation Relay); see meeting.py
    meeting_greeting: str = ""                    # empty = he joins silently
    meeting_interrupt_sensitivity: str = "medium"
    meeting_max_minutes: float = 55.0             # Cloud Run closes WebSockets at 60 min
    meeting_max_bots_per_day: int = 6
    extra: dict = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            public_base_url=os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/"),
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "").strip() or cls.gemini_model,
            gemini_thinking_level=os.getenv("GEMINI_THINKING_LEVEL", "").strip(),
            sefaria_api_key=os.getenv("SEFARIA_API_KEY", "").strip(),
            sefaria_base_url=(os.getenv("SEFARIA_BASE_URL", "").strip().rstrip("/") or cls.sefaria_base_url),
            sefaria_diaspora=_bool("SEFARIA_DIASPORA", False),
            tts_provider=os.getenv("TTS_PROVIDER", "").strip() or cls.tts_provider,
            voice=os.getenv("VOICE", "").strip() or cls.voice,
            transcription_provider=os.getenv("TRANSCRIPTION_PROVIDER", "").strip() or cls.transcription_provider,
            speech_model=os.getenv("SPEECH_MODEL", "").strip() or cls.speech_model,
            auto_detect_language=_bool("AUTO_DETECT_LANGUAGE", True),
            multi_tts_voice=os.getenv("MULTI_TTS_VOICE", "").strip() or cls.multi_tts_voice,
            enable_hebrew=_bool("ENABLE_HEBREW", True),
            he_tts_provider=os.getenv("HE_TTS_PROVIDER", "").strip() or cls.he_tts_provider,
            he_voice=os.getenv("HE_VOICE", "").strip() or cls.he_voice,
            he_transcription_provider=os.getenv("HE_TRANSCRIPTION_PROVIDER", "").strip() or cls.he_transcription_provider,
            he_speech_model=os.getenv("HE_SPEECH_MODEL", "").strip() or cls.he_speech_model,
            enable_yiddish=_bool("ENABLE_YIDDISH", True),
            yi_tts_language=os.getenv("YI_TTS_LANGUAGE", "").strip() or cls.yi_tts_language,
            yi_transcription_language=os.getenv("YI_TRANSCRIPTION_LANGUAGE", "").strip() or cls.yi_transcription_language,
            yi_transcription_provider=os.getenv("YI_TRANSCRIPTION_PROVIDER", "").strip() or cls.yi_transcription_provider,
            yi_speech_model=os.getenv("YI_SPEECH_MODEL", "").strip() or cls.yi_speech_model,
            yi_tts_provider=os.getenv("YI_TTS_PROVIDER", "").strip() or cls.yi_tts_provider,
            yi_voice=os.getenv("YI_VOICE", "").strip() or cls.yi_voice,
            welcome_greeting=os.getenv("WELCOME_GREETING", "").strip() or default_greeting(
                _bool("ENABLE_HEBREW", True), _bool("ENABLE_YIDDISH", True)),
            hints=os.getenv("STT_HINTS", "").strip() or DEFAULT_HINTS,
            end_call_delay_s=_float("END_CALL_DELAY_S", 6.0),
            max_tool_rounds=int(_float("MAX_TOOL_ROUNDS", 5)),
            meeting_greeting=os.getenv("MEETING_GREETING", "").strip(),
            meeting_interrupt_sensitivity=os.getenv("MEETING_INTERRUPT_SENSITIVITY", "").strip() or "medium",
            meeting_max_minutes=_float("MEETING_MAX_MINUTES", 55.0),
            meeting_max_bots_per_day=int(_float("MEETING_MAX_BOTS_PER_DAY", 6)),
        )
