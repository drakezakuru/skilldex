"""Environment-backed configuration without leaking secrets into logs."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WORKSPACE_ROOT = PROJECT_ROOT.parent


class ConfigError(RuntimeError):
    """Raised when required configuration is absent or malformed."""


def load_env_file(path: Path) -> None:
    """Load a tiny KEY=VALUE .env file without overriding real env vars."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on", "да"}


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer") from exc


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number") from exc


def _path(name: str, default: Path) -> Path:
    raw = os.environ.get(name, "").strip()
    path = Path(raw).expanduser() if raw else default
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


@dataclass(slots=True)
class Config:
    bot_token: str = ""
    admin_ids: frozenset[int] = field(default_factory=frozenset)
    db_path: Path = PROJECT_ROOT / "data" / "skilldex.db"
    data_dir: Path = PROJECT_ROOT / "data"
    library_dir: Path = PROJECT_ROOT / "data" / "library"
    tmp_dir: Path = PROJECT_ROOT / "data" / "tmp"
    local_skills_dir: Path | None = None
    auto_import_local: bool = True

    inception_api_key: str = ""
    inception_base_url: str = "https://api.inceptionlabs.ai/v1"
    inception_model: str = "mercury-3"
    ai_max_tokens: int = 3000
    ai_timeout: float = 90.0
    ai_history_messages: int = 8
    max_context_chars: int = 14000
    promo_block: str = ""
    hilrag_url: str = ""
    hilrag_timeout: float = 8.0
    api_key: str = ""
    api_host: str = "127.0.0.1"
    api_port: int = 8791
    premium_stars_price: int = 50
    premium_usdt_price: float = 1.0
    premium_rub_price: float = 99.0
    cryptobot_token: str = ""
    lolz_token: str = ""
    lolz_merchant_id: str = ""
    lolz_merchant_token: str = ""
    lolz_currency: str = "RUB"
    lolz_callback_url: str = ""
    manual_crypto_wallets: str = ""
    pay_currency: str = "RUB"
    bitget_api_key: str = ""
    bitget_api_secret: str = ""
    bitget_passphrase: str = ""
    rub_per_usdt: float = 90.0
    uncensored_base_url: str = ""
    uncensored_api_key: str = ""
    uncensored_model: str = "qwen35-4b"
    uncensored_fallback_base_url: str = ""
    uncensored_fallback_api_key: str = ""
    uncensored_fallback_model: str = "qwen35-2b"

    github_token: str = ""
    clawhub_base_url: str = "https://clawhub.ai"
    http_timeout: float = 60.0
    max_download_bytes: int = 30_000_000
    max_import_skills: int = 80

    premium_emoji_path: Path = PROJECT_ROOT / "data" / "premium_emoji.json"
    prompts_seed_path: Path = PROJECT_ROOT / "data" / "prompts.json"
    import_roots: tuple[Path, ...] = (WORKSPACE_ROOT, PROJECT_ROOT)

    @classmethod
    def from_env(cls, require_token: bool = True) -> Config:
        load_env_file(PROJECT_ROOT / ".env")

        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if require_token and not token:
            raise ConfigError(
                "TELEGRAM_BOT_TOKEN is missing. Create a bot in @BotFather and put the token in .env"
            )

        admin_ids: set[int] = set()
        for item in os.environ.get("ADMIN_IDS", "").replace(";", ",").split(","):
            item = item.strip()
            if not item:
                continue
            try:
                admin_ids.add(int(item))
            except ValueError as exc:
                raise ConfigError("ADMIN_IDS must contain numeric Telegram IDs") from exc

        default_local = WORKSPACE_ROOT / "documents" / "skills"
        local_raw = os.environ.get("LOCAL_SKILLS_DIR", "").strip()
        local_dir = _path("LOCAL_SKILLS_DIR", default_local) if local_raw else default_local
        if not local_dir.exists():
            local_dir = None

        data_dir = _path("DATA_DIR", PROJECT_ROOT / "data")
        db_path = _path("DB_PATH", data_dir / "skilldex.db")
        library_dir = _path("LIBRARY_DIR", data_dir / "library")
        tmp_dir = _path("TMP_DIR", data_dir / "tmp")

        roots = [WORKSPACE_ROOT.resolve(), PROJECT_ROOT.resolve()]
        for raw in os.environ.get("IMPORT_ROOTS", "").split(os.pathsep):
            if raw.strip():
                roots.append(Path(raw).expanduser().resolve())

        cfg = cls(
            bot_token=token,
            admin_ids=frozenset(admin_ids),
            db_path=db_path,
            data_dir=data_dir,
            library_dir=library_dir,
            tmp_dir=tmp_dir,
            local_skills_dir=local_dir,
            auto_import_local=_bool("AUTO_IMPORT_LOCAL", True),
            inception_api_key=os.environ.get("INCEPTION_API_KEY", "").strip(),
            inception_base_url=os.environ.get(
                "INCEPTION_BASE_URL", "https://api.inceptionlabs.ai/v1"
            ).rstrip("/"),
            inception_model=os.environ.get("INCEPTION_MODEL", "mercury-3").strip(),
            ai_max_tokens=_int("AI_MAX_TOKENS", 3000),
            ai_timeout=_float("AI_TIMEOUT_SECONDS", 90.0),
            ai_history_messages=_int("AI_HISTORY_MESSAGES", 8),
            max_context_chars=_int("AI_MAX_CONTEXT_CHARS", 14000),
            promo_block=os.environ.get("PROMO_BLOCK", "").replace("\\n", "\n").strip(),
            hilrag_url=os.environ.get("HILRAG_URL", "").strip().rstrip("/"),
            hilrag_timeout=_float("HILRAG_TIMEOUT", 8.0),
            api_key=os.environ.get("SKILLDEX_API_KEY", "").strip(),
            api_host=os.environ.get("SKILLDEX_API_HOST", "127.0.0.1").strip() or "127.0.0.1",
            api_port=_int("SKILLDEX_API_PORT", 8791),
            premium_stars_price=_int("PREMIUM_STARS_PRICE", 50),
            premium_usdt_price=_float("PREMIUM_USDT_PRICE", 1.0),
            premium_rub_price=_float("PREMIUM_RUB_PRICE", 99.0),
            cryptobot_token=os.environ.get("CRYPTO_PAY_TOKEN", "").strip(),
            lolz_token=os.environ.get("LOLZ_TOKEN", "").strip(),
            lolz_merchant_id=os.environ.get("LOLZ_MERCHANT_ID", "").strip(),
            lolz_merchant_token=os.environ.get("LOLZ_MERCHANT_TOKEN", "").strip(),
            lolz_currency=os.environ.get("LOLZ_CURRENCY", "RUB").strip() or "RUB",
            lolz_callback_url=os.environ.get("LOLZ_CALLBACK_URL", "").strip(),
            manual_crypto_wallets=os.environ.get("MANUAL_CRYPTO_WALLETS", "").strip(),
            pay_currency=os.environ.get("PAY_CURRENCY", "RUB").strip() or "RUB",
            bitget_api_key=os.environ.get("BITGET_API_KEY", "").strip(),
            bitget_api_secret=os.environ.get("BITGET_API_SECRET", "").strip(),
            bitget_passphrase=os.environ.get("BITGET_PASSPHRASE", "").strip(),
            rub_per_usdt=_float("CRYPTOPAY_RUB_PER_USDT", 90.0),
            uncensored_base_url=os.environ.get("UNCENSORED_BASE_URL", "").strip().rstrip("/"),
            uncensored_api_key=os.environ.get("UNCENSORED_API_KEY", "").strip(),
            uncensored_model=os.environ.get("UNCENSORED_MODEL", "qwen35-4b").strip(),
            uncensored_fallback_base_url=os.environ.get(
                "UNCENSORED_FALLBACK_BASE_URL", ""
            ).strip().rstrip("/"),
            uncensored_fallback_api_key=os.environ.get(
                "UNCENSORED_FALLBACK_API_KEY", ""
            ).strip(),
            uncensored_fallback_model=os.environ.get(
                "UNCENSORED_FALLBACK_MODEL", "qwen35-2b"
            ).strip(),
            github_token=os.environ.get("GITHUB_TOKEN", "").strip(),
            clawhub_base_url=os.environ.get(
                "CLAWHUB_BASE_URL", "https://clawhub.ai"
            ).rstrip("/"),
            http_timeout=_float("HTTP_TIMEOUT_SECONDS", 60.0),
            max_download_bytes=_int("MAX_DOWNLOAD_BYTES", 30_000_000),
            max_import_skills=_int("MAX_IMPORT_SKILLS", 80),
            premium_emoji_path=_path(
                "PREMIUM_EMOJI_PATH", PROJECT_ROOT / "data" / "premium_emoji.json"
            ),
            prompts_seed_path=_path(
                "PROMPTS_SEED_PATH", PROJECT_ROOT / "data" / "prompts.json"
            ),
            import_roots=tuple(dict.fromkeys(roots)),
        )
        cfg.ensure_dirs()
        return cfg

    def ensure_dirs(self) -> None:
        for path in (self.data_dir, self.library_dir, self.tmp_dir, self.db_path.parent):
            path.mkdir(parents=True, exist_ok=True)

    def is_admin(self, user_id: int | None) -> bool:
        return user_id is not None and user_id in self.admin_ids

    def assert_import_path(self, raw: str | Path) -> Path:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = (PROJECT_ROOT / path).resolve()
        else:
            path = path.resolve()
        for root in self.import_roots:
            try:
                path.relative_to(root)
                return path
            except ValueError:
                continue
        raise ConfigError("Path is outside the allowed import roots")
