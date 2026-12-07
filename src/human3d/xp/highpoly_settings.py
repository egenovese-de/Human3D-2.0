"""Serializable configuration shared by the desktop and isolated inference."""
from dataclasses import dataclass
import math
import os
from pathlib import Path

GRIDS = (128, 256, 512, 1024)


@dataclass(frozen=True)
class HighPolySettings:
    grid: int = 512
    coarse: int = 64
    tolerance: float = 0.05
    margin: float = 0.05
    isovalue: float = 0.5
    batch: int = 0
    threads: int = 0
    confidence: float = 0.60
    ambiguity_margin: float = 0.15
    mask_threshold: float = 0.5
    padding: float = 0.16
    detector_size: int = 1024
    subject_index: int | None = None
    crop: tuple[int, int, int, int] | None = None
    mask: str | None = None
    unmasked_fallback: bool = False
    repair_strength: float = 0.55
    anatomy_strength: float = 0.65
    photo_strength: float = 0.65
    photo_raster: int = 768
    normal_fov: float = 45
    photo_solver_tolerance: float = 1e-5
    photo_solver_iterations: int | None = None
    repair: bool = True
    repair_connectivity: bool = True
    repair_denoise: bool = True
    repair_self_intersections: bool = False
    deformation_sweeps: int = 8
    anatomy: bool = True
    refine: bool = True

    def __post_init__(self):
        integers = (self.grid, self.coarse, self.batch, self.threads, self.detector_size,
                    self.photo_raster, self.deformation_sweeps)
        if any(type(number) is not int for number in integers):
            raise ValueError("HighPoly grid, sampling counts and resource settings must be integers.")
        if self.subject_index is not None and type(self.subject_index) is not int:
            raise ValueError("HighPoly subject index must be an integer.")
        if self.photo_solver_iterations is not None and type(self.photo_solver_iterations) is not int:
            raise ValueError("HighPoly solver iterations must be an integer.")
        if self.grid not in GRIDS or not 1 <= self.coarse <= self.grid or self.coarse & (self.coarse - 1):
            raise ValueError("HighPoly requires a supported grid and a power-of-two coarse sampling count.")
        if self.batch < 0 or self.threads < 0 or self.detector_size < 32:
            raise ValueError("Invalid HighPoly batch, CPU thread count or detector size.")
        for value in (self.tolerance, self.margin, self.confidence, self.ambiguity_margin,
                      self.mask_threshold, self.repair_strength, self.anatomy_strength, self.photo_strength):
            if not math.isfinite(value) or not 0 <= value <= 1:
                raise ValueError("HighPoly probability and strength settings must lie between 0 and 1.")
        if not math.isfinite(self.isovalue) or not 0 < self.isovalue < 1:
            raise ValueError("Isovalue must lie inside the occupancy probability range (0, 1).")
        if not math.isfinite(self.padding) or self.padding < 0:
            raise ValueError("HighPoly crop padding must be finite and nonnegative.")
        if self.deformation_sweeps < 0:
            raise ValueError("HighPoly deformation_sweeps must be nonnegative.")
        if self.photo_raster < 8 or not 1 <= self.normal_fov < 180:
            raise ValueError("HighPoly photograph raster or normal-model field of view is invalid.")
        if not 0 < self.photo_solver_tolerance < 1:
            raise ValueError("HighPoly solver tolerance must lie strictly between 0 and 1.")
        if self.photo_solver_iterations is not None and self.photo_solver_iterations < 1:
            raise ValueError("The optional HighPoly solver iteration budget must be positive.")
        if self.subject_index is not None and self.subject_index < 0:
            raise ValueError("HighPoly subject index is zero-based.")
        if self.crop is not None:
            x0, y0, x1, y1 = self.crop
            if any(type(number) is not int for number in self.crop):
                raise ValueError("HighPoly crop coordinates must be integers.")
            if x1 <= x0 or y1 <= y0:
                raise ValueError("HighPoly crop requires positive width and height.")


def logical_cpus():
    try:
        return len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        return os.cpu_count() or 1


def available_ram():
    if os.name == "nt":
        import ctypes

        class Memory(ctypes.Structure):
            _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
                (name, ctypes.c_uint64) for name in
                ("total", "available", "page_total", "page_available", "virtual_total",
                 "virtual_available", "extended_available")
            ]

        memory = Memory()
        memory.length = ctypes.sizeof(memory)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(memory)):
            return min(memory.available, memory.page_available)
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None
