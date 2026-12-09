from __future__ import annotations

import ctypes
import os
import shutil
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator


class ResourceGovernor:
    """Portable, advisory host-pressure monitor with bounded workload hints."""

    def __init__(
        self,
        root: str | Path = ".",
        *,
        low_memory_bytes: int = 256 * 1024 * 1024,
        low_disk_bytes: int = 256 * 1024 * 1024,
        max_concurrency: int = 2,
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.low_memory_bytes = max(32 * 1024 * 1024, int(low_memory_bytes))
        self.low_disk_bytes = max(32 * 1024 * 1024, int(low_disk_bytes))
        self.max_concurrency = max(1, min(int(max_concurrency), 16))
        self._lock = threading.RLock()
        self._active: dict[str, int] = {}

    @staticmethod
    def _memory_bytes() -> tuple[int | None, int | None, str]:
        if os.name == "nt":
            try:
                class MEMORYSTATUSEX(ctypes.Structure):
                    _fields_ = [
                        ("dwLength", ctypes.c_ulong),
                        ("dwMemoryLoad", ctypes.c_ulong),
                        ("ullTotalPhys", ctypes.c_ulonglong),
                        ("ullAvailPhys", ctypes.c_ulonglong),
                        ("ullTotalPageFile", ctypes.c_ulonglong),
                        ("ullAvailPageFile", ctypes.c_ulonglong),
                        ("ullTotalVirtual", ctypes.c_ulonglong),
                        ("ullAvailVirtual", ctypes.c_ulonglong),
                        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                    ]
                status = MEMORYSTATUSEX()
                status.dwLength = ctypes.sizeof(status)
                if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                    return int(status.ullTotalPhys), int(status.ullAvailPhys), "windows_global_memory_status_ex"
            except (AttributeError, OSError, TypeError):
                pass
        if os.name == "posix":
            try:
                values: dict[str, int] = {}
                with open("/proc/meminfo", "r", encoding="ascii") as stream:
                    for line in stream:
                        key, _, value = line.partition(":")
                        if key in {"MemTotal", "MemAvailable", "MemFree"}:
                            number = value.strip().split()[0]
                            values[key] = int(number) * 1024
                total = values.get("MemTotal")
                available = values.get("MemAvailable", values.get("MemFree"))
                if total is not None and available is not None:
                    return total, available, "proc_meminfo"
            except (OSError, ValueError, IndexError):
                pass
            try:
                page_size = os.sysconf("SC_PAGE_SIZE")
                total = int(os.sysconf("SC_PHYS_PAGES") * page_size)
                available = int(os.sysconf("SC_AVPHYS_PAGES") * page_size)
                return total, available, "sysconf"
            except (AttributeError, OSError, ValueError):
                pass
        return None, None, "unavailable"

    @staticmethod
    def _cpu_load() -> dict[str, Any]:
        load = None
        source = "unavailable"
        try:
            values = os.getloadavg()
            load = [round(float(value), 3) for value in values]
            source = "os_getloadavg"
        except (AttributeError, OSError, NotImplementedError):
            try:
                with open("/proc/loadavg", "r", encoding="ascii") as stream:
                    load = [round(float(value), 3) for value in stream.read().split()[:3]]
                    source = "proc_loadavg"
            except (OSError, ValueError):
                pass
        cpu_percent = None
        if os.name == "nt":
            try:
                class FILETIME(ctypes.Structure):
                    _fields_ = [("dwLowDateTime", ctypes.c_ulong), ("dwHighDateTime", ctypes.c_ulong)]
                def ticks(value):
                    return (int(value.dwHighDateTime) << 32) | int(value.dwLowDateTime)
                idle_a, kernel_a, user_a = FILETIME(), FILETIME(), FILETIME()
                idle_b, kernel_b, user_b = FILETIME(), FILETIME(), FILETIME()
                api = ctypes.windll.kernel32
                if api.GetSystemTimes(ctypes.byref(idle_a), ctypes.byref(kernel_a), ctypes.byref(user_a)):
                    time.sleep(0.05)
                    if api.GetSystemTimes(ctypes.byref(idle_b), ctypes.byref(kernel_b), ctypes.byref(user_b)):
                        idle_delta = ticks(idle_b) - ticks(idle_a)
                        total_delta = (
                            ticks(kernel_b) - ticks(kernel_a)
                            + ticks(user_b) - ticks(user_a)
                        )
                        if total_delta > 0:
                            cpu_percent = round(
                                max(0.0, min(100.0, 100.0 * (1.0 - idle_delta / total_delta))), 2
                            )
            except (AttributeError, OSError, TypeError, ValueError):
                pass
        return {"load_average": load, "cpu_percent": cpu_percent, "source": source}

    def snapshot(self) -> dict[str, Any]:
        total, available, memory_source = self._memory_bytes()
        try:
            disk = shutil.disk_usage(self.root)
            disk_data = {
                "total_bytes": int(disk.total),
                "used_bytes": int(disk.used),
                "free_bytes": int(disk.free),
            }
        except OSError:
            disk_data = {"total_bytes": None, "used_bytes": None, "free_bytes": None}
        with self._lock:
            active = sum(self._active.values())
            workloads = dict(sorted(self._active.items()))
        cpu_count = os.cpu_count() or 1
        cpu = self._cpu_load()
        return {
            "schema": "pika.resource_governor.snapshot.v1",
            "captured_at": time.time(),
            "cpu_count": cpu_count,
            "cpu_load": cpu,
            "ram_total_bytes": total,
            "ram_available_bytes": available,
            "memory_probe": memory_source,
            "disk": disk_data,
            "disk_free_bytes": disk_data["free_bytes"],
            "active_workload_count": active,
            "active_workloads": workloads,
        }

    def can_run(self, workload: str) -> tuple[bool, str]:
        if not isinstance(workload, str) or not workload.strip():
            return False, "workload_name_required"
        state = self.snapshot()
        if state["disk"]["free_bytes"] is not None and state["disk"]["free_bytes"] < self.low_disk_bytes:
            return False, "low_disk_space"
        if state["ram_available_bytes"] is not None and state["ram_available_bytes"] < self.low_memory_bytes:
            return False, "low_available_memory"
        if state["active_workload_count"] >= self.max_concurrency:
            return False, "workload_concurrency_limit"
        loads = state["cpu_load"].get("load_average")
        if loads and loads[0] > max(2.0, state["cpu_count"] * 1.5):
            return False, "high_cpu_load"
        cpu_percent = state["cpu_load"].get("cpu_percent")
        if isinstance(cpu_percent, (int, float)) and cpu_percent >= 95:
            return False, "high_cpu_load"
        return True, "resources_available"

    def throttle(self, workload: str) -> dict[str, Any]:
        allowed, reason = self.can_run(workload)
        state = self.snapshot()
        pressured = not allowed or (
            state["ram_available_bytes"] is not None
            and state["ram_available_bytes"] < self.low_memory_bytes * 2
        ) or (
            state["disk"]["free_bytes"] is not None
            and state["disk"]["free_bytes"] < self.low_disk_bytes * 2
        )
        return {
            "workload": workload,
            "allowed": allowed,
            "reason": reason,
            "under_pressure": pressured,
            "batch_size": 1 if pressured else min(32, max(2, state["cpu_count"] * 2)),
            "concurrency": 1 if pressured else min(self.max_concurrency, state["cpu_count"]),
            "delay_seconds": 1.0 if pressured else 0.0,
            "policy": "ADVISORY_BOUNDED_NO_AUTOMATIC_PROCESS_KILL",
        }

    @contextmanager
    def workload(self, name: str) -> Iterator[None]:
        with self._lock:
            self._active[name] = self._active.get(name, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                remaining = self._active.get(name, 1) - 1
                if remaining > 0:
                    self._active[name] = remaining
                else:
                    self._active.pop(name, None)
