"""Fenstersteuerung zum Messabend (docs/SPECIFICATION.md, #284). Keine REW-API-Aufrufe."""
from __future__ import annotations

import ctypes
import struct
import sys
from ctypes import wintypes
from urllib.parse import urlsplit

REW_TITEL_ANFANG = "REW V"
# Adressfamilien der Windows-IP-Helper-API (Winsock). Hier wird kein Socket geöffnet.
AF_INET, AF_INET6 = 2, 23


def local_port(api: str) -> int | None:
    """Nur die von der Sitzung bestätigte lokale Adresse verwenden."""
    try:
        url = urlsplit("http://127.0.0.1:" + api if api.isdecimal() else api)
        if url.scheme == "http" and url.hostname in ("localhost", "127.0.0.1") and url.port:
            return url.port
    except ValueError:
        pass
    return None


def _owners(port: int) -> set[int]:
    """TCP_TABLE_OWNER_PID_LISTENER. Java kann auch auf einem Dual-Stack-Socket lauschen."""
    query = ctypes.windll.iphlpapi.GetExtendedTcpTable  # type: ignore[attr-defined]
    owners = set()
    for family, size, port_at in ((AF_INET, 24, 8), (AF_INET6, 56, 20)):
        length = wintypes.DWORD()
        table = None
        for _ in range(3):
            code = query(table, ctypes.byref(length), False, family, 3, 0)
            if code == 0 and table is not None:
                break
            if code != 122:  # ERROR_INSUFFICIENT_BUFFER
                raise OSError(code, "GetExtendedTcpTable")
            table = ctypes.create_string_buffer(length.value)
        else:
            raise OSError("GetExtendedTcpTable")
        count = struct.unpack_from("<I", table)[0]
        if 4 + count * size > len(table):
            raise OSError("GetExtendedTcpTable")
        for n in range(count):
            offset = 4 + size * n
            if struct.unpack_from("!H", table, offset + port_at)[0] == port:
                owners.add(struct.unpack_from("<I", table, offset + size - 4)[0])
    return owners


def windows(prefix: str, owner: int | None = None) -> list[int]:
    """Sichtbare Hauptfenster, optional auf den Besitzer des API-Ports beschränkt."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)  # type: ignore[attr-defined]
    def visit(handle: int, _: int) -> bool:
        hwnd = wintypes.HWND(handle)
        if not user32.IsWindowVisible(hwnd):
            return True
        if owner is not None:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value != owner or user32.GetWindow(hwnd, 4):  # GW_OWNER, z. B. Messdialog
                return True
        length = user32.GetWindowTextLengthW(hwnd)
        title = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, title, length + 1)
        if title.value.startswith(prefix):
            found.append(handle)
        return True

    if not user32.EnumWindows(visit, 0):
        raise OSError("EnumWindows")
    return found


def target(port: int) -> int | None:
    owners = _owners(port)
    if len(owners) != 1 or 0 in owners:
        return None
    matches = windows(REW_TITEL_ANFANG, next(iter(owners)))
    if len(matches) == 1 and _owners(port) == owners:
        return matches[0]
    return None


def arrange(rew: int, own: int, fraction: float) -> bool:
    """Gemeinsame Aufteilung des Windows-Arbeitsbereichs für Konsole und Tk."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    rect = wintypes.RECT()
    if not user32.SystemParametersInfoW(0x30, 0, ctypes.byref(rect), 0):
        return False
    middle = rect.left + int((rect.right - rect.left) * fraction)
    for handle, x, width in ((rew, rect.left, middle - rect.left), (own, middle, rect.right - middle)):
        if handle:
            hwnd = wintypes.HWND(handle)
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
            if not user32.MoveWindow(hwnd, x, rect.top, width, rect.bottom - rect.top, True):
                return False
    return bool(rew and own)


def foreground(handle: int) -> bool:
    """Bestehende Größe und Lage erhalten. Windows kann den Fokus verweigern."""
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = wintypes.HWND(handle)
    if not handle or not user32.IsWindowEnabled(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)  # SW_RESTORE
    return bool(user32.SetForegroundWindow(hwnd))


def _root_handle(root) -> int:
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    user32.GetAncestor.restype = wintypes.HWND
    return user32.GetAncestor(wintypes.HWND(root.winfo_id()), 2) or 0  # GA_ROOT


def focus(root, port: int, to_rew: bool) -> bool:
    if sys.platform != "win32":
        return False
    handle = target(port) if to_rew else _root_handle(root)
    return bool(handle and foreground(handle))


def show(root, port: int, visible: bool) -> bool:
    if sys.platform != "win32":
        return False
    handle = target(port)
    if not handle:
        return False
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    hwnd = wintypes.HWND(handle)
    if not user32.IsWindowEnabled(hwnd):  # Ein modaler Dialog darf nicht verdeckt werden.
        return False
    if visible:
        own = _root_handle(root)
        if not own or own == handle or not arrange(handle, own, 0.5):
            return False
        user32.SetForegroundWindow(hwnd)
    else:
        user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE, nie schließen
        if not user32.IsIconic(hwnd):
            return False
    return True
