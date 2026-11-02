import os
import tempfile
from pathlib import Path
from typing import Optional, Dict, Any
from atm.utils.logger import get_logger

logger = get_logger(__name__, "platform_diagnostics.log")

# Anti-cheat signatures: (name, list of file/dir patterns or substrings to check)
ANTI_CHEAT_SIGNATURES = [
    ("EasyAntiCheat", [
        "easyanticheat",
        "easyanticheat_setup.exe",
        "easyanticheat_x64.dll",
        "easyanticheat_x86.dll",
        "eac_server.dll",
    ]),
    ("BattlEye", [
        "battleye",
        "beservice.exe",
        "beservice_x64.exe",
        "bedaisy.sys",
    ]),
    ("Denuvo Anti-Tamper", [
        "denuvo",
        "dbdata.dll",
    ]),
    ("Riot Vanguard", [
        "vgk.sys",
        "vgc.exe",
    ]),
]


def detect_anti_cheat(game_dir: str) -> Optional[str]:
    """
    Scans a game directory to detect known anti-cheat systems.
    Returns the name of the anti-cheat if found, otherwise None.
    """
    if not game_dir or not os.path.isdir(game_dir):
        return None

    try:
        p = Path(game_dir)
        # Scan immediate root and 1 level deep
        for root, dirs, files in os.walk(game_dir):
            rel_depth = len(Path(root).relative_to(p).parts)
            if rel_depth > 2:
                dirs.clear()  # Do not recurse deeper than 2 levels
                continue

            names_lower = [f.lower() for f in files] + [d.lower() for d in dirs]
            for ac_name, signatures in ANTI_CHEAT_SIGNATURES:
                for sig in signatures:
                    if any(sig in name for name in names_lower):
                        logger.warning(f"Anti-cheat detected in {game_dir}: {ac_name} (signature: {sig})")
                        return ac_name

    except Exception as e:
        logger.error(f"Error during anti-cheat scan in {game_dir}: {e}")

    return None


def check_directory_permissions(game_dir: str) -> bool:
    """
    Checks if ATM has full read-write permissions in the game directory.
    Attempts to create, write, and unlink a temporary test file.
    Returns True if writable, False if PermissionDenied / WinError 5.
    """
    if not game_dir or not os.path.isdir(game_dir):
        return False

    test_file = None
    try:
        # Create a unique temp file directly in game_dir
        fd, test_file = tempfile.mkstemp(prefix=".atm_perm_test_", dir=game_dir)
        os.write(fd, b"ATM_PERM_CHECK_OK")
        os.close(fd)
        return True
    except (PermissionError, OSError) as e:
        logger.warning(f"Write permission check failed for {game_dir}: {e}")
        return False
    finally:
        if test_file and os.path.exists(test_file):
            try:
                os.remove(test_file)
            except Exception:
                pass


def is_current_process_admin() -> bool:
    """Kiểm tra xem tiến trình ATM hiện tại có đang chạy dưới quyền Administrator không."""
    if os.name != 'nt':
        return os.geteuid() == 0 if hasattr(os, 'geteuid') else False
    try:
        import ctypes
        return ctypes.windll.shell32.IsUserAnAdmin() != 0
    except Exception:
        return False


def is_game_requiring_admin(exe_path: str) -> bool:
    """Kiểm tra xem file thực thi game có nhúng thẻ requireAdministrator trong PE manifest không."""
    if not exe_path or not os.path.isfile(exe_path):
        return False
    try:
        with open(exe_path, "rb") as f:
            chunk = f.read(2 * 1024 * 1024)
            return b"requireAdministrator" in chunk
    except Exception:
        return False


def restart_as_admin(target_port: Optional[int] = None) -> Dict[str, Any]:
    """
    Kích hoạt khởi động lại ATM dưới quyền Administrator thông qua Windows UAC (ShellExecute runas).
    Nếu thành công, lên lịch tắt tiến trình hiện tại sau 0.5s để nhường port.
    """
    if is_current_process_admin():
        return {"status": "already_admin", "message": "ATM is already running as Administrator."}

    if os.name != 'nt':
        return {"status": "unsupported", "message": "Admin elevation is only supported on Windows."}

    import sys
    import ctypes
    import threading

    from pathlib import Path

    port_arg = f"--port {target_port} " if target_port else ""
    extra_args = f"{port_arg}--restarted".strip()

    if getattr(sys, 'frozen', False):
        exe = sys.executable
        params = extra_args
        work_dir = str(Path(sys.executable).resolve().parent)
    else:
        # diagnostics.py: <project_root>/atm/core/platform/diagnostics.py -> parents[3] is project_root
        project_root = Path(__file__).resolve().parents[3]
        run_app_path = project_root / "run_app.py"
        if not run_app_path.is_file() and sys.argv and os.path.isfile(sys.argv[0]):
            run_app_path = Path(sys.argv[0]).resolve()

        exe = sys.executable
        params = f'"{run_app_path}" {extra_args}'.strip()
        work_dir = str(project_root)

    try:
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe, params, work_dir, 1)
        if ret <= 32:
            err = ctypes.GetLastError()
            if err == 1223 or ret == 5:
                logger.info("User cancelled Administrator UAC elevation.")
                return {"status": "cancelled", "message": "User cancelled Administrator elevation."}
            logger.error(f"ShellExecute failed with code {ret}, WinError: {err}")
            return {"status": "error", "error": f"Failed to elevate: ShellExecute code {ret}, WinError {err}"}

        logger.info(f"Successfully launched elevated process (ret={ret}). Scheduling current process shutdown...")

        def _schedule_shutdown():
            import time
            time.sleep(0.4)
            try:
                from atm.core.lifecycle import ApplicationLifecycle
                ApplicationLifecycle().request_shutdown()
            except Exception as ex:
                logger.error(f"Error during scheduled shutdown after admin restart: {ex}")

        threading.Thread(target=_schedule_shutdown, daemon=True).start()

        return {"status": "restarting", "message": "Restarting as Administrator...", "port": target_port}

    except Exception as e:
        logger.error(f"Unexpected error in restart_as_admin: {e}")
        return {"status": "error", "error": str(e)}

