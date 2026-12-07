"""Install and verify the external, noncommercial XP CPU runtime."""
import argparse
from hashlib import sha256
import json
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from urllib.request import urlopen
import venv
from zipfile import ZipFile

from PIL import Image

from human3d.xp.backend import ASSETS, LocalPIFuHD, sha
from human3d.xp.highpoly_predict import METRIC_FILE, METRIC_REV, METRIC_SHA, NORMAL_REV, NORMAL_SHA, NORMAL_SOURCE_HASHES
from human3d.xp.mesh import inspect, read_native
from human3d.xp.pifuhd import COMMIT

ROOT = Path(__file__).resolve().parents[1]
ARCHIVE = (f"https://codeload.github.com/facebookresearch/pifuhd/zip/{COMMIT}",
           "69d65556306e21c781b4f4c447b88ea602735758fda79af9241f2ae7cb9e2357", 396954)
FIXTURE = (
    "https://raw.githubusercontent.com/egenovese-de/Human3D-2.0/"
    "115cb647b63f0ff289caa221b897780a5d521920/lab/fixtures/x-vlm/front.jpg",
    "ca0d99704731c0ec704887c3c109d3291e1940ba159788e2e78757f551149aa5", 44930,
)
CPU_REQUIREMENTS = ("torch==2.7.1", "torchvision==0.22.1")
IMAGE_REQUIREMENTS = (
    "numpy==2.3.5", "scipy==1.17.0", "pillow==13.0.0", "scikit-image==0.26.0",
    "opencv-python-headless==5.1.0.95",
)


NORMAL_REQUIREMENTS = ("geffnet==1.0.2", "onnxruntime==1.22.1")
NORMAL_ASSETS = {
    "g5-dsine.pt": ("https://huggingface.co/camenduru/DSINE/resolve/"
                   "eb7c7991e19351cef4ead99811fc1117595b6bff/dsine.pt", NORMAL_SHA, 291298581),
    METRIC_FILE: (f"https://huggingface.co/onnx-community/metric3d-vit-small/resolve/{METRIC_REV}/onnx/model.onnx",
                  METRIC_SHA, 150739433),
}
DSINE_FILES = {
    "LICENSE": (11713, "ec5c61024c3ce6fc3cb3e4b66592971921a679941150846dc9cd60154bff9844"),
    "models/dsine/v02.py": (12046, NORMAL_SOURCE_HASHES["models/dsine/v02.py"]),
    "models/dsine/submodules.py": (2568, NORMAL_SOURCE_HASHES["models/dsine/submodules.py"]),
    "models/conv_encoder_decoder/__init__.py": (2367, NORMAL_SOURCE_HASHES["models/conv_encoder_decoder/__init__.py"]),
    "models/conv_encoder_decoder/submodules.py": (8160, NORMAL_SOURCE_HASHES["models/conv_encoder_decoder/submodules.py"]),
    "utils/rotation.py": (7334, NORMAL_SOURCE_HASHES["utils/rotation.py"]),
}


def download(destination, asset):
    url, digest, size = asset
    if destination.is_file() and destination.stat().st_size == size and sha(destination) == digest:
        return
    print(f"Downloading {destination.name} ({size:,} bytes)", flush=True)
    with TemporaryDirectory(dir=destination.parent) as temp:
        candidate = Path(temp) / destination.name
        checksum = sha256()
        total = 0
        with urlopen(url, timeout=90) as response, candidate.open("wb") as stream:
            while block := response.read(1024 * 1024):
                total += len(block)
                if total > size:
                    raise ValueError(f"Oversize asset: {destination.name}")
                checksum.update(block)
                stream.write(block)
        if total != size or checksum.hexdigest() != digest:
            raise ValueError(f"Hash or size mismatch: {destination.name}")
        candidate.replace(destination)


def install_source(root):
    archive = root / "pifuhd-source.zip"
    download(archive, ARCHIVE)
    with ZipFile(archive) as source, TemporaryDirectory(dir=root) as temp:
        target = Path(temp) / "pifuhd"
        target.mkdir()
        for member in source.infolist():
            parts = PurePosixPath(member.filename).parts
            if len(parts) < 2 or parts[0] != f"pifuhd-{COMMIT}" or ".." in parts:
                continue
            if member.is_dir() or not (parts[1] == "lib" and member.filename.endswith(".py")
                                         or parts[1] == "LICENSE"):
                continue
            path = target.joinpath(*parts[1:])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(source.read(member))
        installed = root / "pifuhd"
        if installed.exists():
            shutil.rmtree(installed)
        target.replace(installed)


def smoke_fixture(root):
    sheet = root / "smoke-sheet.jpg"
    download(sheet, FIXTURE)
    target = root / "smoke-target.png"
    with Image.open(sheet) as frame:
        frame.crop((694, 2, 920, 442)).convert("RGB").save(target)
    return target


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", type=Path, default=ROOT / "local-data/xp")
    parser.add_argument("--accept-noncommercial", action="store_true",
                        help="Confirm PIFuHD terms and, if selected, the optional DSINE terms.")
    parser.add_argument("--with-optional-normals", action="store_true",
                        help="Also install DSINE under its upstream terms and Metric3D V2.")
    args = parser.parse_args()
    if not args.accept_noncommercial:
        parser.error("Read DOCS/M7_XP_SETUP.md and pass --accept-noncommercial after reviewing the upstream terms.")
    root = args.home.resolve()
    root.mkdir(parents=True, exist_ok=True)
    receipt = root / "ready.json"
    receipt.unlink(missing_ok=True)
    backend = LocalPIFuHD(root)
    if not backend.python.is_file():
        venv.EnvBuilder(with_pip=True).create(root / "python")
    pip = [str(backend.python), "-m", "pip", "install", "--no-cache-dir", "--only-binary=:all:"]
    subprocess.run([*pip, "--index-url", "https://download.pytorch.org/whl/cpu", *CPU_REQUIREMENTS], check=True)
    subprocess.run([*pip, *IMAGE_REQUIREMENTS], check=True)
    install_source(root)
    for name, asset in ASSETS.items():
        download(root / name, asset)
    if args.with_optional_normals:
        subprocess.run([*pip, *NORMAL_REQUIREMENTS], check=True)
        for name, asset in NORMAL_ASSETS.items():
            download(root / name, asset)
        for name, (size, digest) in DSINE_FILES.items():
            path = root / "dsine" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            download(path, (f"https://raw.githubusercontent.com/baegwangbin/DSINE/{NORMAL_REV}/{name}", digest, size))
    fixture = smoke_fixture(root)
    with TemporaryDirectory() as temp:
        job = Path(temp)
        shutil.copyfile(fixture, job / "input.png")
        provenance = backend.reconstruct(job, Event(), print, require_receipt=False)
        _, _, _, mesh = inspect(*read_native(job / "native.obj"))
    candidate = receipt.with_suffix(".tmp")
    candidate.write_text(json.dumps({"mesh": mesh, "backend": provenance}, indent=2), encoding="utf-8")
    candidate.replace(receipt)
    print(f"XP verified: {mesh['vertices']:,} vertices, {mesh['faces']:,} triangles.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
