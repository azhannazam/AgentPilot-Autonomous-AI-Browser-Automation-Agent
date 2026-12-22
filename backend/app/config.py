"""Application configuration (environment variables / .env, spec 15.2)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent
APP_VERSION = "0.1.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(str(REPO_ROOT / ".env"), ".env"), env_file_encoding="utf-8", extra="ignore"
    )

    host: str = "127.0.0.1"
    backend_port: int = 8000
    data_dir: Path = Path("./data")
    log_level: str = "INFO"

    ollama_base_url: str = "http://localhost:11434"
    ollama_model: str = "qwen2.5:7b"
    # Context window. Action prompts reach about 3,900 tokens and Ollama's own default is 4,096.
    ollama_num_ctx: int = Field(default=8192, ge=2048)
    llm_timeout_seconds: float = 120.0
    llm_mode: Literal["auto", "native_tools", "json_mode", "scripted"] = "auto"
    # Path to a JSON scenario file for LLM_MODE=scripted (UI E2E tests).
    scripted_llm_scenario: str | None = None

    browser_headless: bool = True
    demo_site_url: str = "http://localhost:8080"
    demo_username: str = "demo@example.test"
    demo_password: str = Field(default="demo-password-123", repr=False)

    session_secret: str = Field(default="", repr=False)
    session_idle_seconds: int = 12 * 3600
    cookie_secure: bool = False

    # Run worker / startup behaviour (tests disable the worker).
    start_worker: bool = True

    # Evaluation suite (spec 13.6): task files and where result files are written.
    eval_tasks_dir: Path = Path("./evaluation/tasks")
    eval_results_dir: Path = Path("./evaluation/results")

    @property
    def resolved_data_dir(self) -> Path:
        p = self.data_dir
        return p if p.is_absolute() else (REPO_ROOT / p).resolve()

    @property
    def resolved_eval_tasks_dir(self) -> Path:
        p = self.eval_tasks_dir
        return p if p.is_absolute() else (REPO_ROOT / p).resolve()

    @property
    def resolved_eval_results_dir(self) -> Path:
        p = self.eval_results_dir
        return p if p.is_absolute() else (REPO_ROOT / p).resolve()

    @property
    def database_url(self) -> str:
        return f"sqlite:///{(self.resolved_data_dir / 'app.db').as_posix()}"

    @property
    def demo_host(self) -> str:
        parts = urlsplit(self.demo_site_url)
        return parts.netloc.lower()


@lru_cache
def get_settings() -> Settings:
    return Settings()
