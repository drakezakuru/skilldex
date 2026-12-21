"""CryptoBot payment client for premium sales (USDT invoices, polled)."""

from __future__ import annotations

import aiohttp

from .config import Config

CRYPTOBOT_API = "https://pay.crypt.bot/api"


class PaymentError(RuntimeError):
    """CryptoBot request failed."""


class CryptoBot:
    def __init__(self, cfg: Config):
        self.token = cfg.cryptobot_token
        self.enabled = bool(self.token)

    async def _post(self, method: str, payload: dict) -> dict:
        if not self.enabled:
            raise PaymentError("CryptoBot не настроен")
        url = f"{CRYPTOBOT_API}/{method}"
        headers = {"Crypto-Pay-API-Token": self.token, "Content-Type": "application/json"}
        timeout = aiohttp.ClientTimeout(total=30)
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.post(url, json=payload, headers=headers) as resp,
        ):
            data = await resp.json(content_type=None)
        if not data.get("ok"):
            raise PaymentError(str(data.get("error") or "unknown"))
        return data["result"]

    async def create_invoice(self, user_id: int, amount: float) -> dict:
        return await self._post(
            "createInvoice",
            {
                "asset": "USDT",
                "amount": f"{amount:.2f}",
                "description": "Skillser Premium (навсегда)",
                "payload": f"premium:{user_id}",
                "paid_btn_name": "callback",
                "paid_btn_url": "https://t.me/your_bot",
                "allow_comments": False,
                "allow_anonymous": False,
            },
        )

    async def invoice_status(self, invoice_id: int) -> str:
        result = await self._post("getInvoices", {"invoice_ids": [invoice_id]})
        items = result.get("items") or []
        if not items:
            return "unknown"
        return str(items[0].get("status") or "unknown")


class LolzError(RuntimeError):
    """Lolz request failed."""


class LolzClient:
    """Lolz (lzt.market) invoice client. Confirmation comes via webhook."""

    base_url = "https://prod-api.lzt.market"

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.enabled = bool(cfg.lolz_token and cfg.lolz_merchant_id and cfg.lolz_merchant_token)

    async def create_invoice(self, user_id: int, amount: float, payment_id: str) -> dict:
        if not self.enabled:
            raise LolzError("Lolz не настроен")
        payload = {
            "currency": self.cfg.lolz_currency.lower(),
            "amount": round(float(amount), 2),
            "payment_id": payment_id,
            "comment": f"Skillser Premium (навсегда) user {user_id}",
            "merchant_id": int(self.cfg.lolz_merchant_id),
            "url_success": "https://t.me/your_bot",
            "url_callback": self.cfg.lolz_callback_url,
            "lifetime": 3600,
        }
        headers = {"Authorization": f"Bearer {self.cfg.lolz_token}"}
        timeout = aiohttp.ClientTimeout(total=30)
        async with (
            aiohttp.ClientSession(timeout=timeout) as session,
            session.post(f"{self.base_url}/invoice", json=payload, headers=headers) as resp,
        ):
            data = await resp.json(content_type=None)
            if resp.status >= 400:
                raise LolzError(str(data.get("message") or f"HTTP {resp.status}"))
        invoice = data.get("invoice") if isinstance(data, dict) else None
        if not isinstance(invoice, dict) or not invoice.get("url") or not invoice.get("invoice_id"):
            raise LolzError("invoice was not created")
        return invoice
