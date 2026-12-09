"""Project-local references to immutable, full-resolution HighPoly results."""
from hashlib import sha256
import json
import os
from pathlib import Path

import numpy as np

from ..reconstruction import write_json
from ..project_store import sync_directory


RAW = "Raw HighPoly reference"
INDEPENDENT = "Independent photographic surface"
REGISTERED = "Registered surface"
FINAL = "Final SuperMesh"
FULL = "Full body / target visible surface"


def subset(vertices, faces):
    """Retain exact coordinates, winding and connectivity, reindexing only."""
    used, remapped = np.unique(faces, return_inverse=True)
    return vertices[used], remapped.reshape(faces.shape)


def fingerprint(mesh):
    digest = sha256()
    for array in mesh:
        array = np.ascontiguousarray(array)
        digest.update(str((array.shape, array.dtype.str)).encode("ascii"))
        digest.update(memoryview(array).cast("B"))
    return digest.hexdigest()


class ArtifactCatalog:
    def __init__(self, directory, attempt, results=()):
        self.folder = Path(directory) / "postxp-artifacts"
        self.path = self.folder / (attempt + ".json")
        self.attempt = attempt
        self.entries = []
        self.meshes = {}
        by_id = {result.id: result for result in results}
        for path in self.folder.glob("*.json"):
            try:
                info = json.loads(path.read_text(encoding="utf-8"))
                if info["schema_version"] == 1:
                    for row in info["artifacts"]:
                        if row.get("mesh_key") and row["result"] in by_id:
                            self.meshes[row["mesh_key"]] = by_id[row["result"]]
            except (OSError, ValueError, KeyError, TypeError):
                continue

    def record(self, result, photo_digest, photo_name, region, stage, mesh=None, *, application_method=None):
        row = dict(result=result.id, photo_digest=photo_digest, photo_name=photo_name,
                   region=region, stage=stage)
        if application_method is not None:
            row["surface_application_method"] = application_method
        if mesh is not None and len(mesh[1]):
            row["mesh_key"] = fingerprint(mesh)
            self.meshes[row["mesh_key"]] = result
        if row not in self.entries:
            self.folder.mkdir(parents=True, exist_ok=True)
            self.entries.append(row)
            pending = self.path.with_suffix(".tmp")
            write_json(pending, dict(schema_version=1, attempt=self.attempt, artifacts=self.entries))
            os.replace(pending, self.path)
            sync_directory(self.folder)

    def find(self, mesh):
        return self.meshes.get(fingerprint(mesh)) if len(mesh[1]) else None

    def contains(self, result):
        return any(row["result"] == result.id for row in self.entries)


def entries_for(directory, results, anchor):
    """Metadata only: never load geometry while building selector choices."""
    by_id = {result.id: result for result in results}
    by_id[anchor.id] = anchor
    attempt = anchor.metadata.get("attempt")
    if not attempt:
        return []
    path = Path(directory) / "postxp-artifacts" / (attempt + ".json")
    rows = []
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        if info["schema_version"] == 1 and info["attempt"] == attempt:
            rows = [row for row in info["artifacts"] if row["result"] in by_id]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    # Older C results and any result published immediately before interruption.
    existing = {row["result"] for row in rows}
    group = [r for r in results if r.metadata.get("attempt") == attempt]
    if anchor.id not in {r.id for r in group}:
        group.append(anchor)
    references = {r.metadata.get("diagnostics", {}).get("reference_result") for r in group}
    references.update(r.metadata.get("parent") for r in group)
    references.update(r.metadata.get("diagnostics",{}).get("target_reference_result") for r in group)
    group.extend(r for r in results if r.id in references and r.metadata.get("stage") in ("Raw HighPoly","URP Native Geometry"))
    for result in group:
        if result.id in existing:
            continue
        info = result.metadata
        details = info.get("diagnostics", {})
        target = info["request"]["photos"]["photos"][0]
        stage = details.get("processing_stage")
        if not stage:
            if info.get("stage") == "Raw HighPoly":
                stage = RAW
            elif details.get("architecture") == "C":
                stage = FINAL if "SuperMesh" in info.get("stage", "") else REGISTERED
            else:
                stage = info.get("stage", "Geometry")
        rows.append(dict(result=result.id, photo_digest=details.get("source_photo_sha256", target["digest"]),
                         photo_name=details.get("source_photo", target["name"]),
                         region=FULL if details.get("region") == "Target visible surface"
                         else details.get("region", FULL), stage=stage))
        existing.add(result.id)
    return [(row, by_id[row["result"]]) for row in rows if row["result"] in by_id]
