from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    CORS_ORIGINS: str = "http://localhost:3000,http://localhost:5173"  
    # Database
    DATABASE_URL: str

    # OpenAI
    OPENAI_API_KEY: str = ""
    OPENAI_LLM_MODEL: str = "gpt-4o-mini"
    OPENAI_STT_MODEL: str = "gpt-4o-mini-transcribe"

    # Groq (PDF extraction)
    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = ""
    GROQ_BASE_URL: str = "https://api.groq.com/openai/v1"
    LLM_PROVIDER: str = "groq"  # answer evaluation and follow-ups: groq or openai
    # Sarvam
    SARVAM_API_KEY: str = ""
    SARVAM_TTS_MODEL: str = "bulbul:v4-flash"
    SARVAM_TTS_SPEAKER: str = ""
    SARVAM_LANGUAGE: str = "en-IN"
    # Fallback voice used only when Sarvam fails: "gtts" (free) or "off"
    TTS_FALLBACK: str = "gtts"
    GTTS_TLD: str = "co.in"  # Google domain decides the accent: co.in = Indian English
    # Speech-to-text provider: openai or groq (Groq whisper is much cheaper; OpenAI is the fallback)
    STT_PROVIDER: str = "groq"
    GROQ_STT_MODEL: str = "whisper-large-v3-turbo"
    # Fallback voice used only when Sarvam fails: "gtts" (free) or "off"
    # Speech-to-text provider: openai or groq (Groq whisper is much cheaper; OpenAI is the fallback)

    # Uploads
    UPLOAD_DIR: str = "data/uploads"
    AUDIO_DIR: str = "audio_answers"
    MAX_PDF_MB: int = 20
    MAX_AUDIO_MB: int = 20
    MAX_AUDIO_SECONDS: int = 120

    # Interview
    MAX_FOLLOWUPS: int = 1  # follow-ups per main question; the LLM decides whether one is needed

    # Questions imported without a level get one from the LLM
    AUTO_CLASSIFY_LEVELS: bool = True
    LEVEL_LLM_PROVIDER: str = "groq"  # groq or openai
    PDF_LLM_FALLBACK: bool = True  # read PDFs the table parser does not know with the LLM

    # App
    DEBUG: bool = False
    LOG_LEVEL: str = "INFO"
    LOG_DIR: str = "logs"

    # Prices used by the interview cost report. Override them in .env when a provider changes its prices.
    PRICE_LLM_INPUT_USD_PER_1M: float = 0.15
    PRICE_LLM_OUTPUT_USD_PER_1M: float = 0.60
    PRICE_STT_USD_PER_MINUTE: float = 0.003
    PRICE_GROQ_STT_USD_PER_MINUTE: float = 0.000667
    PRICE_TTS_INR_PER_10K_CHARS: float = 20.0  # Bulbul v4 Flash (v3 is 30)
    # Groq prices per 1M tokens (estimate, depends on GROQ_MODEL). The free tier really costs 0.
    PRICE_GROQ_INPUT_USD_PER_1M: float = 0.05
    PRICE_GROQ_OUTPUT_USD_PER_1M: float = 0.08
    USD_TO_INR_RATE: float = 88.0


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()