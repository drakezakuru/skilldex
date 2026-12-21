from __future__ import annotations

import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from skilldex.api import create_app


@pytest.fixture()
def api_client(cfg, db):
    cfg.api_key = "test-key"
    app = create_app(cfg)
    with TestClient(app) as client:
        yield client


def add_skill(db, **overrides):
    values = {
        "uid": "test:api-skill", "slug": "api-skill", "name": "API Skill",
        "description": "A skill for API tests", "body": "# API skill body",
        "category": "coding", "tags": "test", "source_type": "test", "source_ref": "",
        "source_url": "", "author": "tester", "license": "MIT", "version": "1",
        "bundle_path": "", "content_hash": "api-skill", "moderation": "published",
    }
    values.update(overrides)
    return db.upsert_skill(**values)


def add_prompt(db):
    return db.upsert_prompt(
        uid="test:api-prompt", slug="api-prompt", title="API Prompt",
        description="d", body="PROMPT BODY", category="benchmarks", tags="",
        source_type="test", content_hash="api-prompt", moderation="published",
    )


def add_jb(db):
    return db.upsert_prompt(
        uid="jb:api-jb", slug="api-jb", title="API JB", body="J" * 300,
        category="jailbreak", quality="ok", family="Claude", model="Opus 5",
        source_type="test", content_hash="api-jb", moderation="published",
    )


def test_auth_required(api_client):
    r = api_client.get("/skills")
    assert r.status_code == 401
    r = api_client.get("/skills", headers={"X-API-Key": "wrong"})
    assert r.status_code == 401
    r = api_client.get("/skills", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200


def test_skills_list_and_detail(api_client, db):
    sid = add_skill(db)
    r = api_client.get("/skills", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200
    assert r.json()["total"] >= 1
    r = api_client.get(f"/skills/{sid}", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200
    assert r.json()["name"] == "API Skill"
    assert r.json()["body"] == "# API skill body"
    # bundle_path must not leak
    assert "bundle_path" not in r.json()


def test_skill_download_fallback(api_client, db):
    sid = add_skill(db)
    r = api_client.get(f"/skills/{sid}/download", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200
    assert "SKILL.md" in r.headers["content-disposition"]
    assert r.text == "# API skill body"


def test_skill_download_bundle(api_client, db, tmp_path):
    bundle = tmp_path / "bundles"
    bundle.mkdir()
    (bundle / "SKILL.md").write_text("# bundle body", encoding="utf-8")
    sid = add_skill(db, uid="test:bundle", slug="bundle-skill", bundle_path=str(bundle))
    r = api_client.get(f"/skills/{sid}/download", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert any(n.endswith("SKILL.md") for n in z.namelist())


def test_prompt_and_jailbreak_endpoints(api_client, db):
    pid = add_prompt(db)
    jid = add_jb(db)
    r = api_client.get(f"/prompts/{pid}/download", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200 and r.text == "PROMPT BODY"
    assert "api-prompt.txt" in r.headers["content-disposition"]
    # jailbreak not visible via /prompts
    assert api_client.get(f"/prompts/{jid}", headers={"X-API-Key": "test-key"}).status_code == 404
    r = api_client.get(f"/jailbreaks/{jid}", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200 and r.json()["model"] == "Opus 5"
    r = api_client.get(f"/jailbreaks/{jid}/download", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200 and r.text == "J" * 300


def test_search(api_client, db):
    add_skill(db)
    r = api_client.get("/skills", params={"q": "API Skill"}, headers={"X-API-Key": "test-key"})
    assert r.status_code == 200
    assert any(i["name"] == "API Skill" for i in r.json()["items"])


def test_bundle_path_rebased_to_library(api_client, db, cfg):
    # bundle recorded with a foreign absolute path, but the same tail exists locally
    tail = cfg.library_dir / "local" / "rebaseskill-abc123"
    tail.mkdir(parents=True)
    (tail / "SKILL.md").write_text("# rebased", encoding="utf-8")
    foreign = "/home/someone/else/data/library/local/rebaseskill-abc123"
    sid = add_skill(db, uid="test:rebase", slug="rebase-skill", bundle_path=foreign)
    r = api_client.get(f"/skills/{sid}/download", headers={"X-API-Key": "test-key"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/zip"
    with zipfile.ZipFile(io.BytesIO(r.content)) as z:
        assert any(n.endswith("SKILL.md") for n in z.namelist())


def test_premium_user_key_works(api_client, db):
    db.upsert_user(555, "prem", "Prem")
    key = db.get_or_create_api_key(555)
    # not premium -> rejected
    assert api_client.get("/skills", headers={"X-API-Key": key}).status_code == 401
    # premium -> allowed
    db.set_premium_forever(555)
    assert api_client.get("/skills", headers={"X-API-Key": key}).status_code == 200


def test_lolz_webhook_grants_premium(api_client, db, cfg):
    cfg.lolz_merchant_token = "secret123"
    cfg.bot_token = ""  # no telegram notify in tests
    db.upsert_user(777, "buyer", "Buyer")
    db.create_payment(777, "lolz", "inv-777", 99.0, "RUB")
    # bad secret rejected
    r = api_client.post(
        "/pay/lolz",
        json={"status": "paid", "invoice_id": "inv-777"},
        headers={"x-secret-key": "wrong"},
    )
    assert r.status_code == 403
    assert not db.is_premium(777)
    # correct secret -> premium + key
    r = api_client.post(
        "/pay/lolz",
        json={"status": "paid", "invoice_id": "inv-777"},
        headers={"x-secret-key": "secret123"},
    )
    assert r.status_code == 200
    assert db.is_premium(777)
    assert db.get_or_create_api_key(777).startswith("sk_")
    # idempotent: second call does not double-grant
    r = api_client.post(
        "/pay/lolz",
        json={"status": "paid", "invoice_id": "inv-777"},
        headers={"x-secret-key": "secret123"},
    )
    assert r.status_code == 200
