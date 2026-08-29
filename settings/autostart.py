import sys
import ctypes
import logging
import subprocess
import tempfile
import winreg
from pathlib import Path
from config import APP_NAME

logger = logging.getLogger(__name__)


def _is_elevated() -> bool:
    """True if the current process runs with administrator elevation."""
    if sys.platform != "win32":
        return True
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False

REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
CREATE_NO_WINDOW = 0x08000000


def _clean_registry():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except FileNotFoundError:
                pass
    except Exception:
        pass


def _task_exists() -> bool:
    try:
        res = subprocess.run(
            ["schtasks", "/query", "/tn", APP_NAME],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            text=True,
            errors="replace",
        )
        return res.returncode == 0
    except Exception as e:
        logger.warning("Failed to query Task Scheduler: %s", e)
        return False


def is_autostart_enabled() -> bool:
    """
    Checks whether the application is scheduled in Task Scheduler or registered in Run registry.
    """
    # 1. Check Task Scheduler (required for uac_admin=True apps)
    if _task_exists():
        return True

    # 2. Fallback check for legacy registry key
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, APP_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception as e:
        logger.warning("Failed to query autostart registry key: %s", e)
        return False


def set_autostart_enabled(enabled: bool) -> bool:
    """
    Registers or unregisters the application in Windows Task Scheduler (with HIGHEST privileges
    for UAC compatibility) and cleans up legacy registry keys.
    """
    _clean_registry()

    if enabled:
        if getattr(sys, "frozen", False):
            exe_target = f'"{Path(sys.executable).resolve()}"'
        else:
            python_exe = Path(sys.executable).resolve()
            if python_exe.name.lower() == "python.exe":
                pythonw = python_exe.with_name("pythonw.exe")
                if pythonw.exists():
                    python_exe = pythonw
            main_py = Path(__file__).resolve().parent.parent / "main.py"
            exe_target = f'"{python_exe}" "{main_py}"'

def _schtasks_create(exe_target: str, highest: bool) -> bool:
    cmd = ["schtasks", "/create", "/tn", APP_NAME, "/tr", exe_target, "/sc", "ONLOGON"]
    if highest:
        cmd += ["/rl", "HIGHEST"]
    cmd += ["/f"]
    try:
        res = subprocess.run(
            cmd,
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            text=True,
            errors="replace",
        )
        if res.returncode == 0:
            logger.info("Autostart task created (rl=%s) for %s: %s",
                        "HIGHEST" if highest else "LIMITED", APP_NAME, exe_target)
            return True
        logger.warning("schtasks create failed (rl=%s): %s",
                       "HIGHEST" if highest else "LIMITED", (res.stderr or res.stdout).strip())
    except Exception as e:
        logger.error("Exception creating task in Task Scheduler: %s", e)
    return False


def _elevate_and_create_task(exe_target: str) -> bool:
    """
    Creates the Task Scheduler task from an elevated helper process (one UAC prompt).
    Needed when the app itself runs non-elevated (e.g. dev mode), since /rl HIGHEST
    requires elevation.
    """
    ps1 = Path(tempfile.gettempdir()) / f"{APP_NAME}_autostart_task.ps1"
    quoted_target = exe_target.replace("'", "''")
    inner = (
        f'schtasks /create /tn "{APP_NAME}" /tr \'{quoted_target}\' /sc ONLOGON /rl HIGHEST /f | Out-Null\n'
        "exit $LASTEXITCODE\n"
    )
    cmd = (
        "Start-Process powershell -Verb RunAs -Wait -WindowStyle Hidden "
        f"-ArgumentList '-NoProfile -ExecutionPolicy Bypass -File \"{ps1}\"'"
    )
    try:
        ps1.write_text(inner, encoding="utf-8-sig")
        subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            capture_output=True,
            creationflags=CREATE_NO_WINDOW,
            text=True,
            errors="replace",
            timeout=180,
        )
    except Exception as e:
        logger.error("Elevated task creation failed: %s", e)
        return False
    finally:
        try:
            ps1.unlink(missing_ok=True)
        except Exception:
            pass
    if _task_exists():
        logger.info("Autostart task created via UAC elevation.")
        return True
    logger.warning("Elevated task creation produced no task (UAC declined or schtasks error).")
    return False


def set_autostart_enabled(enabled: bool) -> bool:
    """
    Registers or unregisters the application in Windows Task Scheduler (with HIGHEST privileges
    for UAC compatibility) and cleans up legacy registry keys.
    """
    _clean_registry()

    if enabled:
        if getattr(sys, "frozen", False):
            exe_target = f'"{Path(sys.executable).resolve()}"'
        else:
            python_exe = Path(sys.executable).resolve()
            if python_exe.name.lower() == "python.exe":
                pythonw = python_exe.with_name("pythonw.exe")
                if pythonw.exists():
                    python_exe = pythonw
            main_py = Path(__file__).resolve().parent.parent / "main.py"
            exe_target = f'"{python_exe}" "{main_py}"'

        if _is_elevated():
            created = _schtasks_create(exe_target, highest=True)
        else:
            # Non-elevated process: /rl HIGHEST requires elevation, ask via UAC.
            created = _elevate_and_create_task(exe_target)
            if not created:
                created = _schtasks_create(exe_target, highest=False)

        if created:
            return True

        # Degraded fallback: registry autostart launches the app WITHOUT elevation,
        # so capturing elevated windows (Task Manager etc.) will not work until the
        # app runs elevated once and ensure_elevated_autostart() migrates it back.
        logger.warning("Task Scheduler autostart unavailable; falling back to HKCU Run "
                       "(app will start non-elevated).")
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, exe_target)
                logger.info("Fallback autostart registered in registry: %s", APP_NAME)
                return True
        except Exception as e:
            logger.error("Fallback registry autostart also failed: %s", e)
            return False
    else:
        success = True
        try:
            res = subprocess.run(
                ["schtasks", "/delete", "/tn", APP_NAME, "/f"],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
                text=True,
                errors="replace",
            )
            if res.returncode == 0:
                logger.info("Autostart task deleted from Task Scheduler for %s", APP_NAME)
            elif "not find" not in res.stderr.lower() and "не найден" not in res.stderr.lower():
                logger.warning("schtasks delete returned code %s: %s", res.returncode, res.stderr)
        except Exception as e:
            logger.error("Exception deleting task from Task Scheduler: %s", e)
            success = False

        return success


def ensure_elevated_autostart() -> None:
    """
    Startup self-heal: when running elevated, migrates a degraded legacy registry
    autostart to an elevated Task Scheduler task. Non-elevated runs (dev mode) are a no-op.
    """
    if sys.platform != "win32" or not _is_elevated():
        return
    if _task_exists():
        _clean_registry()
        return
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_KEY, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, APP_NAME)
    except FileNotFoundError:
        return
    except Exception as e:
        logger.warning("Failed to check legacy registry autostart: %s", e)
        return
    logger.info("Migrating registry autostart to elevated Task Scheduler task.")
    set_autostart_enabled(True)

