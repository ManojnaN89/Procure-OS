import logging
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=REPO_ROOT / ".env", extra="ignore")

    # dev (the default: development and the demo companies) or production (P2P_ENV=production): production turns the
    # development super admin and the demo commands off and refuses to start without real secrets (check_startup)
    p2p_env: Literal["dev", "production"] = "dev"
    control_database_url: str = "postgresql+psycopg://p2p:change-me@127.0.0.1:5440/p2p_control"
    app_database_user: str = ""  # empty means <control database name>_app: the app's own restricted login
    app_database_password: str = ""  # required: in .env only
    tenant_secret_key: str = ""
    jwt_secret: str = ""
    smtp_host: str = "127.0.0.1"  # not "localhost": on some machines that name adds 0.2 s to every new connection
    smtp_port: int = 1025
    smtp_starttls: bool = False
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_sender: str = ""  # defaults to the authenticated address, or the local development sender
    public_base_url: str = (
        ""  # where the links in emails point; empty means this server's own port (platform/public_url.py)
    )
    uvicorn_port: str = ""
    port: str = ""
    mail_domain: str = "cbcpl.example"  # replies come back to name+TAG@this domain
    mailpit_url: str = "http://127.0.0.1:8025"
    imap_host: str = ""  # set these four to read a real mailbox instead of Mailpit
    imap_user: str = ""
    imap_password: str = ""
    imap_folder: str = "INBOX"
    groq_api_key: str = ""
    gemini_api_key: str = ""
    anthropic_api_key: str = ""
    openrouter_api_key: str = ""
    nvidia_api_key: str = ""
    model_limits: str = (
        ""  # JSON: {"provider/model": {"rpm": 30, "tpm": 8000, "rpd": 1000}}; empty means the defaults in the gateway
    )
    model_routes: str = ""  # JSON: {"step name": [["provider", "model"], ...]}; empty means the defaults in the gateway
    model_prices: str = (
        ""  # JSON: [{"provider", "model", "effective_from", "usd_in_per_mtok", "usd_out_per_mtok"}], added
    )
    # to data/reference/model_prices.csv (a row for the same model and date replaces the file's)
    extra_modules: str = ""  # comma-separated modules imported at startup; they register tools and executors
    storage_dir: str = ""  # empty means storage/ in the repository (git-ignored)
    reference_dir: str = ""  # empty means data/reference in the repository
    login_ip_max_failures: int = 20  # failed sign-ins from one address in the window before it is refused
    login_ip_window_seconds: int = 600
    upload_max_per_minute: int = 30  # per signed-in person
    model_calls_max_per_minute: int = 20  # per signed-in person: the assistant, explain-this-invoice
    api_docs: bool = False  # true (API_DOCS=true) serves /docs, /redoc and /openapi.json; off for everyone else
    # development and demo only (platform/dev_switch.py; remove before release): one super admin who switches users
    dev_superadmin: bool = False
    superadmin_email: str = ""
    superadmin_password: str = ""  # in .env only, never in the repository
    odoo_api_key: str = ""
    odoo_company_id: str = ""
    odoo_database: str = ""
    odoo_tenant: str = ""
    odoo_url: str = ""
    sap_sandbox_api_key: str = ""
    sap_sandbox_source: str = ""
    sap_test_bearer_token: str = ""
    sap_test_password: str = ""
    sap_test_posting_source: str = ""
    sap_test_source: str = ""
    sap_test_user: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()


def is_production() -> bool:
    return get_settings().p2p_env == "production"


MIN_PRODUCTION_SECRET = 32  # characters of JWT_SECRET in production (it signs every token and link)
DEFAULT_DB_PASSWORD = "change-me"  # noqa: S105 - the default address's placeholder, refused in production


def startup_problems(s: Settings) -> list[str]:
    """What is unsafe to run in production. Names the settings only, never their values."""
    required = {
        "JWT_SECRET": s.jwt_secret,
        "TENANT_SECRET_KEY": s.tenant_secret_key,
        "APP_DATABASE_PASSWORD": s.app_database_password,
    }
    problems = [f"{name} is empty" for name, value in required.items() if not value]
    if s.jwt_secret and len(s.jwt_secret) < MIN_PRODUCTION_SECRET:
        problems.append(f"JWT_SECRET is shorter than {MIN_PRODUCTION_SECRET} characters")
    try:
        default_password = make_url(s.control_database_url).password == DEFAULT_DB_PASSWORD
    except ArgumentError:
        default_password = False  # an address that cannot be read fails at the first connection, with its own error
    if default_password:
        problems.append(f"CONTROL_DATABASE_URL still has the default password '{DEFAULT_DB_PASSWORD}'")
    return problems


def check_startup() -> None:
    """Called once when the API or the worker starts: in production refuse to start on any problem; in dev only warn."""
    s = get_settings()
    problems = startup_problems(s)
    if problems and s.p2p_env == "production":
        raise RuntimeError("refusing to start in production: " + "; ".join(problems))
    for problem in problems:
        logging.getLogger("p2p.config").warning("not safe for production: %s", problem)


DEV_TOOLSET = ("p2p", "agents", "demo")  # the development-only agent toolset (a fake payment release tool)


def extra_modules(s: Settings) -> list[str]:
    """The modules EXTRA_MODULES names. Production takes only the platform's own (p2p.*), never the development toolset."""
    names = [m.strip() for m in s.extra_modules.split(",") if m.strip()]
    if s.p2p_env == "production":
        for name in names:
            if not name.startswith("p2p.") or tuple(name.split(".")[:3]) == DEV_TOOLSET:
                raise RuntimeError(f"refusing to start in production: EXTRA_MODULES may not load '{name}'")
    return names
