"""Settings for the WRC SHIRONO broker, read from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _list(name: str) -> list[str]:
    raw = os.environ.get(name, "")
    return [item.strip().lower() for item in raw.split(",") if item.strip()]


@dataclass
class Settings:
    # Path of the SQLite database file.
    database_path: str = "shirono.db"

    # Signs session cookies and encrypts stored Sunshine passwords.
    # Generate with: python -m shirono_broker.keygen
    secret_key: str = ""

    # OpenID Connect (Microsoft Entra ID, Okta, Google Workspace, Keycloak, ...)
    oidc_metadata_url: str = ""  # e.g. https://login.microsoftonline.com/<tenant>/v2.0/.well-known/openid-configuration
    oidc_client_id: str = ""
    oidc_client_secret: str = ""
    oidc_groups_claim: str = "groups"

    # Who counts as an administrator: listed e-mails, or members of this group.
    admin_emails: list[str] = field(default_factory=list)
    admin_group: str = ""

    # Only these e-mail domains may sign in (empty = any account the IdP accepts).
    allowed_domains: list[str] = field(default_factory=list)

    # Sign-in lasts this many hours before the artist must sign in again.
    session_hours: int = 8

    # Cookies only over HTTPS. Turn off only for local development.
    secure_cookies: bool = True

    # Trust X-Forwarded-For from a reverse proxy in front of the broker.
    trust_proxy_headers: bool = False

    # Development only: sign in by typing an e-mail, with no identity provider.
    dev_login: bool = False

    # Development only: accept Sunshine hosts without a pinned certificate.
    allow_insecure_tls: bool = False

    # How long to wait for Sunshine to finish a pairing handshake (seconds).
    pairing_timeout: float = 30.0

    # Daily check-in: devices can only connect after the artist starts a shift here
    # (SSO + MFA). Access turns off automatically after shift_hours.
    daily_checkin: bool = True
    shift_hours: float = 10.0
    # Starting or extending a shift needs a sign-in (with MFA) no older than this.
    checkin_reauth_minutes: float = 15.0

    # How often the broker turns expired devices off on the hosts (seconds). 0 = never.
    sync_interval: float = 60.0

    @property
    def oidc_enabled(self) -> bool:
        return bool(self.oidc_metadata_url and self.oidc_client_id)

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_path=os.environ.get("SHIRONO_DATABASE", "shirono.db"),
            secret_key=os.environ.get("SHIRONO_SECRET_KEY", ""),
            oidc_metadata_url=os.environ.get("SHIRONO_OIDC_METADATA_URL", ""),
            oidc_client_id=os.environ.get("SHIRONO_OIDC_CLIENT_ID", ""),
            oidc_client_secret=os.environ.get("SHIRONO_OIDC_CLIENT_SECRET", ""),
            oidc_groups_claim=os.environ.get("SHIRONO_OIDC_GROUPS_CLAIM", "groups"),
            admin_emails=_list("SHIRONO_ADMIN_EMAILS"),
            admin_group=os.environ.get("SHIRONO_ADMIN_GROUP", ""),
            allowed_domains=_list("SHIRONO_ALLOWED_DOMAINS"),
            session_hours=int(os.environ.get("SHIRONO_SESSION_HOURS", "8")),
            secure_cookies=_bool("SHIRONO_SECURE_COOKIES", True),
            trust_proxy_headers=_bool("SHIRONO_TRUST_PROXY_HEADERS", False),
            dev_login=_bool("SHIRONO_DEV_LOGIN", False),
            allow_insecure_tls=_bool("SHIRONO_ALLOW_INSECURE_TLS", False),
            pairing_timeout=float(os.environ.get("SHIRONO_PAIRING_TIMEOUT", "30")),
            daily_checkin=_bool("SHIRONO_DAILY_CHECKIN", True),
            shift_hours=float(os.environ.get("SHIRONO_SHIFT_HOURS", "10")),
            checkin_reauth_minutes=float(os.environ.get("SHIRONO_CHECKIN_REAUTH_MINUTES", "15")),
            sync_interval=float(os.environ.get("SHIRONO_SYNC_INTERVAL", "60")),
        )

    def validate(self) -> None:
        if not self.secret_key:
            raise RuntimeError("SHIRONO_SECRET_KEY is not set. Generate one with: python -m shirono_broker.keygen")
        if not self.oidc_enabled and not self.dev_login:
            raise RuntimeError(
                "No sign-in method configured. Set SHIRONO_OIDC_METADATA_URL and SHIRONO_OIDC_CLIENT_ID "
                "(or SHIRONO_DEV_LOGIN=1 for local development only)."
            )
        if not 0 < self.shift_hours <= 24:
            raise RuntimeError("SHIRONO_SHIFT_HOURS must be between 0 and 24.")
        if self.oidc_enabled and self.dev_login:
            raise RuntimeError("SHIRONO_DEV_LOGIN must not be enabled when single sign-on is configured.")
