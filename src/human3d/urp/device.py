"""Device selection in the actual isolated model interpreter."""
from dataclasses import dataclass
import json
import os
from pathlib import Path
import subprocess
from time import monotonic

from ..xp.backend import ASSETS, Cancelled, LocalPIFuHD, check_cancel, sha


def choose_device(requested, cuda_available):
    if requested not in ("AUTO", "CPU", "GPU"):
        raise ValueError(f"Unknown URP device: {requested}")
    if requested == "GPU" and not cuda_available:
        raise RuntimeError("Explicit GPU requested, but CUDA is unavailable in the URP model interpreter.")
    return "cuda:0" if cuda_available and requested != "CPU" else "cpu"


def run_worker(command, cancel, progress, *, cwd=None, log=None):
    """Cancelable subprocess with no reconstruction deadline."""
    import tempfile
    if log is None:
        with tempfile.TemporaryDirectory() as folder:
            return run_worker(command, cancel, progress, cwd=cwd, log=Path(folder) / "worker.log")
    with log.open("wb") as spool, log.open("rb") as reader, subprocess.Popen(
            command, stdout=spool, stderr=subprocess.STDOUT, cwd=cwd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)) as process:
        try:
            while process.poll() is None:
                LocalPIFuHD._progress(reader, progress)
                if cancel.wait(.1):
                    raise Cancelled("URP model worker cancelled.")
            LocalPIFuHD._progress(reader, progress)
            check_cancel(cancel)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
    output = log.read_text(encoding="utf-8", errors="replace")
    if process.returncode:
        raise RuntimeError(f"URP worker exited with status {process.returncode}: {output[-8000:]}")
    return output


@dataclass(frozen=True)
class DeviceProvider:
    root: Path
    python: Path
    effective_device: str
    runtime: dict
    label = "URP PIFuHD"

    @property
    def worker(self):
        return Path(__file__).with_name("worker.py").resolve()

    @classmethod
    def resolve(cls, legacy, requested, cancel, progress):
        issue = legacy.availability()
        if issue:
            raise RuntimeError(issue)
        python = Path(os.environ.get("HUMAN3D_URP_PYTHON") or legacy.python).resolve()
        if not python.is_file():
            raise RuntimeError(f"URP model interpreter not found: {python}")
        worker = Path(__file__).with_name("worker.py").resolve()
        progress("Probing URP model interpreter")
        output = run_worker([str(python), "-u", str(worker), "--probe"], cancel, progress)
        lines = [line[11:] for line in output.splitlines() if line.startswith("URP_DEVICE ")]
        if len(lines) != 1:
            raise RuntimeError("URP model interpreter did not return a device probe.")
        runtime = json.loads(lines[0])
        effective = choose_device(requested, runtime["cuda_available"])
        progress(f"URP effective inference device: {effective}")
        return cls(legacy.root.resolve(), python, effective, runtime)

    def cache_identity(self):
        return {"device": self.effective_device, "runtime": self.runtime,
                "worker_sha256": sha(self.worker),
                "device_adapter_sha256": sha(Path(__file__)),
                "interpreter": str(self.python)}

    def reconstruct(self, job, cancel, progress):
        # The child process changes cwd to the job. Pass an absolute path so
        # relative project directories cannot be interpreted twice.
        job = Path(job).resolve()
        started = monotonic()
        progress("Verifying PIFuHD model weights")
        for name, (_, digest, _) in ASSETS.items():
            if sha(self.root / name, cancel) != digest:
                raise ValueError(f"URP model integrity failure: {name}")
        verify = monotonic() - started
        run_worker([str(self.python), "-u", str(self.worker), str(self.root),
                    str(job), self.effective_device], cancel, progress,
                   cwd=job, log=job / "worker.log")
        result = json.loads((job / "backend.json").read_text(encoding="utf-8"))
        if result.get("effective_device") != self.effective_device:
            raise RuntimeError("URP worker reported an unexpected inference device.")
        result["timings_seconds"]["Verifying model weights"] = verify
        return result
