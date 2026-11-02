"""
ATM Local HTTP Server - phục vụ giao diện web và API.
Thay thế hoàn toàn pywebview để tránh lỗi COM/WebView2.
"""
import json
import os
import mimetypes

# Fix Windows registry MIME type issues
mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')
mimetypes.add_type('text/html', '.html')


import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from atm.utils.logger import get_logger
from atm.core.lifecycle import ApplicationLifecycle

logger = get_logger(__name__, "launcher.log")


class ATMHandler(BaseHTTPRequestHandler):
    """HTTP Request Handler cho ATM."""
    
    api = None  # Được gán từ create_server()
    # Thư mục gốc chứa UI
    web_dir = os.path.join(os.path.dirname(__file__), 'web')

    def do_GET(self):
        if self.path.startswith('/api/'):
            self._handle_api_get()
        elif self.path == '/favicon.ico':
            self.send_response(204)
            self.end_headers()
        else:
            self._serve_static()

    def do_POST(self):
        self._handle_api_post()

    def do_DELETE(self):
        if self.path.startswith('/api/jobs/'):
            job_id = self.path.split('/')[-1]
            if job_id and job_id != 'jobs':
                self._json_response(self.api.cancel_job(job_id))
            else:
                self._json_response({"error": "Invalid job ID"}, 400)
        else:
            self._json_response({"error": "Method not allowed"}, 405)

    # ============ API GET ============
    def _handle_api_get(self):
        parsed_path = urllib.parse.urlparse(self.path).path
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if parsed_path == '/api/games':
            self._json_response(self.api.get_games())
        elif parsed_path == '/api/games/delete-info':
            game_id = query.get('game_id', [None])[0]
            self._json_response(self.api.get_delete_info(game_id))
        elif parsed_path == '/api/translate/unity' or parsed_path.startswith('/api/translate/unity/'):
            game_id = None
            if parsed_path.startswith('/api/translate/unity/'):
                game_id = parsed_path[len('/api/translate/unity/'):].strip()
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if not game_id:
                game_id = query.get('game_id', [None])[0]
            text = query.get('text', [''])[0]
            from_lang = query.get('from', ['auto'])[0]
            to_lang = query.get('to', ['vi'])[0]
            translated = self.api.translate_unity_text(text, from_lang, to_lang, game_id=game_id)
            self._plain_response(translated)
        elif parsed_path == '/api/languages':
            self._json_response(self.api.get_languages())
        elif parsed_path == '/api/settings':
            self._json_response(self.api.get_settings())
        elif self.path.startswith('/api/ping'):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            client_id = query.get('client_id', ['unknown'])[0]
            ApplicationLifecycle().update_heartbeat(client_id)
            self._json_response({"status": "alive"})
        elif self.path.startswith('/api/games/translation-status'):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            game_id = query.get('game_id', [''])[0]
            self._json_response(self.api.get_translation_status(game_id))
            
        elif self.path.startswith('/api/jobs/'):
            job_id = self.path.split('?')[0].split('/')[-1]
            if job_id and job_id != 'jobs':
                self._json_response(self.api.get_job_status(job_id))
            else:
                self._json_response({"error": "Invalid job ID"}, 400)
        elif self.path.startswith('/api/translation-memory/suggest'):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            self._json_response(self.api.get_translation_memory_suggestions(
                query.get('game_id', [''])[0],
                query.get('text', [''])[0],
                query.get('category', ['unknown'])[0],
            ))
        elif self.path.startswith('/api/cache/search'):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            q_str = query.get('q', [''])[0]
            page = int(query.get('page', ['1'])[0])
            limit = int(query.get('limit', ['50'])[0])
            self._json_response(self.api.search_cache(q_str, page, limit))
        elif parsed_path.startswith('/api/games/') and parsed_path.endswith('/translations'):
            game_id = parsed_path.split('/')[3]
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            q_str = query.get('query', [''])[0]
            page = int(query.get('page', ['1'])[0])
            limit = int(query.get('limit', ['50'])[0])
            self._json_response(self.api.get_game_translations(game_id, page, limit, q_str))
        elif parsed_path == '/api/data/stats':
            self._json_response(self.api.get_data_stats())
        elif self.path.startswith('/api/glossary/export'):
            query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            game_id = query.get('game_id', [''])[0]
            format_type = query.get('format', ['csv'])[0]
            self._json_response(self.api.export_glossary(game_id, format_type))
        elif parsed_path == '/api/system/admin-status':
            self._json_response(self.api.is_admin())
        else:
            self._json_response({"error": "Not found"}, 404)

    # ============ API POST ============
    def _handle_api_post(self):
        try:
            self._handle_api_post_inner()
        except ValueError as e:
            self._json_response({"error": str(e)}, 413)
        except (ConnectionAbortedError, ConnectionResetError):
            pass
        except Exception as e:
            import traceback
            traceback.print_exc()
            try:
                self._json_response({"error": str(e)}, 500)
            except Exception:
                pass

    def _handle_api_post_inner(self):
        if ApplicationLifecycle().is_shutting_down():
            self._json_response({"error": "System is shutting down"}, 503)
            return

        body = self._read_body()
        parsed_path = urllib.parse.urlparse(self.path)
        route_path = parsed_path.path

        if route_path == '/api/ping/disconnect':
            query = urllib.parse.parse_qs(parsed_path.query)
            client_id = query.get('client_id', ['unknown'])[0]
            ApplicationLifecycle().disconnect_client(client_id)
            self._json_response({"status": "disconnected"})
            return
            
        elif route_path == '/api/shutdown':
            ApplicationLifecycle().request_shutdown()
            self._json_response({"status": "shutting_down"})
            return

        elif route_path == '/api/system/restart-as-admin':
            result = self.api.restart_as_admin()
            self._json_response(result)
            return

        if route_path == '/api/games/add':
            result = self.api.add_game()
            self._json_response(result or {"status": "cancelled"})

        elif route_path == '/api/games/start':
            result = self.api.start_game(body.get('game_id', ''))
            self._json_response(result)

        elif route_path == '/api/games/stop':
            result = self.api.stop_game(body.get('game_id', ''))
            self._json_response(result)
            
        elif route_path == '/api/games/sync':
            result = self.api.sync_game(body.get('game_id', ''))
            self._json_response(result)

        elif route_path.startswith('/api/games/') and '/translations/' in route_path and route_path.endswith('/update'):
            game_id = route_path.split('/')[3]
            item_id = int(route_path.split('/')[5])
            result = self.api.update_game_translation(
                game_id,
                item_id,
                body.get('translated', ''),
                body.get('version', 1)
            )
            self._json_response(result)

        elif route_path.startswith('/api/games/') and route_path.endswith('/translations/batch-update'):
            game_id = route_path.split('/')[3]
            result = self.api.batch_update_game_translations(
                game_id,
                body.get('items', [])
            )
            self._json_response(result)

        elif route_path == '/api/games/delete':
            purge_data = body.get('purge_data', False)
            result = self.api.delete_game(body.get('game_id', ''), purge_data=purge_data)
            self._json_response(result)

        elif route_path == '/api/games/play':
            result = self.api.play_game(body.get('game_id', ''), vanilla=bool(body.get('vanilla', False)))
            self._json_response(result)

        elif route_path in ('/api/cache/qa-review', '/api/qa/validate'):
            result = self.api.review_qa(body.get('entries', []))
            self._json_response(result)

        elif route_path == '/api/glossary/preview':
            result = self.api.preview_glossary_import(
                body.get('game_id', ''),
                body.get('content', ''),
                body.get('format', 'csv'),
                base64_content=body.get('base64_content', '')
            )
            self._json_response(result)

        elif route_path == '/api/glossary/apply':
            result = self.api.apply_glossary_import(
                body.get('game_id', ''),
                body.get('parsed_data', []),
                body.get('strategy', 'merge')
            )
            self._json_response(result)

        elif route_path == '/api/glossary/delete':
            result = self.api.delete_glossary_term(
                body.get('game_id', ''),
                body.get('term', '')
            )
            self._json_response(result)

        elif route_path == '/api/glossary/delete-multiple':
            result = self.api.delete_glossary_terms(
                body.get('game_id', ''),
                body.get('terms', [])
            )
            self._json_response(result)

        elif route_path == '/api/tm/update':
            result = self.api.update_cache_entry(
                body.get('game_id', ''),
                body.get('key', ''),
                body.get('value', '')
            )
            self._json_response(result)
            
        elif route_path == '/api/cache/update':
            result = self.api.update_cache_entry(
                body.get('game_id', ''),
                body.get('key', ''),
                body.get('value', '')
            )
            self._json_response(result)

        elif route_path == '/api/settings':
            result = self.api.update_settings(**body)
            self._json_response(result)

        elif route_path == '/api/ai/test-connection':
            result = self.api.test_ai_connection(
                body.get('provider', 'gemini'),
                api_key=body.get('api_key', None),
                model=body.get('model', None),
                base_url=body.get('base_url', None)
            )
            self._json_response(result)

        elif route_path == '/api/ai/models':
            result = self.api.fetch_available_models(
                body.get('provider', 'gemini'),
                api_key=body.get('api_key', None),
                base_url=body.get('base_url', None)
            )
            self._json_response(result)

        elif route_path == '/api/games/update-settings':
            result = self.api.update_game_settings(
                body.get('game_id', ''),
                body.get('input_lang', None),
                body.get('output_lang', None),
                body.get('translator', None),
                body.get('glossary', None)
            )
            self._json_response(result)

        elif route_path == '/api/games/install-mod' or (route_path.startswith('/api/games/') and route_path.endswith('/install-mod')):
            g_id = body.get('game_id', '')
            if not g_id and route_path.startswith('/api/games/') and route_path.endswith('/install-mod'):
                parts = route_path.split('/')
                if len(parts) >= 4:
                    g_id = parts[3]
            result = self.api.install_persistent_mod(g_id)
            self._json_response(result)

        elif route_path == '/api/games/revert-mod' or (route_path.startswith('/api/games/') and route_path.endswith('/revert-mod')):
            g_id = body.get('game_id', '')
            if not g_id and route_path.startswith('/api/games/') and route_path.endswith('/revert-mod'):
                parts = route_path.split('/')
                if len(parts) >= 4:
                    g_id = parts[3]
            result = self.api.uninstall_persistent_mod(g_id)
            self._json_response(result)

        elif route_path == '/api/games/self-heal' or (route_path.startswith('/api/games/') and route_path.endswith('/self-heal')):
            g_id = body.get('game_id', '')
            if not g_id and route_path.startswith('/api/games/') and route_path.endswith('/self-heal'):
                parts = route_path.split('/')
                if len(parts) >= 4:
                    g_id = parts[3]
            result = self.api.self_heal_game(g_id)
            self._json_response(result)

        elif route_path == '/api/games/fix-unicode-path':
            g_id = body.get('game_id', '')
            result = self.api.fix_game_unicode_path(g_id)
            self._json_response(result)



        elif route_path == '/api/data/clear':
            clear_type = body.get('type')
            if clear_type == 'cache':
                keep_count = body.get('keep', 0)
                result = self.api.clear_global_cache(keep_count)
            elif clear_type == 'tm':
                result = self.api.clear_global_memory()
            elif clear_type == 'game_lines':
                result = self.api.clear_game_lines(body.get('game_id'), body.get('keep', 0))
            elif clear_type in ('game_all', 'game_data'):
                result = self.api.clear_game_full(body.get('game_id'))
            else:
                result = {"status": "error", "error": "Invalid type"}
            self._json_response(result)

        elif route_path == '/api/data/open_folder':
            result = self.api.open_data_folder()
            self._json_response(result)

        else:
            self._json_response({"error": "Not found"}, 404)

    # ============ Static File Server ============
    def _serve_static(self):
        path = self.path.split('?')[0].lstrip('/')
        if not path:
            path = 'index.html'

        filepath = os.path.join(self.web_dir, path)

        # Bảo vệ: không cho truy cập ngoài web_dir
        filepath = os.path.abspath(filepath)
        web_dir_abs = os.path.abspath(self.web_dir)
        try:
            common = os.path.commonpath([web_dir_abs, filepath])
            if common != web_dir_abs:
                self.send_error(403)
                return
        except ValueError:
            self.send_error(403)
            return
        
        # Bỏ qua các tập hệ thống, favicon và .well-known
        if self.path == '/favicon.ico' or self.path.startswith('/.well-known'):
            self.send_response(204)
            self.end_headers()
            return

        if os.path.isfile(filepath):
            if filepath.endswith('.css'):
                mime_type = 'text/css; charset=utf-8'
            elif filepath.endswith('.js'):
                mime_type = 'application/javascript; charset=utf-8'
            elif filepath.endswith('.html'):
                mime_type = 'text/html; charset=utf-8'
            elif filepath.endswith('.json'):
                mime_type = 'application/json; charset=utf-8'
            else:
                mime_type = mimetypes.guess_type(filepath)[0] or 'application/octet-stream'
                if mime_type.startswith('text/'):
                    mime_type += '; charset=utf-8'
                
            with open(filepath, 'rb') as f:
                content = f.read()
                
            if filepath.endswith('index.html'):
                import re, time
                html_str = content.decode('utf-8')
                html_str = re.sub(r'\?v=\d+', f'?v={int(time.time())}', html_str)
                content = html_str.encode('utf-8')
                
            self.send_response(200)
            self.send_header('Content-Type', mime_type)
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Content-Length', len(content))
            self.end_headers()
            self.wfile.write(content)
        else:
            if not self.path.endswith('favicon.ico') and '.well-known' not in self.path:
                logger.error(f"[HTTP] 404 Not Found: {filepath} (Original path: {self.path})")
            self.send_error(404)

    # ============ Helpers ============
    def _json_response(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _plain_response(self, text: str, code: int = 200):
        body = (text or "").encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'text/plain; charset=utf-8')
        self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate, max-age=0')
        self.send_header('Content-Length', len(body))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get('Content-Length', 0))
        if length > 10 * 1024 * 1024:
            raise ValueError("Payload too large. Maximum allowed is 10MB.")
        if length > 0:
            try:
                return json.loads(self.rfile.read(length))
            except (json.JSONDecodeError, Exception):
                return {}
        return {}

    def log_message(self, format, *args):
        msg = format % args
        if "/api/ping" in msg or "/api/games/translation-status" in msg or "/api/data/stats" in msg:
            return
        if "favicon.ico" in msg or ".well-known" in msg:
            return
        logger.info(f"[HTTP] {self.client_address[0]} - {msg}")

    def log_error(self, format, *args):
        msg = format % args
        if "favicon.ico" in self.path or ".well-known" in self.path:
            return
        logger.error(f"[HTTP] {msg} (Path: {self.path})")


