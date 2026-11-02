import sys
import os
import threading
import webbrowser
import time
import mimetypes

mimetypes.add_type('application/javascript', '.js')
mimetypes.add_type('text/css', '.css')



from atm.utils.logger import get_logger
from atm.ui.api import BackendApi
from atm.ui.server import create_server
from atm.core.lifecycle import ApplicationLifecycle

def main() -> None:
    logger = get_logger(__name__, "launcher.log")
    
    logger.info("=========================================")
    logger.info("   AUTO TRANSLATOR MANAGER LAUNCHING     ")
    logger.info("=========================================")
    
    # Khởi tạo API
    api = BackendApi()
    
    # Parse command line arguments
    target_port = None
    is_restarted = "--restarted" in sys.argv
    for i, arg in enumerate(sys.argv):
        if arg == "--port" and i + 1 < len(sys.argv):
            try:
                target_port = int(sys.argv[i + 1])
            except ValueError:
                pass

    # Khởi tạo HTTP Server: ưu tiên target_port nếu có, fallback sang cổng ngẫu nhiên
    import socket
    port = None
    if target_port:
        for _ in range(25):
            try:
                s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(('127.0.0.1', target_port))
                s.close()
                port = target_port
                break
            except OSError:
                time.sleep(0.4)

    if port is None:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.bind(('', 0))
        port = s.getsockname()[1]
        s.close()

    api.server_port = port
    os.environ['ATM_SERVER_PORT'] = str(port)
    logger.info(f"Starting local HTTP server on port {port}")
    server = create_server(port, api)
    
    # Chạy server ở thread riêng
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    
    # Mở trình duyệt mặc định (nếu restart trên cùng port, tab cũ sẽ tự reconnect)
    url = f"http://127.0.0.1:{port}?t={int(time.time())}"
    logger.info(f"Opening browser: {url}")
    time.sleep(0.5) # Chờ server sẵn sàng
    if not (is_restarted and port == target_port):
        webbrowser.open(url)
    
    print(f"\n[ATM] Application UI is running at: {url}")
    print("[ATM] Please DO NOT close this terminal window while using the app!")
    print("[ATM] (Closing this window will terminate the application)\n")
    
    lifecycle = ApplicationLifecycle()
    lifecycle.is_idle_callback = api.is_idle
    
    # Giữ main thread sống
    try:
        while not lifecycle.should_shutdown():
            time.sleep(0.2)
    except KeyboardInterrupt:
        logger.info("Nhan tin hieu Ctrl+C")

    logger.info("Bat dau quy trinh tat (Graceful Shutdown)...")
    lifecycle.begin_shutdown()
    
    # Dọn dẹp an toàn
    try:
        # Lấy tất cả game_id đang hoạt động
        active_games = set(list(api.active_deployers.keys()) + list(api.cancel_flags.keys()))
        for game_id in active_games:
            logger.info(f"Dừng game/translation: {game_id}")
            api.stop_game(game_id)
            
        logger.info("Tat JobManager...")
        api.job_manager.shutdown(wait=True)
            
    except Exception as e:
        logger.error(f"Lỗi trong quá trình dọn dẹp game process: {e}")
        
    logger.info("Tat HTTP server...")
    server.shutdown()
    logger.info("ATM da tat hoan toan.")
    sys.exit(0)

if __name__ == "__main__":
    main()
