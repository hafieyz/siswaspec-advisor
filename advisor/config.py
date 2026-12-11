"""All configuration comes from environment variables, read once at startup.

Secrets (API keys, the database URL, the IP-hash salt) live only in Railway's
environment, never in the repo.
"""
import os
from dataclasses import dataclass, field


# The site's primary domain, its www alias, and the old Netlify address (which
# now redirects to the primary domain but may still be open in a tab).
DEFAULT_ORIGINS = 'https://siswaspecs.com,https://www.siswaspecs.com,https://siswaspec.netlify.app'


def _env(name: str, default: str = '') -> str:
    # A blank value means "not set": GitHub Actions passes an unset repository
    # variable (${{ vars.X }}) as an empty string, and Railway can hold blank
    # variables too. Without this, PRIMARY_BASE_URL='' would replace the
    # DeepSeek default and every request would fail.
    return (os.environ.get(name) or '').strip() or default


def _float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        return default


def _int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        return default


@dataclass(frozen=True)
class ModelConfig:
    """One OpenAI-compatible chat model. Switching provider is a config change."""
    base_url: str
    model: str
    api_key: str
    # USD per million tokens, used to keep the daily spend total.
    usd_per_m_input: float
    usd_per_m_output: float
    # Output limit per model call (text plus tool-call arguments). A reply
    # coaxed into an off-topic essay stops here instead of running up the
    # bill; a normal answer with three cards uses about 200-300.
    max_reply_tokens: int = 600

    @property
    def configured(self) -> bool:
        return bool(self.base_url and self.model and self.api_key)


@dataclass(frozen=True)
class Settings:
    primary: ModelConfig
    backup: ModelConfig
    allowed_origins: list[str]
    site_base: str
    api_base: str
    database_url: str
    ip_hash_salt: str
    messages_per_ip_per_day: int = 30
    max_message_chars: int = 500
    max_agent_body_bytes: int = 1_048_576
    daily_cap_usd: float = 3.0
    history_window: int = 12
    # Model calls per reply. Course and budget in one message take five
    # (requirements, show_peers, search, show_laptops, the reply); the rest is
    # slack so one extra step doesn't end the reply before the cards.
    max_tool_rounds: int = 7
    catalog_refresh_seconds: int = 3600
    # A shop whose prices are older than this is left out of the catalog
    # (the site hides it from Cari Model at the same age).
    listing_max_age_days: int = 60
    llm_timeout_seconds: float = 45.0
    # POST /event: per hashed IP, held in memory only (UI/UX spec, Measurement)
    events_per_ip_per_window: int = 30
    event_window_seconds: int = 600
    # GET /match (Quick Match): per hashed IP, same window, in memory only
    matches_per_ip_per_window: int = 60
    extra: dict = field(default_factory=dict)


def load_settings() -> Settings:
    return Settings(
        primary=ModelConfig(
            base_url=_env('PRIMARY_BASE_URL', 'https://api.deepseek.com'),
            model=_env('PRIMARY_MODEL', 'deepseek-v4-flash'),
            api_key=_env('PRIMARY_API_KEY'),
            usd_per_m_input=_float('PRIMARY_USD_PER_M_INPUT', 0.14),
            usd_per_m_output=_float('PRIMARY_USD_PER_M_OUTPUT', 0.28),
            max_reply_tokens=_int('MAX_REPLY_TOKENS', 600),
        ),
        backup=ModelConfig(
            base_url=_env('BACKUP_BASE_URL'),
            model=_env('BACKUP_MODEL'),
            api_key=_env('BACKUP_API_KEY'),
            usd_per_m_input=_float('BACKUP_USD_PER_M_INPUT', 0.0),
            usd_per_m_output=_float('BACKUP_USD_PER_M_OUTPUT', 0.0),
            max_reply_tokens=_int('MAX_REPLY_TOKENS', 600),
        ),
        allowed_origins=[o.strip() for o in
                         _env('ADVISOR_ALLOWED_ORIGINS', DEFAULT_ORIGINS).split(',')
                         if o.strip()],
        site_base=_env('SITE_BASE', 'https://siswaspecs.com').rstrip('/'),
        api_base=_env('API_BASE', 'https://api-production-60dc.up.railway.app').rstrip('/'),
        database_url=_env('DATABASE_URL'),
        ip_hash_salt=_env('IP_HASH_SALT'),
        messages_per_ip_per_day=_int('MESSAGES_PER_IP_PER_DAY', 30),
        max_message_chars=_int('MAX_MESSAGE_CHARS', 500),
        max_agent_body_bytes=_int('MAX_AGENT_BODY_BYTES', 1_048_576),
        daily_cap_usd=_float('DAILY_CAP_USD', 3.0),
        listing_max_age_days=_int('LISTING_MAX_AGE_DAYS', 60),
    )
