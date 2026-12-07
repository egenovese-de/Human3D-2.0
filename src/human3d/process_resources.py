"""Low-frequency working-set and CPU sampling of the desktop process tree."""
from dataclasses import dataclass, field
import os
from pathlib import Path
import sys
from time import monotonic


def linux_tree(root):
    proc = Path("/proc")
    hz = os.sysconf("SC_CLK_TCK")
    page = os.sysconf("SC_PAGE_SIZE")
    records = {}
    children = {}
    for entry in proc.iterdir():
        if not entry.name.isdecimal():
            continue
        try:
            values = (entry / "stat").read_text().rsplit(")", 1)[1].split()
            pid, parent = int(entry.name), int(values[1])
            records[pid] = int(values[19]), (int(values[11]) + int(values[12])) / hz, int(values[21]) * page
            children.setdefault(parent, []).append(pid)
        except (OSError, ValueError, IndexError):
            continue
    return descendants(root, children), records


def descendants(root, children):
    found, pending = {root}, [root]
    while pending:
        for pid in children.get(pending.pop(), ()):
            if pid not in found:
                found.add(pid)
                pending.append(pid)
    return found


def windows_tree(root):
    import ctypes as c
    from ctypes import wintypes as w

    class Entry(c.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                    ("heap", c.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                    ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                    ("name", w.WCHAR * 260)]

    class Memory(c.Structure):
        _fields_ = [("size", w.DWORD), ("faults", w.DWORD)] + [
            (name, c.c_size_t) for name in ("peak", "working", "quota_peak", "quota",
                                          "nonpaged_peak", "nonpaged", "pagefile", "peak_pagefile")]

    kernel = c.windll.kernel32
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes, snapshot.restype = [w.DWORD, w.DWORD], w.HANDLE
    first, following = kernel.Process32FirstW, kernel.Process32NextW
    for operation in (first, following):
        operation.argtypes, operation.restype = [w.HANDLE, c.POINTER(Entry)], w.BOOL
    close = kernel.CloseHandle
    close.argtypes, close.restype = [w.HANDLE], w.BOOL
    opened = kernel.OpenProcess
    opened.argtypes, opened.restype = [w.DWORD, w.BOOL, w.DWORD], w.HANDLE
    times = kernel.GetProcessTimes
    times.argtypes, times.restype = [w.HANDLE, *([c.POINTER(w.FILETIME)] * 4)], w.BOOL
    memory_info = c.windll.psapi.GetProcessMemoryInfo
    memory_info.argtypes, memory_info.restype = [w.HANDLE, c.POINTER(Memory), w.DWORD], w.BOOL
    handle = snapshot(2, 0)
    if handle in (None, c.c_void_p(-1).value):
        raise OSError("Process snapshot unavailable")
    children = {}
    try:
        item = Entry()
        item.size = c.sizeof(item)
        found = first(handle, c.byref(item))
        while found:
            children.setdefault(item.parent, []).append(item.pid)
            found = following(handle, c.byref(item))
    finally:
        close(handle)
    pids = descendants(root, children)
    records = {}
    for pid in pids:
        # Request VM read for working-set access, with CPU-only access as a fallback.
        process = opened(0x1010, False, pid) or opened(0x1000, False, pid)
        if not process:
            continue
        try:
            start, end, kernel_time, user_time = (w.FILETIME() for _ in range(4))
            memory = Memory()
            memory.size = c.sizeof(memory)
            cpu = birth = None
            if times(process, c.byref(start), c.byref(end), c.byref(kernel_time), c.byref(user_time)):
                birth = (start.dwHighDateTime << 32) + start.dwLowDateTime
                kernel_ticks = (kernel_time.dwHighDateTime << 32) + kernel_time.dwLowDateTime
                user_ticks = (user_time.dwHighDateTime << 32) + user_time.dwLowDateTime
                cpu = (kernel_ticks + user_ticks) / 10_000_000
            rss = memory.working if memory_info(process, c.byref(memory), memory.size) else None
            records[pid] = birth, cpu, rss
        finally:
            close(process)
    return pids, records


@dataclass
class ProcessTreeSampler:
    root: int = field(default_factory=os.getpid)
    previous: dict = field(default_factory=dict)
    wall: float = field(default_factory=monotonic)
    peak: int | None = None

    def reset(self):
        self.previous.clear()
        self.wall = monotonic()
        self.peak = None

    def sample(self):
        try:
            if sys.platform == "win32":
                pids, records = windows_tree(self.root)
            elif sys.platform.startswith("linux"):
                pids, records = linux_tree(self.root)
            else:
                return None, None, self.peak, None
        except (OSError, ValueError, AttributeError):
            return None, None, self.peak, None
        now = monotonic()
        complete = set(records) == pids
        previous = self.previous
        usage = rss = None
        if complete and records and all(row[2] is not None for row in records.values()):
            rss = sum(row[2] for row in records.values())
            self.peak = max(self.peak or 0, rss)
        if complete and previous and all(row[1] is not None for row in records.values()):
            elapsed = max(now - self.wall, .001)
            delta = 0.
            for pid, (start, cpu, _) in records.items():
                old = previous.get(pid)
                delta += max(0., cpu - old[1]) if old and old[0] == start and old[1] is not None else cpu
            usage = 100 * delta / elapsed
        self.previous, self.wall = records, now
        return usage, rss, self.peak, len(pids) - 1
