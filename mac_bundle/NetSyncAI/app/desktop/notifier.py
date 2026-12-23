"""Real Windows toast notifications — clickable, branded, and able to
open the web app on click. Falls back gracefully on other platforms /
missing deps so callers can use pystray balloons instead.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger("netsync.notify")

AUMID = "NetSyncAI.App"

_toaster = None


def set_app_user_model_id() -> None:
    """Give this process an identity — required for branded toasts and
    keeps the app grouped properly in Windows' background task list."""
    if os.name != "nt":
        return
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(AUMID)
    except Exception:
        log.debug("AppUserModelID not set", exc_info=True)


def toast(title: str, body: str, url: str | None = None) -> bool:
    """Show a Windows toast; clicking it opens `url` (the web app).
    Returns False when toast support isn't available — caller falls back
    to the tray balloon."""
    if os.name != "nt":
        return False
    global _toaster
    try:
        from windows_toasts import Toast, WindowsToaster
        if _toaster is None:
            _toaster = WindowsToaster("NetSync AI")
        t = Toast([title, body], launch_action=url) if url else Toast([title, body])
        _toaster.show_toast(t)
        return True
    except Exception:
        log.debug("toast failed", exc_info=True)
        return False
