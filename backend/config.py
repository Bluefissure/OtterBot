import os
import re
from collections.abc import Iterator
from decimal import Decimal
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretBytes, SecretStr, field_validator
from pydantic_settings import BaseSettings
from sqlalchemy import URL


class Settings(BaseSettings):
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "otterbot"
    postgres_password: SecretStr = Field(min_length=1)
    postgres_db: str = "otterbot"

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


class MCPSettings(Settings):
    mcp_redis_url: SecretStr = SecretStr('redis://127.0.0.1:6379/0')
    mcp_allowed_hosts: list[str] = ['127.0.0.1:*', 'localhost:*', 'mcp:8002']
    mcp_allowed_origins: list[str] = []

    @field_validator('mcp_allowed_origins')
    @classmethod
    def exact_origins(cls, origins: list[str]) -> list[str]:
        for origin in origins:
            url = urlsplit(origin)
            if (not url.hostname or url.username is not None or '*' in origin or url.port == 0
                    or origin != f'{url.scheme}://{url.netloc}'
                    or not (url.scheme == 'https' or url.scheme == 'http'
                            and url.hostname in {'localhost', '127.0.0.1', '::1'})):
                raise ValueError('Expected an exact HTTPS or loopback HTTP origin')
        return origins


class ChatSettings(BaseSettings):
    agent_provider: Literal['openai', 'anthropic'] = 'openai'
    agent_model: str = Field(min_length=1)
    agent_base_url: str | None = None
    agent_api_key: SecretStr = Field(min_length=1)
    agent_mcp_url: str = 'http://127.0.0.1:8002/mcp'
    agent_mcp_key: SecretStr = Field(min_length=1)
    agent_redis_url: SecretStr = SecretStr('redis://127.0.0.1:6379/0')
    agent_cost_usd: Decimal | None = Field(default=None, gt=0)
    agent_timeout: int = Field(default=40, ge=1, le=60)
    agent_requests: int = Field(default=5, ge=1, le=10)
    agent_tool_calls: int = Field(default=10, ge=1, le=20)
    agent_tokens: int = Field(default=16000, ge=1, le=100000)


class BotSettings(ChatSettings):
    qq_app_id: str = Field(min_length=1)
    qq_app_secret: SecretStr = Field(min_length=1)


def group_socket() -> Path:
    return Path(os.getenv("OTTERBOT_GROUP_SOCKET", ""))


def amqp_url() -> str | None:
    return os.getenv("AMQP_URL")


def bird_hunts_only() -> bool:
    return os.getenv("BIRD_HUNTS_ONLY") == "1"


def fate_disabled() -> bool:
    return os.getenv("FATE_DISABLED") == "1"


def fate_audit_seconds() -> int:
    value = int(os.getenv("FATE_AUDIT_SECONDS", "0"))
    if value and not 3600 <= value <= 86400:
        raise ValueError("FATE_AUDIT_SECONDS must be 0 or 3600..86400")
    return value


def bird_map_cache_dir() -> str:
    return os.getenv("BIRD_MAP_CACHE_DIR", "/tmp/bird-map-cache")


# Optional web features read only their keys, without caching credentials or
# making BaseSettings enumerate the whole environment per request.
def web_origin() -> str:
    value = os.getenv("OTTERBOT_WEB_ORIGIN", "")
    url = urlsplit(value)
    if url.scheme != "https" or not url.hostname or url.username or value != f"https://{url.netloc}":
        return ""
    return value


class SMTPSettings(BaseModel):
    host: str
    port: int
    tls: str
    sender: str
    username: str
    password: SecretStr = Field(repr=False)


def smtp_settings() -> SMTPSettings | None:
    port = os.getenv("OTTERBOT_SMTP_PORT", "")
    if not (port.isascii() and port.isdigit() and len(port) <= 5 and 0 < int(port) <= 65535):
        return None
    tls = os.getenv("OTTERBOT_SMTP_TLS")
    host = os.getenv("OTTERBOT_SMTP_HOST")
    sender = os.getenv("OTTERBOT_SMTP_FROM")
    username = os.getenv("OTTERBOT_SMTP_USERNAME")
    password = os.getenv("OTTERBOT_SMTP_PASSWORD")
    if tls not in ("ssl", "starttls") or not host or not sender or not username or not password:
        return None
    return SMTPSettings(host=host, port=int(port), tls=tls, sender=sender,
                        username=username, password=SecretStr(password))


def qq_connect_app_id() -> str | None:
    return os.getenv("OTTERBOT_QQ_CONNECT_APP_ID")


class QQConnectSettings(BaseModel):
    app_id: str
    app_secret: SecretStr = Field(repr=False)
    redirect_uri: str
    bridge_key: SecretBytes = Field(repr=False)


def qq_connect_settings(origin: str) -> QQConnectSettings | None:
    app_id = qq_connect_app_id()
    app_secret = os.getenv("OTTERBOT_QQ_CONNECT_APP_SECRET")
    if not origin or not app_secret or not app_id:
        return None
    redirect = os.getenv("OTTERBOT_QQ_CONNECT_REDIRECT_URI", "")
    key = os.getenv("OTTERBOT_QQ_BRIDGE_SECRET", "")
    if not redirect and not key:
        redirect = origin + "/api/account/callback"
    elif (origin != "https://v2.xn--v9x.net" or redirect != "https://xn--v9x.net/api/qqcallback"
          or not re.fullmatch(r"[!-~]{32,}", key) or key == app_secret):
        return None
    return QQConnectSettings(app_id=app_id, app_secret=SecretStr(app_secret),
                             redirect_uri=redirect, bridge_key=SecretBytes(key.encode("ascii")))


def group_union_issuer() -> str | None:
    return os.getenv("OTTERBOT_GROUP_UNION_ISSUER")


class QQGroupSettings(BaseModel):
    app_id: str
    app_secret: SecretStr = Field(repr=False)
    union_issuer: str


def qq_group_settings() -> QQGroupSettings | None:
    app_id = os.getenv("QQ_APP_ID")
    secret = os.getenv("QQ_APP_SECRET")
    issuer = group_union_issuer()
    if not app_id or not secret or not issuer:
        return None
    return QQGroupSettings(app_id=app_id, app_secret=SecretStr(secret), union_issuer=issuer)


def web_admin_ids() -> Iterator[str]:
    return (value.strip().lower() for value in os.getenv("OTTERBOT_ADMIN_USER_IDS", "").split(","))


def see_api_key() -> SecretStr:
    return SecretStr(os.getenv("SEE_API_KEY", "").strip())
