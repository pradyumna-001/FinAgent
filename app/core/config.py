from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )
    CORS_ALLOW_ORIGINS: list[str] = Field(
        default=["http://localhost:5173", "http://127.0.0.1:5173"],
        description="Allowed CORS origins (JSON array in env)",
    )

    DATABASE_URL: str = Field(..., description="Async DSN, e.g. postgresql+asyncpg://")
    MIGRATION_DATABASE_URL: str = Field(..., description="Sync DSN for Alembic, e.g. postgresql+psycopg://")
    REDIS_URL: str = Field(..., description="Redis URL for Celery and SSE")
    SECRET_KEY: str = Field(..., description="FastAPI secret key")
    NVIDIA_API_KEY: str = Field(..., description="NVIDIA API key")
    TAVILY_API_KEY: str = Field(..., description="Tavily API key")
    TAVILY_OPEN_URL: str = Field(default="http://tavily-open:8000/tavily/search", description="Tavily-Open API URL")
    TAVILY_OPEN_ENABLED: bool = Field(default=True, description="Enable tavily-open fallback")
    TINYSEARCH_API_KEY: str | None = Field(
        default=None, description="TinySearch API key (optional; degrades to TinySearchConfigError if missing)"
    )
    TINYSEARCH_BASE_URL: str = Field(
        default="https://api.search.tinyfish.ai", description="TinySearch API base URL"
    )
    FEEDS_ENABLED: bool = Field(default=True, description="Enable the feeds fallback service")
    FEEDS_DB_PATH: str = Field(
        default="data/feeds.db", description="SQLite path for cached feed items"
    )
    FEEDS_REQUEST_TIMEOUT_S: float = Field(
        default=10.0, description="HTTP timeout per feed fetch (seconds)"
    )
    FEEDS_POLL_INTERVAL_MINUTES: int = Field(
        default=60, description="Feed polling interval (minutes)"
    )
    FEEDS_SITES: list[str] = Field(
        default=[
            "exame.com",
            "infomoney.com.br",
            "moneytimes.com.br",
            "seudinheiro.com",
            "braziljournal.com",
            "cnnbrasil.com.br",
        ],
        description="Financial sites to poll for feeds",
    )
    FEEDS_CLOUDFLARE_BLOCKED: list[str] = Field(
        default=["exame.com", "moneytimes.com.br", "seudinheiro.com"],
        description="Sites known to be Cloudflare-blocked; degraded with a flag",
    )
    FEEDS_TICKERS: list[str] = Field(
        default=["PETR4", "VALE3", "ITUB4"],
        description="Tickers to match against feed items",
    )
    INFOMONEY_ENABLED: bool = Field(
        default=True, description="Enable the InfoMoney wp-json last-resort search (issue #202)"
    )
    INFOMONEY_BASE_URL: str = Field(
        default="https://www.infomoney.com.br/wp-json/wp/v2/posts",
        description="InfoMoney WordPress wp-json posts endpoint",
    )
    INFOMONEY_REQUEST_TIMEOUT_S: float = Field(
        default=10.0, description="HTTP timeout per InfoMoney search (seconds)"
    )
    SEARCH_CHAIN_MIN_MENTIONS: int = Field(
        default=3,
        ge=1,
        description="Minimum ticker mentions in top 10 for a search-chain source to serve (issue #202)",
    )
    SEARCH_CHAIN_MIN_DATED: int = Field(
        default=8,
        ge=1,
        description="Minimum dated articles within 30 days in top 10 for TinySearch primary to serve (issue #202)",
    )
    NVIDIA_BASE_URL: str = Field(default="https://integrate.api.nvidia.com/v1", description="NVIDIA base URL")
    NVIDIA_MODEL: str = Field(default="openai/gpt-oss-20b", description="Primary NVIDIA model")
    NVIDIA_FALLBACK_MODEL: str = Field(default="openai/gpt-oss-20b", description="Fallback model")
    NVIDIA_NEMOTRON_MODEL: str = Field(default="nvidia/nemotron-3-ultra", description="Nemotron 3 Ultra model for editor agent")
    LANGCHAIN_API_KEY: str | None = Field(default=None, description="LangSmith API key")
    LANGCHAIN_TRACING_V2: str = Field(default="false", description="Enable LangSmith tracing")
    TELEGRAM_BOT_TOKEN: str | None = Field(default=None, description="Telegram bot token; absent in dev/CI")
    TELEGRAM_CHAT_ID: int | None = Field(default=None, description="Gestor chat ID for note delivery")
    TELEGRAM_POLL_TIMEOUT_S: int = Field(default=30, description="Long-polling timeout per getUpdates call")
    APPROVAL_TIMEOUT_S: int = Field(default=1800, description="Time budget to await a gestor decision")
    HEALTHCHECKS_IO_URL: str | None = Field(default=None, description="Healthchecks.io ping URL for deploy watchdog")

settings = Settings()