import sys

class ATMServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        err_type = sys.exc_info()[0]
        if err_type is ConnectionAbortedError or err_type is ConnectionResetError:
            pass  # Suppress harmless TCP disconnections (WinError 10053/10054)
        else:
            super().handle_error(request, client_address)


class FastAPIUvicornServer:
    """Wrapper adapting Uvicorn server to the ThreadingHTTPServer interface (serve_forever / shutdown)."""
    def __init__(self, app, port: int, host: str = "127.0.0.1"):
        import uvicorn
        self.port = port
        self.host = host
        self.app = app
        self.config = uvicorn.Config(
            app,
            host=host,
            port=port,
            log_level="warning",
            loop="asyncio",
            access_log=False
        )
        self.server = uvicorn.Server(self.config)
        self.daemon_threads = True

    def serve_forever(self):
        self.server.run()

    def shutdown(self):
        self.server.should_exit = True


def create_server(port, api):
    """Tạo HTTP server với API backend đã khởi tạo (Hỗ trợ Feature Toggle ATM_USE_FASTAPI)."""
    ATMHandler.api = api
    use_fastapi = os.environ.get("ATM_USE_FASTAPI", "1").strip().lower() not in ("0", "false", "no")
    if use_fastapi:
        try:
            from atm.ui.fastapi_app import create_fastapi_app
            app = create_fastapi_app(api)
            logger.info(f"Initializing modern FastAPI/Uvicorn server on port {port}")
            return FastAPIUvicornServer(app, port)
        except Exception as e:
            logger.error(f"Failed to initialize FastAPI server, falling back to ThreadingHTTPServer: {e}", exc_info=True)

    logger.info(f"Initializing legacy ThreadingHTTPServer on port {port}")
    server = ATMServer(('127.0.0.1', port), ATMHandler)
    server.daemon_threads = True
    return server

