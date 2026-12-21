"""Auto-confirmed crypto transfer payment for premium.

Ported from shop-magnum's crypto_transfer service: a fixed wallet plus an exact
USDT amount with a unique cent tag, auto-confirmed by polling Bitget deposit
records. Works only when Bitget API keys are configured; otherwise the caller
should fall back to manual confirmation.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

import aiohttp

from .config import Config

ASSET_DECIMALS = {"BTC": 8, "BNB": 8, "SOL": 8}


class BitgetError(RuntimeError):
    pass


class BitgetClient:
    """HMAC-signed client for the Bitget spot wallet deposit endpoints."""

    BASE_URL = "https://api.bitget.com"

    def __init__(self, cfg: Config, timeout: float = 15.0):
        self.api_key = cfg.bitget_api_key
        self.api_secret = cfg.bitget_api_secret
        self.passphrase = cfg.bitget_passphrase
        self.timeout = timeout

    @property
    def configured(self) -> bool:
        return bool(self.api_key and self.api_secret and self.passphrase)

    def _sign(self, timestamp: str, path: str, query: str) -> str:
        payload = timestamp + "GET" + path + (f"?{query}" if query else "")
        digest = hmac.new(self.api_secret.encode(), payload.encode(), hashlib.sha256).digest()
        return base64.b64encode(digest).decode()

    async def _get(self, path: str, params: dict[str, str]) -> object:
        if not self.configured:
            raise BitgetError("Bitget не настроен")
        query = urlencode(params)
        timestamp = str(int(time.time() * 1000))
        headers = {
            "ACCESS-KEY": self.api_key,
            "ACCESS-SIGN": self._sign(timestamp, path, query),
            "ACCESS-TIMESTAMP": timestamp,
            "ACCESS-PASSPHRASE": self.passphrase,
            "Content-Type": "application/json",
            "locale": "en-US",
        }
        timeout = aiohttp.ClientTimeout(total=self.timeout, connect=5)
        url = self.BASE_URL + path + (f"?{query}" if query else "")
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.get(url, headers=headers) as resp,
        ):
            data = await resp.json(content_type=None)
        if not isinstance(data, dict) or str(data.get("code")) != "00000":
            message = data.get("msg") if isinstance(data, dict) else ""
            raise BitgetError(f"Bitget API error: {message or data}")
        return data.get("data")

    async def find_deposit(
        self, *, coin: str, chain: str, amount: float, since_ms: int, tolerance: float = 0.005
    ) -> dict | None:
        now_ms = int(time.time() * 1000)
        data = await self._get(
            "/api/v2/spot/wallet/deposit-records",
            {
                "coin": coin.upper(),
                "chain": chain.upper(),
                "startTime": str(max(0, since_ms)),
                "endTime": str(now_ms),
                "limit": "100",
            },
        )
        if isinstance(data, dict):
            data = data.get("items") or data.get("records") or []
        if not isinstance(data, list):
            return None
        best: dict | None = None
        best_time = 0
        for record in data:
            if not isinstance(record, dict):
                continue
            if str(record.get("status") or "").lower() != "success":
                continue
            if str(record.get("coin") or "").upper() != coin.upper():
                continue
            if str(record.get("chain") or "").upper() != chain.upper():
                continue
            try:
                size = float(record.get("size") or 0)
                created = int(record.get("cTime") or 0)
            except (TypeError, ValueError):
                continue
            if created < since_ms or abs(size - amount) > tolerance:
                continue
            if created > best_time:
                best = record
                best_time = created
        return best


def parse_label(label: str) -> tuple[str, str]:
    parts = label.split()
    coin = parts[0].upper() if parts else ""
    chain = "".join(parts[1:]).upper() or coin
    return coin, chain


def wallets(cfg: Config) -> dict[str, str]:
    raw = (cfg.manual_crypto_wallets or "").strip()
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in data.items() if str(v).strip()}


def tolerance(coin: str) -> float:
    return 0.005 if coin.upper() == "USDT" else 2 * 10 ** (-ASSET_DECIMALS.get(coin.upper(), 8))
