import os
import subprocess
import threading
import time
from typing import Callable, Optional
import psutil

from atm.core.platform.contracts import SteamProcessState
from atm.core.platform.steam import SteamIntegration
from atm.utils.logger import get_logger

logger = get_logger(__name__, "deploy.log")


class ProcessMonitor:
    """
    Theo dõi vòng đời của tiến trình Game và toàn bộ cây tiến trình con
    sử dụng Canonical State Machine và Process Hunting Mode.
    """

    def __init__(self) -> None:
        self.process: Optional[subprocess.Popen] = None
        self.target_process: Optional[psutil.Process] = None
        self.monitor_thread: Optional[threading.Thread] = None
        self.is_monitoring: bool = False
        self.last_error: Optional[str] = None
        self.last_error_code: Optional[str] = None
        self.state: SteamProcessState = SteamProcessState.IDLE
        self.on_exit_callback: Optional[Callable[[], None]] = None
        self._cancel_requested: bool = False

    def get_state(self) -> SteamProcessState:
        """Trả về trạng thái hiện tại của monitor."""
        return self.state

    def start_and_monitor(
        self,
        exe_path: str,
        cwd: str,
        on_exit_callback: Callable[[], None],
        app_id: Optional[int] = None,
        handoff_timeout: Optional[float] = None,
    ) -> bool:
        """
        Khởi chạy và giám sát tiến trình game.
        Hỗ trợ cả Direct Exe và Steam Protocol Launch (steam://run/<app_id>).
        Sử dụng State Machine: IDLE -> LAUNCH_REQUESTED -> HANDOFF_PENDING -> GAME_RUNNING -> GAME_EXITED -> CLEANUP.
        """
        try:
            self.on_exit_callback = on_exit_callback
            self.is_monitoring = True
            self._cancel_requested = False
            self.target_process = None
            self.state = SteamProcessState.LAUNCH_REQUESTED

            norm_exe_path = os.path.normpath(exe_path).lower()
            exe_name = os.path.basename(exe_path).lower()
            norm_cwd = os.path.normpath(cwd).lower()

            # Luồng 1: Khởi chạy qua Steam Protocol nếu có app_id
            if app_id:
                logger.info(f"[Steam Mode] Launching AppID {app_id} via Steam Protocol...")
                launched = SteamIntegration.launch_game(app_id)
                if not launched:
                    self.state = SteamProcessState.FAILED
                    self.is_monitoring = False
                    on_exit_callback()
                    return False
                self.process = None
            else:
                # Luồng 2: Khởi chạy Non-Steam trực tiếp
                logger.info(f"[Direct Mode] Starting process: {exe_path} in {cwd}")
                try:
                    self.process = subprocess.Popen([exe_path], cwd=cwd)
                except OSError as e:
                    if getattr(e, 'winerror', None) == 740 or "740" in str(e):
                        logger.info(f"[Direct Mode] Executable requires elevation (WinError 740). Requesting UAC elevation via Windows Shell...")
                        try:
                            if hasattr(os, 'startfile'):
                                os.startfile(exe_path, "runas")
                            else:
                                import ctypes
                                ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", exe_path, None, cwd, 1)
                                if ret <= 32:
                                    raise OSError(f"ShellExecute failed with code {ret}")
                            self.process = None
                            handoff_timeout = max(handoff_timeout or 0, 60.0)
                            logger.info(f"Elevation requested successfully. Switching to Process Hunting (timeout={handoff_timeout}s)...")
                        except OSError as uac_err:
                            if getattr(uac_err, 'winerror', None) == 1223:
                                logger.warning(f"User cancelled UAC elevation prompt for {exe_path}")
                                self.last_error = "User cancelled Administrator elevation (UAC)."
                                self.last_error_code = "toast.uac_cancelled"
                            else:
                                logger.error(f"UAC elevation failed: {uac_err}")
                                self.last_error = f"UAC elevation failed: {uac_err}"
                                self.last_error_code = "toast.uac_failed"
                            self.state = SteamProcessState.FAILED
                            self.is_monitoring = False
                            if self.on_exit_callback:
                                self.on_exit_callback()
                            return False
                    else:
                        raise

            def wait_for_exit() -> None:
                parent: Optional[psutil.Process] = None

                try:
                    # 1. Giai đoạn HANDOFF_PENDING: Săn tìm tiến trình game
                    self.state = SteamProcessState.HANDOFF_PENDING
                    effective_timeout = handoff_timeout if handoff_timeout is not None else (60.0 if app_id else 1.5)
                    logger.info(f"Entered HANDOFF_PENDING state (timeout={effective_timeout}s) for {exe_path}")

                    start_time = time.time()
                    while self.is_monitoring and not self._cancel_requested:
                        # Nếu chạy direct mode và self.process vẫn còn sống
                        if self.process and parent is None:
                            try:
                                proc = psutil.Process(self.process.pid)
                                if proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
                                    parent = proc
                                    break
                            except (psutil.NoSuchProcess, psutil.AccessDenied):
                                pass

                        elapsed = time.time() - start_time
                        if elapsed > effective_timeout:
                            logger.warning(f"Process hunting timed out after {effective_timeout}s for {exe_path}")
                            self.state = SteamProcessState.LAUNCH_TIMEOUT
                            return

                        # Quét danh sách tiến trình trên toàn hệ thống (Process Hunting)
                        for p in psutil.process_iter(['exe', 'name', 'pid']):
                            try:
                                # Kiểm tra đường dẫn exe tuyệt đối
                                p_exe = p.info.get('exe')
                                if p_exe and os.path.normpath(p_exe).lower() == norm_exe_path:
                                    if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                                        parent = p
                                        break

                                # Kiểm tra tên exe
                                p_name = p.info.get('name')
                                if p_name and p_name.lower() == exe_name:
                                    if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                                        parent = p
                                        break

                                # Kiểm tra cwd nếu tiến trình nằm trong thư mục game (cho custom launcher)
                                if p_name and p_name.lower().endswith(".exe") and not p_name.lower().startswith("unitycrashhandler"):
                                    try:
                                        p_cwd = p.cwd()
                                        if p_cwd and norm_cwd in os.path.normpath(p_cwd).lower():
                                            if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                                                parent = p
                                                break
                                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                                        pass
                            except (psutil.NoSuchProcess, psutil.AccessDenied):
                                continue

                        if parent:
                            break

                        time.sleep(0.3)  # Polling 0.3s trong giai đoạn săn tìm để phản hồi tức thì

                    if not parent or not self.is_monitoring or self._cancel_requested:
                        logger.info("No active game process confirmed or cancellation requested.")
                        return

                    # 2. Giai đoạn GAME_RUNNING: Giám sát toàn bộ cây tiến trình
                    self.target_process = parent
                    self.state = SteamProcessState.GAME_RUNNING
                    logger.info(f"Target process confirmed (PID {parent.pid}). Entered GAME_RUNNING state.")

                    while self.is_monitoring and not self._cancel_requested:
                        time.sleep(1.0)
                        try:
                            procs = [parent] + parent.children(recursive=True)
                        except (psutil.NoSuchProcess, psutil.AccessDenied):
                            procs = [parent]

                        still_alive = False
                        for p in procs:
                            try:
                                if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                                    still_alive = True
                                    break
                            except (psutil.NoSuchProcess, psutil.AccessDenied):
                                pass

                        if not still_alive:
                            # Kiểm tra xem có tiến trình handoff tiếp theo không (ví dụ Launcher -> Game)
                            handoff_proc = None
                            for p in psutil.process_iter(['exe', 'name', 'pid']):
                                try:
                                    if parent and p.pid == parent.pid:
                                        continue
                                    p_exe = p.info.get('exe')
                                    if p_exe and os.path.normpath(p_exe).lower() == norm_exe_path:
                                        if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                                            handoff_proc = p
                                            break
                                    p_name = p.info.get('name')
                                    if p_name and p_name.lower() == exe_name:
                                        if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                                            handoff_proc = p
                                            break
                                except (psutil.NoSuchProcess, psutil.AccessDenied):
                                    pass

                            if handoff_proc:
                                logger.info(f"Secondary handoff detected during runtime. New PID {handoff_proc.pid}")
                                parent = handoff_proc
                                time.sleep(1.0)
                                continue
                            else:
                                logger.info("All processes in the target game tree have terminated.")
                                break

                except Exception as e:
                    logger.error(f"Process monitoring exception: {e}")
                    self.state = SteamProcessState.FAILED
                finally:
                    self.is_monitoring = False
                    if self.state not in (SteamProcessState.LAUNCH_TIMEOUT, SteamProcessState.FAILED):
                        self.state = SteamProcessState.GAME_EXITED
                    logger.info("Process tree exited. Triggering on_exit_callback...")
                    if self.on_exit_callback:
                        self.on_exit_callback()

            self.monitor_thread = threading.Thread(target=wait_for_exit, daemon=True)
            self.monitor_thread.start()
            return True

        except Exception as e:
            logger.error(f"Failed to start process monitoring for {exe_path}: {e}")
            self.last_error = str(e)
            self.is_monitoring = False
            self.state = SteamProcessState.FAILED
            if self.on_exit_callback:
                self.on_exit_callback()
            return False

    def stop(self) -> None:
        """Dừng tiến trình và toàn bộ cây tiến trình nếu đang chạy."""
        self._cancel_requested = True
        self.is_monitoring = False
        on_exit = getattr(self, 'on_exit_callback', None)
        logger.info("Stopping process tree manually...")
        
        proc_to_kill = self.target_process
        if proc_to_kill is None and self.process:
            try:
                proc_to_kill = psutil.Process(self.process.pid)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                proc_to_kill = None

        if proc_to_kill:
            try:
                try:
                    for child in proc_to_kill.children(recursive=True):
                        try:
                            child.kill()
                        except psutil.NoSuchProcess:
                            pass
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    pass
                proc_to_kill.kill()
                try:
                    proc_to_kill.wait(timeout=3.0)
                except (psutil.TimeoutExpired, psutil.NoSuchProcess):
                    pass
            except Exception as e:
                logger.error(f"Error killing process tree: {e}")

        self.state = SteamProcessState.GAME_EXITED
        if on_exit:
            try:
                on_exit()
            except Exception as e:
                logger.error(f"Error executing on_exit callback in stop(): {e}")

    @staticmethod
    def is_game_running(exe_path: Optional[str]) -> bool:
        """Kiểm tra xem file thực thi game (hoặc tiến trình tương ứng) có đang chạy trên OS không."""
        if not exe_path:
            return False
        try:
            norm_exe_path = os.path.normpath(exe_path).lower()
            exe_name = os.path.basename(exe_path).lower()
            for p in psutil.process_iter(['exe', 'name']):
                try:
                    p_exe = p.info.get('exe')
                    if p_exe and os.path.normpath(p_exe).lower() == norm_exe_path:
                        if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                            return True
                    p_name = p.info.get('name')
                    if p_name and p_name.lower() == exe_name:
                        if p.is_running() and p.status() != psutil.STATUS_ZOMBIE:
                            try:
                                if p.exe() and os.path.normpath(p.exe()).lower() == norm_exe_path:
                                    return True
                            except (psutil.NoSuchProcess, psutil.AccessDenied):
                                return True
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception as e:
            logger.debug(f"Error checking if game is running: {e}")
        return False
