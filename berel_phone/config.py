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


DEFAULT_GREETING = (
    "Shalom, this is Berel. So, what are we learning today? "
    "For Hebrew, press two at any time."
)
DEFAULT_HINTS = (
    "Gemara,Mishnah,Rashi,Tosfos,Rambam,Ramban,Rashba,Ritva,Maharsha,Shulchan Aruch,"
    "Mishnah Berurah,Bereishis,Shemos,Vayikra,Bamidbar,Devarim,parsha,daf yomi,sugya,"
    "kasha,teirutz,svara,halacha,Shabbos,Brachos,Kesubos,Bava Kamma,Bava Metzia,Bava Basra,"
    "Sefaria,Berel"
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
    enable_hebrew: bool = True
    he_tts_provider: str = "Google"
    he_voice: str = "he-IL-Wavenet-D"
    he_transcription_provider: str = "Google"
    he_speech_model: str = "long"

    welcome_greeting: str = DEFAULT_GREETING
    hints: str = DEFAULT_HINTS
    end_call_delay_s: float = 6.0
    max_tool_rounds: int = 5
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
            enable_hebrew=_bool("ENABLE_HEBREW", True),
            he_tts_provider=os.getenv("HE_TTS_PROVIDER", "").strip() or cls.he_tts_provider,
            he_voice=os.getenv("HE_VOICE", "").strip() or cls.he_voice,
            he_transcription_provider=os.getenv("HE_TRANSCRIPTION_PROVIDER", "").strip() or cls.he_transcription_provider,
            he_speech_model=os.getenv("HE_SPEECH_MODEL", "").strip() or cls.he_speech_model,
            welcome_greeting=os.getenv("WELCOME_GREETING", "").strip() or DEFAULT_GREETING,
            hints=os.getenv("STT_HINTS", "").strip() or DEFAULT_HINTS,
            end_call_delay_s=_float("END_CALL_DELAY_S", 6.0),
            max_tool_rounds=int(_float("MAX_TOOL_ROUNDS", 5)),
        )
