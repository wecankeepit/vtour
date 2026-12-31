"""A memory guard for long, heavy stages (2026-11-23: the 56 km LA drone export paged the 16 GB PC until it froze).

check(stage) raises MemoryGuard, a clean failure the stage reports, when free physical RAM is under MIN_FREE_GB while
this process holds OWN_GB or more, or this process's private bytes pass MAX_PRIVATE_GB, instead of letting the PC page itself to a standstill. Both can be
set by the environment (JE_MIN_FREE_GB, JE_MAX_PRIVATE_GB); JE_MEMGUARD=0 turns it off (tests that fake memory).
Cheap enough to call every few thousand items (two kernel calls).
"""
from __future__ import annotations

import os
import sys

GB = 1 << 30
MIN_FREE_GB = float(os.environ.get("JE_MIN_FREE_GB") or 1.0)
MAX_PRIVATE_GB = float(os.environ.get("JE_MAX_PRIVATE_GB") or 4.0)
OWN_GB = 0.5  # low free RAM stops a stage only once it holds this much itself (a small job is not what pages the PC)


class MemoryGuard(RuntimeError):
    """The stage stopped before the PC ran out of memory."""


def _win():
    import ctypes
    import ctypes.wintypes as wt

    class MEM(ctypes.Structure):
        _fields_ = [("dwLength", wt.DWORD), ("dwMemoryLoad", wt.DWORD), ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong), ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong), ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong), ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    class PROCMEM(ctypes.Structure):
        _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
                    ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                    ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                    ("PeakPagefileUsage", ctypes.c_size_t)]
    return ctypes, MEM, PROCMEM


def status() -> tuple[float, float]:
    """(free physical RAM GB, this process's private GB); (inf, 0) where it cannot be read."""
    if sys.platform != "win32":
        from . import procs
        return procs.memory_gb()
    ctypes, MEM, PROCMEM = _win()
    m = MEM()
    m.dwLength = ctypes.sizeof(MEM)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m))
    pm = PROCMEM()
    pm.cb = ctypes.sizeof(PROCMEM)
    k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
    k32.GetCurrentProcess.restype = ctypes.c_void_p  # a pseudo-handle (-1): 64 bits, not a truncated int
    psapi.GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint32]
    psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pm), pm.cb)
    return m.ullAvailPhys / GB, pm.PagefileUsage / GB


def check(stage: str, min_free_gb: float | None = None, max_private_gb: float | None = None) -> None:
    if os.environ.get("JE_MEMGUARD") == "0":
        return
    lo = MIN_FREE_GB if min_free_gb is None else min_free_gb
    hi = MAX_PRIVATE_GB if max_private_gb is None else max_private_gb
    free, priv = status()
    if free < lo and priv >= OWN_GB:
        raise MemoryGuard(f"{stage}: free RAM {free:.2f} GB under {lo:g} GB (this process {priv:.2f} GB); stopped "
                          "before the PC pages")
    if priv > hi:
        raise MemoryGuard(f"{stage}: this process holds {priv:.2f} GB, over {hi:g} GB; stopped before the PC pages")
