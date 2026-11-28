"""Win32 view of SynthEyes' dialog windows (Windows only, same machine).

SyPy3's Popup() returns ONE modal dialog. When SynthEyes stacks two (e.g. the
solver log "Cancelled" with the auto-solve "coordinate system?" question on
top), Popup() can keep returning the one underneath, which is disabled while
the other waits for an answer. These helpers list every visible dialog of the
SynthEyes process (title + enabled) and click a standard Win32 button in a
named dialog. Only standard "Button" controls are clicked here (BM_CLICK);
SynthEyes' own controls go through SyPy (popup_click).
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as W

_u = ctypes.windll.user32
_ENUM = ctypes.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM)
BM_CLICK = 0x00F5


def _text(h) -> str:
    n = _u.GetWindowTextLengthW(h)
    b = ctypes.create_unicode_buffer(n + 1)
    _u.GetWindowTextW(h, b, n + 1)
    return b.value


def _cls(h) -> str:
    b = ctypes.create_unicode_buffer(256)
    _u.GetClassNameW(h, b, 256)
    return b.value


def dialogs(pid: int) -> list[dict]:
    """Visible top-level dialog windows (#32770) owned by process `pid`."""
    out: list[dict] = []
    if not pid:
        return out

    @_ENUM
    def cb(h, _l):
        p = W.DWORD()
        _u.GetWindowThreadProcessId(h, ctypes.byref(p))
        if p.value == pid and _u.IsWindowVisible(h) and _cls(h) == "#32770":
            out.append({"hwnd": int(h), "title": _text(h),
                        "enabled": bool(_u.IsWindowEnabled(h))})
        return True

    _u.EnumWindows(cb, 0)
    return out


def buttons(hwnd: int) -> list[dict]:
    out: list[dict] = []

    @_ENUM
    def cb(h, _l):
        c = _cls(h)
        if c in ("Button", "Butt"):
            out.append({"hwnd": int(h), "name": _text(h), "class": c,
                        "enabled": bool(_u.IsWindowEnabled(h))})
        return True

    _u.EnumChildWindows(W.HWND(hwnd), cb, 0)
    return out


TDM_CLICK_BUTTON = 0x0400 + 102     # WM_USER + 102
IDYES = 6


def taskdialog_yes(hwnd: int) -> None:
    """Press Yes in a Windows TaskDialog (e.g. the file dialog's "Confirm Save
    As ... already exists. Replace it?"). Its buttons are drawn by DirectUI, not
    child Button windows, so BM_CLICK cannot reach them."""
    _u.PostMessageW(W.HWND(hwnd), TDM_CLICK_BUTTON, IDYES, 0)


def click_button(hwnd: int, label: str) -> str:
    """Post BM_CLICK to the standard button labelled `label` (case/&-insensitive)
    in dialog `hwnd`. Returns the clicked label; raises LookupError if absent."""
    norm = lambda s: s.replace("&", "").strip().lower()
    want = norm(label)
    bs = buttons(hwnd)
    for b in bs:
        if b["class"] == "Button" and norm(b["name"]) == want:
            _u.PostMessageW(W.HWND(b["hwnd"]), BM_CLICK, 0, 0)
            return b["name"]
    raise LookupError(f"no standard button {label!r}; buttons: "
                      f"{[(b['name'], b['class']) for b in bs]}")
