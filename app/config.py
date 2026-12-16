"""Application settings, read from environment variables or a `.env` file."""

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_SECRET = "dev-secret-change-me"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    environment: str = "development"  # development | production | test
    database_url: str = "sqlite:///./blog.db"
    secret_key: str = DEFAULT_SECRET

    log_level: str = "INFO"
    log_json: bool | None = None  # None: JSON lines in production, readable console output otherwise

    # Site identity (used in templates, feeds and e-mails)
    site_name: str = "My Blog"
    site_tagline: str = "Thoughts, stories and notes."
    base_url: str = "http://127.0.0.1:8000"  # absolute URLs in feeds, sitemap, e-mails
    posts_per_page: int = 6

    # E-mail (without SMTP_HOST, e-mails are only written to the log)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = True
    smtp_from: str = "My Blog <blog@example.com>"

    # Delivery of new-post e-mails: failed sends are retried with exponential backoff
    # (base, 2x base, 4x base ... seconds) until `email_max_attempts` is used up.
    email_max_attempts: int = 5
    email_retry_base_seconds: int = 300
    email_batch_size: int = 100  # e-mails sent per scheduler run

    # Background scheduler (publishes scheduled posts and notifies subscribers)
    scheduler_enabled: bool = True
    scheduler_interval_seconds: int = 30

    # Uploads
    upload_dir: str = "uploads"
    max_upload_mb: int = 5

    # Security
    bcrypt_rounds: int = 12
    rate_limit_enabled: bool = True
    login_max_attempts: int = 5
    login_lockout_minutes: int = 15
    comment_rate_limit: int = 5  # comments per IP per 10 minutes
    subscribe_rate_limit: int = 5  # sign-ups per IP per hour
    session_max_age_days: int = 7

    @property
    def json_logs(self) -> bool:
        return self.is_production if self.log_json is None else self.log_json

    @property
    def is_production(self) -> bool:
        return self.environment == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
