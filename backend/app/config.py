"""Settings (ARCHITECTURE.md §11). Reads the repo-root .env; secrets never logged."""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    # Chat LLM (GPT-6.2 luna) with its OWN key, kept apart from the embedding key so the vectors already in
    # Qdrant/Neo4j keep using the same embedding provider. CHAT_ENDPOINT: an Azure OpenAI resource URL
    # (https://<res>.openai.azure.com/) or any OpenAI-compatible base URL; blank = api.openai.com.
    chat_api_key: SecretStr = SecretStr("")
    chat_endpoint: str = ""
    chat_api_version: str = "2025-04-01-preview"     # Azure only
    chat_model: str = "luna"                         # deployment / model name for GPT-6.2 luna
    chat_model_strong: str = ""                      # SOP answer synthesis; blank = chat_model
    # Reasoning models think before the first token; "low" keeps answers fast (~1 s to first token) without losing
    # quality on grounded SOP answers. none | low | medium | high; blank = the model's default (slower, varies).
    chat_reasoning_effort: str = "low"
    # Cost shown per turn and per chat. USD per 1M tokens: OpenAI list price of gpt-5.6-luna (Dec 2026);
    # set your own contract rates if they differ. USD_INR converts for display.
    chat_price_input_per_1m: float = 0.20
    chat_price_cached_per_1m: float = 0.02
    chat_price_output_per_1m: float = 1.20
    usd_inr: float = 88.0

    # Azure OpenAI: embeddings only (chat uses CHAT_* above).
    azure_openai_endpoint: str = ""
    azure_openai_api_key: SecretStr = SecretStr("")
    azure_openai_api_version: str = "2025-04-01-preview"
    azure_deployment_embed: str = "text-embedding-3-large"
    embed_dimensions: int = 1024
    # Direct OpenAI (platform.openai.com) for embeddings, used when Azure is not configured.
    openai_api_key: SecretStr = SecretStr("")
    openai_embed_model: str = "text-embedding-3-large"
    embed_budget_usd: float = 1.0           # hard stop for embedding spend per process

    # Voice input (mic button in the message box): OpenAI realtime transcription. The browser streams the microphone
    # straight to OpenAI with a short-lived client secret minted here; the API key never leaves the server.
    # VOICE_API_KEY blank = OPENAI_API_KEY, else CHAT_API_KEY when chat runs on api.openai.com.
    voice_api_key: SecretStr = SecretStr("")
    voice_model: str = "gpt-live-transcribe"
    voice_languages: str = "en,hi"          # ISO-639-1, comma-separated (English and Hindi / Hinglish)
    voice_noise_reduction: str = "near_field"   # near_field (headset / laptop mic) | far_field (room mic) | off

    pg_dsn: str = "postgresql://mdm:mdm@127.0.0.1:5433/mdm_copilot"
    qdrant_url: str = "http://127.0.0.1:6333"
    qdrant_api_key: SecretStr = SecretStr("")
    neo4j_uri: str = "bolt://127.0.0.1:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: SecretStr = SecretStr("mdm-copilot-dev")

    reranker_model: str = "BAAI/bge-reranker-v2-m3"
    reranker_device: str = "auto"
    reranker_allow_download: bool = False   # model id or local folder; downloads only when allowed
    rerank_timeout_ms: int = 600
    rag_min_score: float = 0.15

    internal_token: SecretStr = SecretStr("")
    scope_signing_key: SecretStr = SecretStr("")
    scope_max_age_s: int = 300
    # Shared password of every seeded demo user (data/mock/users.json); self-registered users choose their own.
    demo_password: SecretStr = SecretStr("Aranya@2026")
    # Roles a person may pick when they sign up themselves. Approver and MDM team see or receive other people's
    # batches, so they are granted (added to mdg_user by the MDM team), never self-chosen. Comma-separated.
    signup_roles: str = "requester"
    reminder_cooldown_h: int = 24
    escalate_after_days: int = 5
    action_ttl_s: int = 600

    # SOP library (app/sources): documents added while the app runs. "embedded" = the API process runs the worker
    # loop in a background thread and each job in a separate low-priority process, so chat is never slowed down;
    # "external" = run `python -m app.sources.worker` yourself (its own container in production); "off" = no worker.
    ingest_worker: str = "embedded"
    ingest_max_mb: int = 25
    ingest_poll_s: float = 2.0
    index_watch_s: float = 5.0              # how often the API checks whether the SOP index changed
    # Connectors beyond upload and the local folder. JSON list of {id, kind, name, config}; secrets come from env vars
    # named in config (e.g. "client_secret_env": "SP_CLIENT_SECRET"), never from this list. See app/sources/connectors.
    source_connectors: str = ""

    audit_dir: str = "./audit"
    log_level: str = "INFO"

    @property
    def chat_configured(self) -> bool:
        return bool(self.chat_api_key.get_secret_value() and "<" not in self.chat_endpoint)

    @property
    def chat_is_azure(self) -> bool:
        e = self.chat_endpoint.lower()
        return ".azure.com" in e and "/openai/v1" not in e

    @property
    def azure_configured(self) -> bool:
        return bool(self.azure_openai_endpoint and "<" not in self.azure_openai_endpoint
                    and self.azure_openai_api_key.get_secret_value())

    @property
    def embed_provider(self) -> str | None:
        if self.azure_configured:
            return "azure"
        if self.openai_api_key.get_secret_value():
            return "openai"
        return None

    @property
    def embeddings_configured(self) -> bool:
        return self.embed_provider is not None

    @property
    def voice_key(self) -> str:
        for k in (self.voice_api_key, self.openai_api_key):
            if k.get_secret_value():
                return k.get_secret_value()
        return self.chat_api_key.get_secret_value() if not self.chat_endpoint else ""

    @property
    def embed_model(self) -> str:
        return self.azure_deployment_embed if self.embed_provider == "azure" else self.openai_embed_model


@lru_cache
def get_settings() -> Settings:
    return Settings()
