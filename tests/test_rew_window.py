"""Nur die Windows-Zuordnung. Keine Verbindung mit REW, keine Fensterbewegungen."""
from types import SimpleNamespace
import struct

import pytest

from spatial_analyzer import rew_window as rw


@pytest.mark.parametrize("api,expected", [
    ("4735", 4735), ("http://127.0.0.1:4735", 4735), ("http://localhost:4736", 4736),
    ("http://192.0.2.1:4735", None), ("0", None), ("http://localhost", None),
    ("http://localhost:99999", None), ("", None),
])
def test_local_only(api, expected):
    assert rw.local_port(api) == expected


@pytest.mark.parametrize("owners,handles,expected", [
    ([{22}, {22}], [101], 101), ([{22, 23}], [101], None), ([set()], [101], None),
    ([{22}], [], None), ([{22}], [101, 102], None), ([{22}, {23}], [101], None),
])
def test_window_requires_unique_stable_listener(monkeypatch, owners, handles, expected):
    calls = []
    owners = iter(owners)
    monkeypatch.setattr(rw, "_owners", lambda port: next(owners))

    def windows(prefix, owner):
        calls.append((prefix, owner))
        return handles

    monkeypatch.setattr(rw, "windows", windows)
    assert rw.target(4735) == expected
    assert not calls or calls == [("REW V", 22)]


def test_windows_listener_records_v4_v6(monkeypatch):
    # MIB_TCPROW_OWNER_PID und MIB_TCP6ROW_OWNER_PID, Netzwerk-Bytefolge am Port.
    def query(buffer, length, sort, family, kind, flags):
        assert kind == 3
        data = bytearray(struct.pack("<I", 2))
        assert family in (2, 23)  # Windows AF_INET / AF_INET6
        for port, pid in ((4736, 111), (4735, 222 if family == 2 else 333)):
            if family == 2:
                data += struct.pack("<II", 2, 0) + struct.pack("!H", port) + bytes(10)
            else:
                data += bytes(20) + struct.pack("!H", port) + bytes(30)
            data += struct.pack("<I", pid)
        length._obj.value = len(data)
        if buffer is None:
            return 122
        buffer.raw = data
        return 0

    api = SimpleNamespace(iphlpapi=SimpleNamespace(GetExtendedTcpTable=query))
    monkeypatch.setattr(rw.ctypes, "windll", api, raising=False)
    assert rw._owners(4735) == {222, 333}
    assert rw._owners(4736) == {111}
    assert not rw._owners(4700)


def test_focus_does_not_restore_an_open_or_disabled_window(monkeypatch):
    calls = []
    api = SimpleNamespace(
        IsWindowEnabled=lambda h: h.value != 3, IsIconic=lambda h: h.value == 2,
        ShowWindow=lambda h, mode: calls.append((h.value, mode)),
        SetForegroundWindow=lambda h: calls.append(h.value) or True,
    )
    monkeypatch.setattr(rw.ctypes, "windll", SimpleNamespace(user32=api), raising=False)
    assert rw.foreground(1) and rw.foreground(2)
    assert not rw.foreground(3)
    assert calls == [1, (2, 9), 2]
