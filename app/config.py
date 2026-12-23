"""Application settings, loaded from environment variables / .env."""
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=BASE_DIR / ".env", extra="ignore")

    # Database (PostgreSQL). Example: postgresql+psycopg://postgres:secret@localhost:5432/repoguide
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/repoguide"

    # LLM provider: "groq" (hosted, default) or "ollama" (local)
    llm_provider: str = "groq"
    context_chars: int = 30000           # code context budget per answer (~9k tokens)

    # Groq (OpenAI-compatible API)
    groq_api_key: str = ""
    groq_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "openai/gpt-oss-120b"
    llm_fallback_model: str = "openai/gpt-oss-20b"
    llm_reasoning_effort: str = "medium"  # low | medium | high (GPT-OSS models)
    llm_max_tokens: int = 6000           # includes the model's hidden reasoning
    llm_timeout: float = 120.0

    # Ollama (used when LLM_PROVIDER=ollama)
    ollama_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5-coder:7b"
    ollama_num_ctx: int = 8192
    ollama_num_predict: int = 1200
    ollama_timeout: float = 900.0

    # Retention
    retention_days: int = 7

    # Ingestion limits
    clone_timeout: int = 180
    max_files: int = 4000
    max_file_bytes: int = 300_000
    max_total_bytes: int = 60_000_000
    data_dir: Path = BASE_DIR / "data"


@lru_cache
def get_settings() -> Settings:
    return Settings()
