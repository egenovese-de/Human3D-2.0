"""PIFuHD inference entry point for the isolated XP Python environment."""

import argparse
import json
import os
from pathlib import Path
import platform
import sys
from traceback import format_exc
from time import perf_counter

import numpy as np
from PIL import Image

COMMIT = "e47c4d918aaedd5f5608192b130bda150b1fb0ab"
SEGMENTER = "maskrcnn_resnet50_fpn_coco-bf2d0c1e.pth"
SEGMENTER_HASH = "bf2d0c1efbc936eeee2bc95a48e80ebc86b891f61b0106485937fc29f9315fc0"
PIFU_HASH = "891637c65f122c7efe212ebba7ae4581f86d75c92fdd5894096fe32f562175e9"
GRID = 128
SEED = 24


def status(message):
    print("XP " + message, flush=True)


def timed(metrics, stage, operation, *args, **kwargs):
    status(stage)
    start = perf_counter()
    result = operation(*args, **kwargs)
    metrics[stage] = perf_counter() - start
    return result


class Model:
    def __init__(self, assets, settings=None):
        import torch
        import torchvision
        from torchvision.models.detection import maskrcnn_resnet50_fpn

        self.torch = torch
        self.torch_version = str(torch.__version__)
        self.torchvision_version = str(torchvision.__version__)
        torch.set_num_threads((settings.threads or torch.get_num_threads()) if settings else min(6, os.cpu_count() or 1))
        torch.manual_seed(SEED)
        self.segmenter = maskrcnn_resnet50_fpn(weights=None, weights_backbone=None,
                                               min_size=640, max_size=1024)
        self.segmenter.load_state_dict(torch.load(assets / SEGMENTER, map_location="cpu", weights_only=True))
        self.segmenter.eval()
        sys.path.insert(0, str(assets / "pifuhd"))
        from lib.model import HGPIFuNetwNML, HGPIFuMRNet

        with torch.serialization.safe_globals([argparse.Namespace]):
            checkpoint = torch.load(assets / "pifuhd.pt", map_location="cpu", weights_only=True)
        self.net = HGPIFuMRNet(checkpoint["opt"], HGPIFuNetwNML(checkpoint["opt_netG"]))
        self.net.load_state_dict(checkpoint["model_state_dict"], assign=True)
        self.net.eval()

    def isolate(self, image):
        torch = self.torch
        detector_frame = image.copy()
        detector_frame.thumbnail((1024, 1024), Image.Resampling.LANCZOS)
        tensor = torch.from_numpy(np.array(detector_frame)).permute(2, 0, 1).float() / 255
        prediction = self.segmenter([tensor])[0]
        people = (prediction["labels"] == 1) & (prediction["scores"] >= 0.60)
        indices = torch.where(people)[0].tolist()
        if len(indices) != 1:
            raise ValueError(f"Expected one confidently detected person, found {len(indices)}. "
                             "Use a target photograph with the intended subject isolated.")
        index = indices[0]
        mask = Image.fromarray((prediction["masks"][index, 0].numpy() * 255).astype(np.uint8))
        mask = mask.resize(image.size, Image.Resampling.BILINEAR)
        box = mask.point(lambda value: 255 if value >= 128 else 0).getbbox()
        if box is None:
            raise ValueError("The person mask is empty.")
        left, top, right, bottom = box
        side = max(32, int(np.ceil(max(right - left, bottom - top) * 1.16)))
        x = (left + right - side) // 2
        y = (top + bottom - side) // 2
        square = (x, y, x + side, y + side)
        rgb = Image.new("RGB", image.size, (127, 127, 127))
        rgb.paste(image, mask=mask)
        crop = Image.new("RGB", (side, side), (127, 127, 127))
        clipped = (max(0, x), max(0, y), min(image.width, x + side), min(image.height, y + side))
        crop.paste(rgb.crop(clipped), (clipped[0] - x, clipped[1] - y))
        return crop, {
            "detector_frame_wh": list(detector_frame.size), "subject_xyxy": list(box),
            "crop_xyxy": list(square), "source_wh": list(image.size),
            "mask_threshold": 0.5, "person_score_threshold": 0.60,
            "person_score": float(prediction["scores"][index]),
            "padding": "RGB 127", "resampling": "bilinear",
            "model_sizes": [512, 1024], "projection": "orthographic, crop-relative",
        }

    def features(self, crop):
        def tensor(size):
            pixels = np.array(crop.resize((size, size), Image.Resampling.BILINEAR))
            return self.torch.from_numpy(pixels).permute(2, 0, 1).float()[None] / 127.5 - 1

        self.net.filter_global(tensor(512))
        self.net.filter_local(tensor(1024)[:, None])

    def volume(self):
        from lib.sdf import create_grid, eval_grid_octree

        calib = self.torch.eye(4)[None]
        calib[0, 1, 1] = -1
        coords, grid_to_world = create_grid(GRID, GRID, GRID)
        coords[1] *= -1

        def query(points):
            samples = self.torch.from_numpy(np.ascontiguousarray(points)).float()[None]
            self.net.query(samples, calib)
            return self.net.get_preds()[0][0].numpy()

        field = eval_grid_octree(coords, query, num_samples=8192)
        return field, calib[0].numpy() @ grid_to_world

    @staticmethod
    def extract(field, transform, level=0.5):
        from skimage.measure import marching_cubes

        vertices, faces, _, _ = marching_cubes(field, level=level)
        vertices = vertices @ transform[:3, :3].T + transform[:3, 3]
        # Matches the native exporter: reflection correction, then OBJ winding.
        if np.linalg.det(transform[:3, :3]) < 0:
            faces = faces[:, ::-1]
        return vertices, faces[:, [0, 2, 1]]

    def run(self, path, output):
        timings = {}
        with Image.open(path) as source, self.torch.inference_mode():
            crop, parameters = timed(timings, "Isolating subject", self.isolate, source.convert("RGB"))
            timed(timings, "Encoding image", self.features, crop)
            field, transform = timed(timings, "Reconstructing volume", self.volume)
            vertices, faces = timed(timings, "Extracting mesh", self.extract, field, transform)
        with (output / "native.obj").open("w", encoding="ascii", newline="\n") as obj:
            np.savetxt(obj, vertices, fmt="v %.9g %.9g %.9g")
            np.savetxt(obj, faces + 1, fmt="f %d %d %d")
        return {
            "backend": "PIFuHD", "model_revision": COMMIT, "execution_mode": "local CPU",
            "weights": {"pifuhd.pt": PIFU_HASH, SEGMENTER: SEGMENTER_HASH},
            "subject_isolation": parameters, "seed": SEED, "grid_resolution": GRID, "iso_level": 0.5,
            "environment": {"platform": platform.platform(), "python": platform.python_version(),
                            "torch": self.torch_version, "torchvision": self.torchvision_version,
                            "threads": self.torch.get_num_threads()},
            "timings_seconds": timings, "appearance": "geometry only",
            "native_axes": "+X image right, +Y image up, +Z toward camera", "metric_scale": "unknown",
        }


