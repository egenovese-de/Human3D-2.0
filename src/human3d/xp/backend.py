"""Provider contract and local CPU adapter for direct human reconstruction."""
from dataclasses import dataclass
from hashlib import file_digest
import json
from pathlib import Path
import subprocess
from time import monotonic
from typing import Protocol

from . import pifuhd

ASSETS = {
    "pifuhd.pt": (
        "https://dl.fbaipublicfiles.com/pifuhd/checkpoints/pifuhd.pt",
        pifuhd.PIFU_HASH, 1548375177,
    ),
    pifuhd.SEGMENTER: (
        "https://download.pytorch.org/models/" + pifuhd.SEGMENTER,
        pifuhd.SEGMENTER_HASH, 178090079,
    ),
}


class Cancelled(RuntimeError):
    """The attempt was cancelled before publication."""


def check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled("XP reconstruction cancelled.")


def sha(path, cancel=None):
    with path.open("rb") as stream:
        if cancel is None:
            return file_digest(stream, "sha256").hexdigest()
        from hashlib import sha256

        result = sha256()
        while block := stream.read(1024 * 1024):
            check_cancel(cancel)
            result.update(block)
        return result.hexdigest()


class Provider(Protocol):
    """Providers write native.obj and return provenance for a single prepared PNG."""

    label: str

    def availability(self) -> str | None: ...

    def reconstruct(self, job: Path, cancel, progress) -> dict: ...


@dataclass(frozen=True)
class LocalPIFuHD:
    root: Path
    label = "PIFuHD · Local CPU"

    @property
    def python(self):
        import os

        return self.root / ("python/Scripts/python.exe" if os.name == "nt" else "python/bin/python")

    def availability(self):
        try:
            if not self.python.is_file() or not (self.root / "pifuhd/lib/model/HGPIFuMRNet.py").is_file():
                return "Install the XP CPU runtime. See DOCS/M7_XP_SETUP.md."
            for name, (_, _, size) in ASSETS.items():
                if (self.root / name).stat().st_size != size:
                    return f"XP asset size mismatch: {name}. Rerun XP setup."
            if not (self.root / "ready.json").is_file():
                return "Complete XP setup and its inference check."
        except OSError:
            return "XP assets are missing. See DOCS/M7_XP_SETUP.md."
        return None

    def reconstruct(self, job, cancel, progress, *, require_receipt=True):
        if require_receipt and (issue := self.availability()):
            raise RuntimeError(issue)
        started = monotonic()
        progress("Verifying model weights")
        for name, (_, digest, _) in ASSETS.items():
            if sha(self.root / name, cancel) != digest:
                raise ValueError(f"XP model integrity failure: {name}. Rerun XP setup.")
        check_cancel(cancel)
        verifying_seconds = monotonic() - started
        command = [str(self.python), "-u", str(Path(pifuhd.__file__).resolve()), str(self.root), str(job)]
        deadline = None if (job / "highpoly.json").is_file() else monotonic() + 1800
        log = job / "worker.log"
        with log.open("wb") as spool, log.open("rb") as reader, subprocess.Popen(
            command, stdout=spool, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), cwd=job,
        ) as process:
            try:
                while process.poll() is None:
                    self._progress(reader, progress)
                    if cancel.wait(0.10):
                        raise Cancelled("XP reconstruction cancelled.")
                    if deadline is not None and monotonic() > deadline:
                        raise TimeoutError("XP inference exceeded 30 minutes.")
                self._progress(reader, progress)
                check_cancel(cancel)
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait()
        if process.returncode:
            error_file = job / "backend-error.txt"
            error = error_file.read_text(encoding="utf-8") if error_file.exists() else ""
            if not error:
                with log.open("rb") as stream:
                    stream.seek(max(0, log.stat().st_size - 4000))
                    error = stream.read().decode("utf-8", errors="replace")
            raise RuntimeError(f"PIFuHD exited with status {process.returncode}. {error.strip()}")
        result = json.loads((job / "backend.json").read_text(encoding="utf-8"))
        result["timings_seconds"] = {"Verifying model weights": verifying_seconds, **result["timings_seconds"]}
        return result

    @staticmethod
    def _progress(reader, notify):
        while line := reader.readline():
            if line.startswith(b"XP "):
                notify(line[3:].decode("utf-8", errors="replace").strip())
