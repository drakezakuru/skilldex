"""Read-only HTTP API for the Skillser catalog (skills / prompts / jailbreaks).

Run:  uvicorn skilldex.api:app --host 127.0.0.1 --port 8791
Auth: header ``X-API-Key: <key>`` or ``?key=<key>`` (set SKILLDEX_API_KEY).
      If SKILLDEX_API_KEY is empty, the API is open (dev mode).
"""

from __future__ import annotations

import hmac as _hmac
import secrets
from pathlib import Path
from typing import Any

import aiohttp
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security
from fastapi.responses import PlainTextResponse, Response
from fastapi.security import APIKeyHeader, APIKeyQuery

from .bundles import zip_bundle
from .config import Config
from .storage import Database


def create_app(cfg: Config) -> FastAPI:
    db = Database(cfg.db_path)
    db.migrate()
    app = FastAPI(
        title="Skillser catalog API",
        description="Чтение каталога навыков, промптов и джейлбрейков",
        version="1.0.0",
    )
    header_key = APIKeyHeader(name="X-API-Key", auto_error=False)
    query_key = APIKeyQuery(name="key", auto_error=False)

    async def require_key(
        header: str | None = Security(header_key),
        query: str | None = Security(query_key),
    ) -> None:
        supplied = (header or query or "").strip()
        if not supplied:
            raise HTTPException(status_code=401, detail="invalid API key")
        # master key
        if cfg.api_key and secrets.compare_digest(supplied, cfg.api_key):
            return
        # per-user premium key
        user_id = db.user_id_by_api_key(supplied)
        if user_id is not None and db.is_premium(user_id):
            return
        raise HTTPException(status_code=401, detail="invalid API key")


    def _skill_public(skill: dict[str, Any], full: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": skill["id"],
            "slug": skill["slug"],
            "name": skill["name"],
            "description": skill["description"],
            "category": skill["category"],
            "tags": skill["tags"],
            "source_type": skill["source_type"],
            "source_url": skill["source_url"],
            "author": skill["author"],
            "license": skill["license"],
            "version": skill["version"],
            "install_count": skill["install_count"],
            "created_at": skill["created_at"],
            "updated_at": skill["updated_at"],
            "files_count": skill.get("files_count", 0),
            "total_bytes": skill.get("total_bytes", 0),
            "has_bundle": _resolve_bundle(str(skill.get("bundle_path") or "")) is not None,
        }
        if full:
            out["body"] = skill["body"]
        return out


    def _prompt_public(prompt: dict[str, Any], full: bool = False) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": prompt["id"],
            "slug": prompt["slug"],
            "title": prompt["title"],
            "display_title": prompt.get("display_title", ""),
            "description": prompt["description"],
            "category": prompt["category"],
            "tags": prompt["tags"],
            "family": prompt.get("family", ""),
            "model": prompt.get("model", ""),
            "source_type": prompt["source_type"],
            "source_url": prompt["source_url"],
            "author": prompt["author"],
            "created_at": prompt["created_at"],
            "updated_at": prompt["updated_at"],
            "downloads": prompt.get("downloads", 0),
            "body_chars": len(str(prompt.get("body") or "")),
        }
        if full:
            out["body"] = prompt["body"]
        return out


    def _resolve_bundle(raw_bundle: str) -> Path | None:
        """Resolve bundle dir, rebasing machine-specific paths under library_dir."""
        raw = (raw_bundle or "").strip()
        if not raw:
            return None
        candidate = Path(raw)
        if candidate.is_dir():
            return candidate
        parts = candidate.parts
        if "library" in parts:
            idx = parts.index("library")
            rebased = cfg.library_dir.joinpath(*parts[idx + 1 :])
            if rebased.is_dir():
                return rebased
        return None

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "counts": db.stats()}


    @app.get("/skills", dependencies=[Depends(require_key)])
    def list_skills(
        q: str = Query("", description="поисковый запрос"),
        category: str = Query("", description="фильтр по категории"),
        page: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        if q.strip():
            items = db.search_skills(q, limit=limit)
            total = len(items)
            page_items = items
        else:
            cat = category or None
            total = db.count_skills(cat)
            items = db.list_skills(cat, page * limit, limit)
            page_items = items
        return {
            "total": total,
            "page": page,
            "limit": limit,
            "items": [_skill_public(s) for s in page_items],
        }


    @app.get("/skills/{skill_id}", dependencies=[Depends(require_key)])
    def get_skill(skill_id: int) -> dict[str, Any]:
        skill = db.get_skill(skill_id)
        if not skill:
            raise HTTPException(status_code=404, detail="skill not found")
        return _skill_public(skill, full=True)


    @app.get("/skills/{skill_id}/download", dependencies=[Depends(require_key)])
    def download_skill(skill_id: int) -> Response:
        skill = db.get_skill(skill_id)
        if not skill:
            raise HTTPException(status_code=404, detail="skill not found")
        bundle_path = _resolve_bundle(str(skill.get("bundle_path") or ""))
        if bundle_path is not None:
            data = zip_bundle(bundle_path, skill["slug"])
            return Response(
                content=data,
                media_type="application/zip",
                headers={"Content-Disposition": f'attachment; filename="{skill["slug"]}.zip"'},
            )
        body = str(skill.get("body") or "")
        if not body:
            raise HTTPException(status_code=404, detail="skill has no downloadable content")
        return PlainTextResponse(
            body,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{skill["slug"]}-SKILL.md"'},
        )


    @app.get("/prompts", dependencies=[Depends(require_key)])
    def list_prompts(
        q: str = Query(""),
        category: str = Query(""),
        page: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        if q.strip():
            items = db.search_prompts(q, limit=limit)
            total = len(items)
            page_items = items
        else:
            cat = category or None
            total = db.count_prompts(cat)
            items = db.list_prompts(cat, page * limit, limit)
            page_items = items
        return {"total": total, "page": page, "limit": limit,
                "items": [_prompt_public(p) for p in page_items]}


    @app.get("/prompts/{prompt_id}", dependencies=[Depends(require_key)])
    def get_prompt(prompt_id: int) -> dict[str, Any]:
        prompt = db.get_prompt(prompt_id)
        if not prompt or prompt.get("category") == "jailbreak":
            raise HTTPException(status_code=404, detail="prompt not found")
        return _prompt_public(prompt, full=True)


    @app.get("/prompts/{prompt_id}/download", dependencies=[Depends(require_key)])
    def download_prompt(prompt_id: int) -> Response:
        prompt = db.get_prompt(prompt_id)
        if not prompt or prompt.get("category") == "jailbreak":
            raise HTTPException(status_code=404, detail="prompt not found")
        body = str(prompt.get("body") or "")
        if not body:
            raise HTTPException(status_code=404, detail="prompt has no text")
        return PlainTextResponse(
            body,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{prompt["slug"]}.txt"'},
        )


    @app.get("/jailbreaks", dependencies=[Depends(require_key)])
    def list_jailbreaks(
        family: str = Query(""),
        model: str = Query(""),
        page: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=100),
    ) -> dict[str, Any]:
        fam = family or None
        mod = model or None
        total = db.count_jailbreaks(fam, mod)
        items = db.list_jailbreaks(fam, mod, page * limit, limit)
        return {"total": total, "page": page, "limit": limit,
                "items": [_prompt_public(p) for p in items]}


    @app.get("/jailbreaks/{prompt_id}", dependencies=[Depends(require_key)])
    def get_jailbreak(prompt_id: int) -> dict[str, Any]:
        prompt = db.get_prompt(prompt_id)
        if not prompt or prompt.get("category") != "jailbreak":
            raise HTTPException(status_code=404, detail="jailbreak not found")
        return _prompt_public(prompt, full=True)


    @app.get("/jailbreaks/{prompt_id}/download", dependencies=[Depends(require_key)])
    def download_jailbreak(prompt_id: int) -> Response:
        prompt = db.get_prompt(prompt_id)
        if not prompt or prompt.get("category") != "jailbreak":
            raise HTTPException(status_code=404, detail="jailbreak not found")
        body = str(prompt.get("body") or "")
        if not body:
            raise HTTPException(status_code=404, detail="jailbreak has no text")
        return PlainTextResponse(
            body,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{prompt["slug"]}.txt"'},
        )

    async def _notify_user(user_id: int, text: str) -> None:
        if not cfg.bot_token:
            return
        try:
            async with (
                aiohttp.ClientSession() as session,
                session.post(
                    f"https://api.telegram.org/bot{cfg.bot_token}/sendMessage",
                    json={"chat_id": user_id, "text": text, "parse_mode": "HTML"},
                ) as resp,
            ):
                await resp.read()
        except aiohttp.ClientError:
            pass

    @app.post("/pay/lolz")
    async def lolz_webhook(request: Request) -> dict:
        if not cfg.lolz_merchant_token:
            raise HTTPException(status_code=503, detail="lolz not configured")
        provided = request.headers.get("x-secret-key", "")
        if not _hmac.compare_digest(provided, cfg.lolz_merchant_token):
            raise HTTPException(status_code=403, detail="forbidden")
        payload = await request.json()
        if not isinstance(payload, dict) or str(payload.get("status") or "").lower() != "paid":
            return {"ok": True}
        invoice_id = str(payload.get("invoice_id") or "")
        if not invoice_id:
            raise HTTPException(status_code=400, detail="no invoice_id")
        user_id = db.mark_payment_paid("lolz", invoice_id)
        if user_id is None:
            return {"ok": True}  # already paid or unknown
        db.set_premium_forever(user_id)
        key = db.get_or_create_api_key(user_id)
        await _notify_user(
            user_id,
            "💎 <b>Оплата Lolz прошла!</b>\n\nПремиум активирован навсегда.\n"
            f"Твой API-ключ:\n<code>{key}</code>\n\n"
            "Открой /premium в боте для деталей.",
        )
        return {"ok": True}

    return app


app = create_app(Config.from_env(require_token=False))


def main() -> None:
    import uvicorn

    cfg = Config.from_env(require_token=False)
    uvicorn.run(app, host=cfg.api_host, port=cfg.api_port)


if __name__ == "__main__":
    main()
