"""Settings, read from environment variables (or a local .env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field

from dotenv import load_dotenv

load_dotenv()

DEFAULT_REGION_HINT = (
    "The person lives in the Philippines. If money comes up, use Philippine pesos. "
    "Common ways to send money there are e-wallets and bank transfers."
)

# Vercel's free plan ends every connection, and so every call, after 300 seconds.
VERCEL_CALL_LIMIT = 300.0


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, ""))
    except ValueError:
        return default


@dataclass
class Voice:
    provider: str
    voice: str


@dataclass
class Settings:
    # The AI for the scammer and the coach: any service with an OpenAI-style chat API.
    # Groq is the default because its free plan needs no card (key from https://console.groq.com/keys).
    ai_api_key: str = ""
    ai_base_url: str = "https://api.groq.com/openai/v1"
    # gpt-oss-120b: gpt-oss-20b is faster on paper but garbled most replies in testing (December 2026).
    ai_model: str = "openai/gpt-oss-120b"
    ai_reasoning_effort: str = "low"  # for reasoning models like gpt-oss: think briefly, answer fast

    # Public address of this server, e.g. https://lola-line.vercel.app
    public_url: str = ""

    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_phone_number: str = ""
    validate_twilio_signature: bool = True

    # Passcode for the "call me" button and the browser practice page.
    demo_passcode: str = ""
    send_sms: bool = True  # practice PIN texts and report cards
    # Record the calls the line makes with the "Call me" button. Off by default. Those
    # calls say at the start that they're recorded, and Twilio keeps the recordings until you delete them.
    record_calls: bool = False

    coach_voice: Voice = field(default_factory=lambda: Voice("ElevenLabs", "21m00Tcm4TlvDq8ikWAM"))
    scammer_voice: Voice = field(default_factory=lambda: Voice("ElevenLabs", "UgBBYS2sOqTuMpoF3BR0"))
    language: str = "en-US"

    region_hint: str = DEFAULT_REGION_HINT
    max_caller_turns: int = 10
    # Longest call in seconds (0: no limit). Where the host cuts connections off, as Vercel does after
    # 5 minutes, calls wrap up by themselves before that.
    max_call_seconds: float = 0.0
    nudge_after_seconds: float = 8.0
    log_transcripts: bool = False
    # How long to wait for spoken words to finish before hanging up (1.0 = real time; tests use 0).
    speech_wait_scale: float = 1.0

    @classmethod
    def from_env(cls) -> "Settings":
        public_url = os.getenv("PUBLIC_URL", "").strip().rstrip("/")
        render_host = os.getenv("RENDER_EXTERNAL_HOSTNAME", "").strip()
        if not public_url and render_host:
            public_url = f"https://{render_host}"
        ai_model = os.getenv("AI_MODEL", "").strip() or cls.ai_model
        reasoning_effort = os.getenv("AI_REASONING_EFFORT")
        if reasoning_effort is None:
            reasoning_effort = "low" if "gpt-oss" in ai_model else ""
        return cls(
            ai_api_key=(os.getenv("AI_API_KEY") or os.getenv("GROQ_API_KEY") or "").strip(),
            ai_base_url=os.getenv("AI_BASE_URL", "").strip() or cls.ai_base_url,
            ai_model=ai_model,
            ai_reasoning_effort=reasoning_effort.strip(),
            public_url=public_url,
            twilio_account_sid=os.getenv("TWILIO_ACCOUNT_SID", "").strip(),
            twilio_auth_token=os.getenv("TWILIO_AUTH_TOKEN", "").strip(),
            twilio_phone_number=os.getenv("TWILIO_PHONE_NUMBER", "").strip(),
            validate_twilio_signature=_bool("VALIDATE_TWILIO_SIGNATURE", True),
            demo_passcode=os.getenv("DEMO_PASSCODE", "").strip(),
            send_sms=_bool("SEND_SMS", True),
            record_calls=_bool("RECORD_CALLS", False),
            coach_voice=Voice(
                os.getenv("COACH_TTS_PROVIDER", "").strip() or "ElevenLabs",
                os.getenv("COACH_VOICE", "").strip() or "21m00Tcm4TlvDq8ikWAM",
            ),
            scammer_voice=Voice(
                os.getenv("SCAMMER_TTS_PROVIDER", "").strip() or "ElevenLabs",
                os.getenv("SCAMMER_VOICE", "").strip() or "UgBBYS2sOqTuMpoF3BR0",
            ),
            language=os.getenv("LANGUAGE", "").strip() or "en-US",
            region_hint=os.getenv("REGION_HINT", "").strip() or DEFAULT_REGION_HINT,
            max_caller_turns=int(_float("MAX_CALLER_TURNS", 10)),
            # Vercel sets VERCEL=1 on its servers.
            max_call_seconds=_float("MAX_CALL_SECONDS", VERCEL_CALL_LIMIT if os.getenv("VERCEL") else 0.0),
            nudge_after_seconds=_float("NUDGE_AFTER_SECONDS", 8.0),
            log_transcripts=_bool("LOG_TRANSCRIPTS", False),
        )

    @property
    def twilio_ready(self) -> bool:
        return bool(self.twilio_account_sid and self.twilio_auth_token)

    @property
    def call_me_ready(self) -> bool:
        return bool(self.twilio_ready and self.twilio_phone_number and self.demo_passcode)