def peak_rss():
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Counters(ctypes.Structure):
            _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + [
                (name, ctypes.c_size_t) for name in (
                    "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage", "QuotaPagedPoolUsage",
                    "QuotaPeakNonPagedPoolUsage", "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
                )
            ]

        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        get_process = ctypes.windll.kernel32.GetCurrentProcess
        get_process.argtypes = []
        get_process.restype = wintypes.HANDLE
        get_metrics = ctypes.windll.psapi.GetProcessMemoryInfo
        get_metrics.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
        get_metrics.restype = wintypes.BOOL
        if get_metrics(get_process(), ctypes.byref(counters), counters.cb):
            return counters.PeakWorkingSetSize
        return None

    import resource
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak if sys.platform == "darwin" else peak * 1024


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("jobs", nargs="+", type=Path, help="Directories containing input.png")
    args = parser.parse_args()
    timings = {}
    highpoly = args.jobs[0] / "highpoly.json"
    if highpoly.is_file():
        output = args.jobs[0]
        try:
            from highpoly_inference import run
            from human3d.xp.highpoly_settings import HighPolySettings

            settings = HighPolySettings(**json.loads(highpoly.read_text(encoding="utf-8")))
            model = timed(timings, "Initializing models", Model, args.assets.resolve(), settings)
            provenance = run(model, output / "input.png", output, settings, timed, status)
        except Exception as error:
            (output / "backend-error.txt").write_text(
                f"{type(error).__name__}: {error}\n{format_exc()}", encoding="utf-8")
            return 1
        provenance.update(backend="PIFuHD", model_revision=COMMIT, execution_mode="local CPU",
                          weights={"pifuhd.pt": PIFU_HASH, SEGMENTER: SEGMENTER_HASH},
                          process_peak_rss_bytes=peak_rss(), seed=SEED,
                          environment={"platform": platform.platform(), "python": platform.python_version(),
                                       "torch": model.torch_version, "torchvision": model.torchvision_version,
                                       "threads": model.torch.get_num_threads()})
        provenance["timings_seconds"].update(timings)
        (output / "backend.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
        return 0
    model = timed(timings, "Initializing models", Model, args.assets.resolve())
    failed = False
    for index, output in enumerate(args.jobs):
        try:
            provenance = model.run(output / "input.png", output)
            provenance["timings_seconds"].update(timings if index == 0 else {"Initializing models": 0.0})
            provenance["process_peak_rss_bytes"] = peak_rss()
            provenance["model_already_initialized"] = index > 0
            (output / "backend.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
        except (ValueError, RuntimeError) as error:
            (output / "backend-error.txt").write_text(str(error), encoding="utf-8")
            failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
