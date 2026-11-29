"""Desktop readiness, result identity and low-frequency resource observations."""
from dataclasses import asdict
from enum import Enum
from hashlib import sha256
from importlib import import_module
import json
import os
from pathlib import Path
from tempfile import TemporaryFile
from time import monotonic, process_time


class State(str, Enum):
    INITIALIZING = "Initializing"
    SETUP_REQUIRED = "Setup required"
    READY = "Ready"
    PROCESSING = "Processing"
    CANCELLING = "Cancelling"
    COMPLETED = "Completed"
    WARNINGS = "Completed with warnings"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


def inspect_runtime(assets, root):
    """Use existing pinned manifests; never download or mutate anatomical assets."""
    from .asset_preflight import verify_assets
    issues = {"m6": [], "geometry": []}
    common = issues["m6"]
    for name in ("numpy", "scipy", "PIL", "PySide6.QtCore", "mediapipe", "cv2", "pxr.Usd", "pxr.UsdSkel"):
        try:
            import_module(name)
        except Exception as error:
            common.append(f"{name}: {error}")
    try:
        report = verify_assets(assets / "pose.task", assets / "makehuman")
        common.extend(f"{row['asset']}: {row['status']}" for row in report["assets"] if row["status"] != "PASS")
    except Exception as error:
        common.append(f"Asset verification: {error}")
    try:
        manifest = root / "DOCS" / "manifests"
        archive = json.loads((manifest / "m7-g1-archive.json").read_text(encoding="utf-8"))
        raw = (assets / "native-registry.json").read_bytes()
        if sha256(raw).hexdigest() != archive["registry_sha256"]:
            raise ValueError("Native registry hash mismatch")
        doc = json.loads(raw)
        if doc["upstream"] != archive["revision"] or doc["schema_version"] != 1:
            raise ValueError("Native registry identity mismatch")
        for name, digest, size in doc["files"]:
            path = assets / "native" / name
            try:
                data = path.read_bytes()
                if len(data) != size or sha256(data).hexdigest() != digest:
                    raise ValueError("integrity mismatch")
            except (OSError, ValueError) as error:
                issues["geometry"].append(f"{name}: {error}")
    except (OSError, ValueError, KeyError) as error:
        issues["geometry"].append(f"Native assets: {error}")
    issues["geometry"] = common + issues["geometry"]
    return issues


def writable_project(directory):
    try:
        with TemporaryFile(dir=directory):
            pass
        return True
    except OSError:
        return False


def result_matches(result, project, engine, garment, calibration):
    request = result.metadata["request"]
    expected = json.loads(json.dumps(asdict(project.photos)))
    actual = json.loads(json.dumps(request["photos"]))
    if request["project_id"] != project.id or actual != expected or request["engine"] != engine or request["garment"] != garment:
        return False
    if engine == "geometry":
        try:
            digest = sha256(Path(calibration).read_bytes()).hexdigest() if calibration else None
        except OSError:
            return False
        recorded = result.metadata["diagnostics"]["metrics"].get("calibration_sha256")
        if digest != recorded:
            return False
    return result.metadata["status"] == "complete"


class ResourceSampler:
    def __init__(self):
        self.wall, self.cpu = monotonic(), process_time()

    def sample(self):
        now, cpu = monotonic(), process_time()
        usage = max(0, (cpu - self.cpu) / max(now - self.wall, .001) * 100)
        self.wall, self.cpu = now, cpu
        rss = available = None
        try:
            if os.name == "nt":
                import ctypes as c
                from ctypes import wintypes as w

                class Memory(c.Structure):
                    _fields_ = [("cb", w.DWORD), ("faults", w.DWORD)] + [
                        (name, c.c_size_t) for name in ("peak", "working", "quota_peak", "quota", "nonpaged_peak", "nonpaged", "pagefile", "pagefile_peak")]
                class SystemMemory(c.Structure):
                    _fields_ = [("length", w.DWORD), ("load", w.DWORD)] + [
                        (name, c.c_ulonglong) for name in ("total", "available", "page_total", "page_available", "virtual_total", "virtual_available", "extended")]
                memory, system = Memory(), SystemMemory()
                memory.cb, system.length = c.sizeof(memory), c.sizeof(system)
                kernel = c.windll.kernel32
                kernel.GetCurrentProcess.restype = w.HANDLE
                process = kernel.GetCurrentProcess()
                get_memory = c.windll.psapi.GetProcessMemoryInfo
                get_memory.argtypes = [w.HANDLE, c.POINTER(Memory), w.DWORD]
                if get_memory(process, c.byref(memory), memory.cb):
                    rss = memory.working
                if kernel.GlobalMemoryStatusEx(c.byref(system)):
                    available = system.available
            elif Path("/proc/self/status").exists():
                for line in Path("/proc/self/status").read_text().splitlines():
                    if line.startswith("VmRSS:"):
                        rss = int(line.split()[1]) * 1024
                for line in Path("/proc/meminfo").read_text().splitlines():
                    if line.startswith("MemAvailable:"):
                        available = int(line.split()[1]) * 1024
        except (OSError, ValueError, AttributeError):
            pass
        return usage, rss, available



def explain_failure(kind, message):
    """Do not infer a cause from timing or silently expose only a raw exception."""
    lower = message.lower()
    safe = " Previous validated results are preserved."
    if kind == "Cancelled":
        return "Cancelled at a safe checkpoint." + safe + " Generate 3D can be retried."
    if kind == "StaleRequest":
        return "Inputs changed during reconstruction." + safe + " Generate 3D again with the current target."
    if "missing or invalid assets" in lower or "integrity failure" in lower or "restore missing" in lower:
        return "Required anatomical or pose resources failed verification." + safe + " Run Setup / Repair."
    if "no usable mask" in lower or "no admissible registration" in lower:
        return "Photographs did not provide usable anatomical or camera evidence." + safe + " Add a clear full-body photo or try Engine A."
    return "Reconstruction failed." + safe + " See Diagnostics & Settings for the cause; retry after addressing it."



def processing_activity(silence, checkpoint_age, process_cpu, cancelling=False):
    """Pure conservative classification: elapsed time alone is not a deadlock."""
    if cancelling:
        return "Waiting for a safe checkpoint; the current operation may not be interruptible."
    if silence >= 180 and checkpoint_age >= 180 and process_cpu is not None and process_cpu < 1:
        return "Possible stall: no recent checkpoint and low process CPU; subprocess activity is unmeasured. Not confirmed."
    if silence >= 30 and checkpoint_age < 10:
        return "Long-running stage; worker checkpoints remain active."
    if silence >= 30:
        return "Long-running stage; measurable progress temporarily unavailable. Not a confirmed stall."
    return "Processing active."
