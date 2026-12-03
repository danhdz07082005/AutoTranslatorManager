"""
ATM FastAPI Application - Modern ASGI Transport Layer (Strangler Fig Pattern).
Maintains strict compatibility with BackendApi (Synchronous Core).
"""

from __future__ import annotations

import os
import json
import time
import re
from typing import Optional, Dict, Any, List
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Query, Body, HTTPException, Response
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool

from atm.utils.logger import get_logger
from atm.core.lifecycle import ApplicationLifecycle

logger = get_logger(__name__, "launcher.log")


def create_fastapi_app(api) -> FastAPI:
    """Factory creating the FastAPI instance configured with the synchronous BackendApi."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Startup phase
        logger.info("[FastAPI] Server startup sequence initiated.")
        ApplicationLifecycle()._init()
        try:
            await run_in_threadpool(api._recover_jobs)
        except Exception as e:
            logger.error(f"[FastAPI Lifespan] Error recovering jobs: {e}", exc_info=True)
        yield
        # Graceful shutdown phase
        logger.info("[FastAPI] Server shutdown sequence initiated (Graceful Shutdown)...")
        lifecycle = ApplicationLifecycle()
        lifecycle.begin_shutdown()
        try:
            active_games = set(list(api.active_deployers.keys()) + list(api.cancel_flags.keys()))
            for game_id in active_games:
                logger.info(f"[FastAPI Lifespan] Stopping game / translation: {game_id}")
                api.stop_game(game_id)
            logger.info("[FastAPI Lifespan] Shutting down JobManager...")
            api.job_manager.shutdown(wait=False)
        except Exception as e:
            logger.error(f"[FastAPI Lifespan] Error during shutdown cleanup: {e}", exc_info=True)
        logger.info("[FastAPI] Shutdown completed successfully.")

    app = FastAPI(title="AutoTranslatorManager API", lifespan=lifespan)
    app.state.api = api

    web_dir = os.path.join(os.path.dirname(__file__), "web")

    # ==========================================
    # 1. Unity Gateway Fast-Path (Task 4.3)
    # ==========================================
    @app.get("/api/translate/unity")
    @app.get("/api/translate/unity/{game_id}")
    def translate_unity_gateway(
        game_id: Optional[str] = None,
        text: str = Query(default=""),
        from_lang: str = Query(default="auto", alias="from"),
        to_lang: str = Query(default="vi", alias="to"),
    ) -> PlainTextResponse:
        """Fast-path synchronous endpoint for XUnity.AutoTranslator.

        Executed directly via FastAPI worker threadpool to avoid event loop queuing latency.
        Achieves p95 < 30ms on cache hits.
        """
        if not text or not text.strip():
            return PlainTextResponse("", media_type="text/plain; charset=utf-8")
        
        t0 = time.time()
        translated = api.translate_unity_text(text, from_lang=from_lang, to_lang=to_lang, game_id=game_id)
        elapsed_ms = (time.time() - t0) * 1000
        if elapsed_ms > 100:
            logger.warning(f"[Unity Gateway] Slow translation: {elapsed_ms:.1f}ms for text len={len(text)}")

        return PlainTextResponse(
            content=translated or "",
            media_type="text/plain; charset=utf-8",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
        )

    # ==========================================
    # 2. Core API Endpoints (Task 4.1 & 4.2)
    # ==========================================

    @app.get("/api/games")
    def get_games():
        res = api.get_games()
        return JSONResponse(res, headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})

    @app.get("/api/games/delete-info")
    def get_delete_info(game_id: Optional[str] = Query(None)):
        res = api.get_delete_info(game_id)
        return JSONResponse(res)

    @app.get("/api/games/translation-status")
    def get_translation_status(game_id: str = Query("")):
        res = api.get_translation_status(game_id)
        return JSONResponse(res)

    @app.get("/api/languages")
    def get_languages():
        return JSONResponse(api.get_languages())

    @app.get("/api/settings")
    def get_settings():
        res = api.get_settings()
        return JSONResponse(res)

    async def _parse_json_dict(request: Request) -> Dict[str, Any]:
        try:
            body = await request.json()
            if isinstance(body, dict):
                return body
            return {}
        except Exception:
            return {}

    @app.post("/api/settings")
    async def update_settings(request: Request):
        if ApplicationLifecycle().is_shutting_down():
            return JSONResponse({"error": "System is shutting down"}, status_code=503)
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(lambda: api.update_settings(**body))
        return JSONResponse(res)

    @app.get("/api/ping")
    def ping(client_id: str = Query("unknown")):
        ApplicationLifecycle().update_heartbeat(client_id)
        return JSONResponse({"status": "alive"})

    @app.post("/api/ping/disconnect")
    def ping_disconnect(client_id: str = Query("unknown")):
        ApplicationLifecycle().disconnect_client(client_id)
        return JSONResponse({"status": "disconnected"})

    @app.post("/api/shutdown")
    def shutdown_endpoint():
        ApplicationLifecycle().request_shutdown()
        return JSONResponse({"status": "shutting_down"})

    @app.get("/api/system/admin-status")
    def get_admin_status():
        return JSONResponse(api.is_admin())

    @app.post("/api/system/restart-as-admin")
    async def restart_as_admin_endpoint():
        res = await run_in_threadpool(api.restart_as_admin)
        return JSONResponse(res)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str):
        if not job_id or job_id == "jobs":
            return JSONResponse({"error": "Invalid job ID"}, status_code=400)
        res = api.get_job_status(job_id)
        if res is None:
            return JSONResponse({"error": "Job not found"}, status_code=404)
        return JSONResponse(res)

    @app.delete("/api/jobs/{job_id}")
    def cancel_job(job_id: str):
        if not job_id or job_id == "jobs":
            return JSONResponse({"error": "Invalid job ID"}, status_code=400)
        res = api.cancel_job(job_id)
        return JSONResponse(res)

    @app.get("/api/translation-memory/suggest")
    def tm_suggest(
        game_id: str = Query(""),
        text: str = Query(""),
        category: str = Query("unknown")
    ):
        res = api.get_translation_memory_suggestions(game_id, text, category)
        return JSONResponse(res)

    @app.get("/api/cache/search")
    def search_cache(
        q: str = Query(""),
        page: int = Query(1),
        limit: int = Query(50)
    ):
        res = api.search_cache(q, page, limit)
        return JSONResponse(res)

    @app.get("/api/games/{game_id}/translations")
    def get_translations(
        game_id: str,
        query: str = Query(""),
        page: int = Query(1),
        limit: int = Query(50)
    ):
        res = api.get_game_translations(game_id, page, limit, query)
        return JSONResponse(res)

    @app.get("/api/data/stats")
    def get_data_stats():
        res = api.get_data_stats()
        return JSONResponse(res)

    @app.get("/api/glossary/export")
    def export_glossary(
        game_id: str = Query(""),
        format: str = Query("csv")
    ):
        res = api.export_glossary(game_id, format)
        return JSONResponse(res)

    # ==========================================
    # 3. Action POST Endpoints
    # ==========================================

    @app.post("/api/games/add")
    def add_game():
        if ApplicationLifecycle().is_shutting_down():
            return JSONResponse({"error": "System is shutting down"}, status_code=503)
        res = api.add_game()
        return JSONResponse(res or {"status": "cancelled"})

    @app.post("/api/games/start")
    async def start_game(request: Request):
        if ApplicationLifecycle().is_shutting_down():
            return JSONResponse({"error": "System is shutting down"}, status_code=503)
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.start_game, body.get("game_id", ""))
        return JSONResponse(res)

    @app.post("/api/games/stop")
    async def stop_game(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.stop_game, body.get("game_id", ""))
        return JSONResponse(res)

    @app.post("/api/games/sync")
    async def sync_game(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.sync_game, body.get("game_id", ""))
        return JSONResponse(res)

    @app.post("/api/games/{game_id}/translations/{item_id}/update")
    async def update_translation(game_id: str, item_id: int, request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.update_game_translation,
            game_id,
            item_id,
            body.get("translated", ""),
            body.get("version", 1)
        )
        return JSONResponse(res)

    @app.post("/api/games/{game_id}/translations/batch-update")
    async def batch_update_translations(game_id: str, request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.batch_update_game_translations, game_id, body.get("items", []))
        return JSONResponse(res)

    @app.post("/api/games/delete")
    async def delete_game(request: Request):
        body = await _parse_json_dict(request)
        purge_data = body.get("purge_data", False)
        res = await run_in_threadpool(api.delete_game, body.get("game_id", ""), purge_data=purge_data)
        return JSONResponse(res)

    @app.post("/api/games/play")
    async def play_game(request: Request):
        body = await _parse_json_dict(request)
        vanilla = bool(body.get("vanilla", False))
        res = await run_in_threadpool(api.play_game, body.get("game_id", ""), vanilla=vanilla)
        return JSONResponse(res)

    @app.post("/api/cache/qa-review")
    @app.post("/api/qa/validate")
    async def review_qa(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.review_qa, body.get("entries", []))
        return JSONResponse(res)

    @app.post("/api/glossary/preview")
    async def glossary_preview(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.preview_glossary_import,
            body.get("game_id", ""),
            body.get("content", ""),
            body.get("format", "csv"),
            base64_content=body.get("base64_content", "")
        )
        return JSONResponse(res)

    @app.post("/api/glossary/apply")
    async def glossary_apply(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.apply_glossary_import,
            body.get("game_id", ""),
            body.get("parsed_data", []),
            body.get("strategy", "merge")
        )
        return JSONResponse(res)

    @app.post("/api/glossary/delete")
    async def glossary_delete(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.delete_glossary_term, body.get("game_id", ""), body.get("term", ""))
        return JSONResponse(res)

    @app.post("/api/glossary/delete-multiple")
    async def glossary_delete_multiple(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.delete_glossary_terms, body.get("game_id", ""), body.get("terms", []))
        return JSONResponse(res)

    @app.post("/api/tm/update")
    @app.post("/api/cache/update")
    async def cache_update(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.update_cache_entry,
            body.get("game_id", ""),
            body.get("key", ""),
            body.get("value", "")
        )
        return JSONResponse(res)

    @app.post("/api/ai/test-connection")
    async def test_connection(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.test_ai_connection,
            body.get("provider", "gemini"),
            api_key=body.get("api_key", None),
            model=body.get("model", None),
            base_url=body.get("base_url", None)
        )
        return JSONResponse(res)

    @app.post("/api/ai/models")
    async def fetch_models(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.fetch_available_models,
            body.get("provider", "gemini"),
            api_key=body.get("api_key", None),
            base_url=body.get("base_url", None)
        )
        return JSONResponse(res)

    @app.post("/api/games/update-settings")
    async def update_game_settings(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(
            api.update_game_settings,
            body.get("game_id", ""),
            body.get("input_lang", None),
            body.get("output_lang", None),
            body.get("translator", None),
            body.get("glossary", None)
        )
        return JSONResponse(res)

    @app.post("/api/games/install-mod")
    @app.post("/api/games/{game_id}/install-mod")
    async def install_mod(request: Request, game_id: Optional[str] = None):
        body = await _parse_json_dict(request)
        target_id = game_id or body.get("game_id", "")
        res = await run_in_threadpool(api.install_persistent_mod, target_id)
        return JSONResponse(res)

    @app.post("/api/games/revert-mod")
    @app.post("/api/games/{game_id}/revert-mod")
    async def revert_mod(request: Request, game_id: Optional[str] = None):
        body = await _parse_json_dict(request)
        target_id = game_id or body.get("game_id", "")
        res = await run_in_threadpool(api.uninstall_persistent_mod, target_id)
        return JSONResponse(res)

    @app.post("/api/games/self-heal")
    @app.post("/api/games/{game_id}/self-heal")
    async def self_heal(request: Request, game_id: Optional[str] = None):
        body = await _parse_json_dict(request)
        target_id = game_id or body.get("game_id", "")
        res = await run_in_threadpool(api.self_heal_game, target_id)
        return JSONResponse(res)

    @app.post("/api/games/fix-unicode-path")
    async def fix_unicode_path(request: Request):
        body = await _parse_json_dict(request)
        target_id = body.get("game_id", "")
        res = await run_in_threadpool(api.fix_game_unicode_path, target_id)
        return JSONResponse(res)

    @app.post("/api/data/clear")
    async def clear_data(request: Request):
        body = await _parse_json_dict(request)
        clear_type = body.get("type")
        if clear_type == "cache":
            res = await run_in_threadpool(api.clear_global_cache, body.get("keep", 0))
        elif clear_type == "tm":
            res = await run_in_threadpool(api.clear_global_memory)
        elif clear_type == "game_lines":
            res = await run_in_threadpool(api.clear_game_lines, body.get("game_id"), body.get("keep", 0))
        elif clear_type in ("game_all", "game_data"):
            res = await run_in_threadpool(api.clear_game_full, body.get("game_id"))
        else:
            res = {"status": "error", "error": "Invalid type"}
        return JSONResponse(res)

    @app.post("/api/data/open_folder")
    def open_folder():
        res = api.open_data_folder()
        return JSONResponse(res)

    # ==========================================
    # [PAYWALL HOOK 3/3] License & Quota Routes
    # ==========================================
    @app.get("/api/license/status")
    def get_license_status():
        res = api.get_license_status()
        return JSONResponse(res, headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"})

    @app.post("/api/license/activate")
    async def activate_license(request: Request):
        body = await _parse_json_dict(request)
        res = await run_in_threadpool(api.activate_license, str(body.get("key") or ""))
        return JSONResponse(res)

    # ==========================================
    # 4. Root HTML & Static Files
    # ==========================================
    
    @app.get("/favicon.ico", status_code=204)
    def favicon():
        return Response(status_code=204)

    @app.get("/")
    def serve_root():
        index_path = os.path.join(web_dir, "index.html")
        if not os.path.isfile(index_path):
            raise HTTPException(status_code=404, detail="index.html not found")
        
        with open(index_path, "r", encoding="utf-8") as f:
            html_content = f.read()

        # Inject server-side Dark Mode state (consumed by FOUC guard in index.html <head>)
        try:
            is_dark = bool(getattr(api.settings_repo.load(), "dark_mode", True))
            html_content = html_content.replace("/*__SERVER_DARK_MODE__*/", f"window.__ATM_SERVER_DARK__ = {'true' if is_dark else 'false'};")
        except Exception as e:
            logger.warning(f"Failed to load dark mode settings for injection: {e}")

        # Modern timestamp cache busting
        html_content = re.sub(r"\?v=\d+", f"?v={int(time.time())}", html_content)

        return Response(
            content=html_content.encode("utf-8"),
            media_type="text/html; charset=utf-8",
            headers={"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0"}
        )

    # Mount static assets
    app.mount("/", StaticFiles(directory=web_dir, html=False), name="static")

    return app
