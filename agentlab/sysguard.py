"""System guard: checks free RAM and GPU memory before loading a local model.

Tuned for a 16 GB RAM laptop with a 6 GB RTX 2060: local models share the
machine with Windows, the browser and your editor, so running out of memory
makes everything crawl (Windows starts paging to disk). The guard warns or asks
before that happens. Standard library only (ctypes on Windows, /proc on Linux).
"""

from __future__ import annotations

import ctypes
import platform
import shutil
import subprocess
from dataclasses import dataclass
from typing import Callable


@dataclass
class MemoryInfo:
    ram_free_gb: float | None
    ram_total_gb: float | None
    vram_free_gb: float | None
    vram_total_gb: float | None


def _ram_windows() -> tuple[float, float] | None:
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
    stat = MEMORYSTATUSEX()
    stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
        return None
    return stat.ullAvailPhys / 2**30, stat.ullTotalPhys / 2**30


def _ram_linux() -> tuple[float, float] | None:
    try:
        info = {}
        with open("/proc/meminfo", encoding="utf-8") as f:
            for line in f:
                key, val = line.split(":", 1)
                info[key] = int(val.split()[0]) / 2**20  # kB -> GB
        return info["MemAvailable"], info["MemTotal"]
    except (OSError, KeyError, ValueError):
        return None


def _vram_nvidia() -> tuple[float, float] | None:
    exe = shutil.which("nvidia-smi")
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--query-gpu=memory.free,memory.total", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout.strip().splitlines()[0]
        free_mb, total_mb = (float(x) for x in out.split(","))
        return free_mb / 1024, total_mb / 1024
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def memory_info() -> MemoryInfo:
    system = platform.system()
    ram = _ram_windows() if system == "Windows" else _ram_linux() if system == "Linux" else None
    vram = _vram_nvidia()
    return MemoryInfo(ram[0] if ram else None, ram[1] if ram else None,
                      vram[0] if vram else None, vram[1] if vram else None)


# Approximate memory a model needs at Q4 with an 8K context (weights + cache).
# Used only for warnings; Ollama spills to system RAM (slower) when VRAM is short.
MODEL_MEMORY_GB = {
    "qwen3:4b": 3.5, "qwen2.5-coder:3b": 2.7, "phi4-mini": 3.2, "llama3.2:3b": 2.8,
    "qwen3:8b": 6.0, "llama3.1:8b": 6.0, "qwen2.5:7b": 5.5,
}


def check_local_model(model: str, min_free_ram_gb: float, ask: Callable[[str], bool],
                      notify: Callable[[str], None]) -> bool:
    """Returns False if the user decides not to load the model."""
    need = MODEL_MEMORY_GB.get(model, 4.0)
    mem = memory_info()
    problems = []
    if mem.ram_free_gb is not None and mem.ram_free_gb < min_free_ram_gb:
        problems.append(f"only {mem.ram_free_gb:.1f} GB of RAM free (want {min_free_ram_gb:.0f}+). "
                        f"Close browsers, Spotify, WhatsApp, games")
    if mem.vram_free_gb is not None and mem.vram_free_gb < need:
        problems.append(f"GPU has {mem.vram_free_gb:.1f} GB free but {model} needs ~{need:.1f} GB, so part "
                        f"of it will run on the CPU (much slower). Close games or GPU apps, or use a smaller model")
    if mem.ram_free_gb is not None:
        notify(f"local model {model}: RAM free {mem.ram_free_gb:.1f}/{mem.ram_total_gb:.1f} GB"
               + (f", GPU free {mem.vram_free_gb:.1f}/{mem.vram_total_gb:.1f} GB" if mem.vram_free_gb is not None else ""))
    if not problems:
        return True
    return ask("Memory is tight: " + "; ".join(problems) + ".")


def wait_for_free_vram(need_gb: float, timeout: float = 45.0, poll: float = 2.0,
                       note: Callable[[str], None] | None = None) -> bool:
    """Wait for the driver to hand VRAM back after an unload.

    Unloading is a request, not an instant. Without this, the next model tries to load into
    memory the previous one has not released yet and fails with a confusing out-of-memory
    error. Returns True once `need_gb` is free, or if this machine reports no GPU.
    """
    import time as _time

    deadline = _time.monotonic() + timeout
    while True:
        free = memory_info().vram_free_gb
        if free is None or free >= need_gb:
            return True
        if _time.monotonic() >= deadline:
            if note:
                note(f"GPU still has only {free:.1f} GB free after {timeout:.0f}s; loading anyway")
            return False
        _time.sleep(poll)
