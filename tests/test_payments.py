from __future__ import annotations

import pytest

from skilldex.payments import CryptoBot, PaymentError


class _FakeCrypto(CryptoBot):
    def __init__(self, cfg, behavior):
        super().__init__(cfg)
        self._behavior = behavior
        self.calls: list[tuple[str, dict]] = []

    async def _post(self, method, payload):
        self.calls.append((method, payload))
        return self._behavior(method, payload)


@pytest.mark.asyncio
async def test_cryptobot_invoice_flow(cfg):
    cfg.cryptobot_token = "x"

    def behavior(method, payload):
        if method == "createInvoice":
            assert payload["asset"] == "USDT"
            assert payload["amount"] == "1.00"
            assert payload["payload"].startswith("premium:")
            return {"invoice_id": 123, "pay_url": "https://t.me/CryptoBot?start=abc"}
        return {"items": [{"status": "paid"}]}

    bot = _FakeCrypto(cfg, behavior)
    inv = await bot.create_invoice(7, 1.0)
    assert inv["invoice_id"] == 123
    assert await bot.invoice_status(123) == "paid"


@pytest.mark.asyncio
async def test_cryptobot_disabled(cfg):
    cfg.cryptobot_token = ""
    bot = CryptoBot(cfg)
    with pytest.raises(PaymentError):
        await bot.create_invoice(1, 1.0)


def test_crypto_pay_parsing_and_quote(cfg):
    from skilldex.crypto_pay import parse_label, tolerance, wallets

    cfg.manual_crypto_wallets = '{"USDT TRC20": "Tabc", "TON": "Uxyz"}'
    assert wallets(cfg) == {"USDT TRC20": "Tabc", "TON": "Uxyz"}
    assert parse_label("USDT TRC20") == ("USDT", "TRC20")
    assert parse_label("TON") == ("TON", "TON")
    assert tolerance("USDT") == 0.005
    assert tolerance("BTC") == 2e-8
    # invalid JSON -> empty
    cfg.manual_crypto_wallets = "not json"
    assert wallets(cfg) == {}


def test_crypto_request_storage(db):
    rid = db.create_crypto_request(7, "USDT", "TRC20", "1.37", "Tabc")
    row = db.get_crypto_request(rid)
    assert row["user_id"] == 7 and row["status"] == "pending"
    assert db.crypto_amount_taken("USDT", "TRC20", "1.37")
    assert not db.crypto_amount_taken("USDT", "TRC20", "9.99")
    # paid once
    assert db.mark_crypto_paid(rid, "tx-1") == 7
    assert db.mark_crypto_paid(rid, "tx-1") is None  # already paid
    assert db.get_crypto_request(rid)["txid"] == "tx-1"
    # unique txid across requests
    rid2 = db.create_crypto_request(8, "USDT", "TRC20", "1.55", "Tabc")
    assert db.mark_crypto_paid(rid2, "tx-1") is None
