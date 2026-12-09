"""Geometry Inspector dialog using the existing HighPoly viewport and worker model."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import json
from threading import Event

import numpy as np
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel,
                               QPlainTextEdit, QPushButton, QSplitter, QVBoxLayout)

from .geometry_inspector import inspect_artifact
from .highpoly_canvas import HighPolyCanvas
from .highpoly_mesh import mapped_mesh

MODES = {
    "Connected components": ("face_component", "category"),
    "Open boundaries": ("boundary", "event"),
    "Non-manifold geometry": ("nonmanifold", "event"),
    "Degenerate triangles": ("degenerate", "event"),
    "Duplicate faces": ("duplicate", "event"),
    "Inconsistent winding": ("winding", "event"),
    "Self-intersections": ("self_intersections", "event"),
    "Ambiguous contacts": ("ambiguous_contacts", "event"),
    "Triangle aspect ratio": ("aspect_ratio", "numeric"),
    "Local dihedral angle": ("face_dihedral", "numeric"),
    "Local curvature density": ("curvature_density", "numeric"),
    "Local roughness": ("face_roughness", "numeric"),
    "Edge stretching/compression": ("face_stretch", "numeric"),
    "Displacement magnitude": ("face_displacement", "numeric"),
    "Displacement gradient": ("face_gradient", "numeric"),
    "Triangle area change": ("area_ratio", "numeric"),
    "Curvature change": ("curvature_change", "numeric"),
    "Camera ray depth difference": ("face_ray_distance", "numeric"),
    "Observation ownership": ("observation_owner", "category"),
    "Anatomical domain (AGE)": ("anatomical_domain", "category"),
    "Inferred bone support (AGE)": ("face_anatomical_bone_support", "numeric"),
    "Inferred muscular support (AGE)": ("face_anatomical_muscle_support", "numeric"),
    "AGE longitudinal displacement": ("age_longitudinal", "numeric"),
    "AGE radial displacement": ("age_radial", "numeric"),
    "AGE tangential displacement": ("age_tangential", "numeric"),
    "Observed / inferred provenance": ("geometry_provenance", "category"),
    "New degenerate triangles vs reference": ("introduced_degenerate", "event"),
    "New winding inconsistencies vs reference": ("introduced_winding", "event"),
    "New boundary faces vs reference": ("introduced_boundary", "event"),
    "New duplicate faces vs reference": ("introduced_duplicate", "event"),
    "New non-manifold faces vs reference": ("introduced_nonmanifold", "event"),
    "New self-intersection faces vs reference": ("introduced_self_intersections", "event"),
    "Earliest observed degenerate stage": ("first_observed_degenerate", "category"),
    "Earliest observed winding stage": ("first_observed_winding", "category"),
}


def face_colors(values, kind):
    values = np.asarray(values)
    rgb = np.full((len(values),3), [117,132,142], np.uint8)
    if kind == "event":
        rgb[values.astype(bool)] = [238,70,53]
        return rgb, f"Red: {int(values.sum()):,} affected faces; gray: other faces"
    if kind == "category":
        valid = values >= 0
        key = values[valid].astype(np.uint64)
        rgb[valid] = np.column_stack((64 + (key*67+13)%192, 64+(key*113+83)%192,64+(key*151+29)%192))
        return rgb, "Discrete identity colors; gray = unassigned"
    finite = np.isfinite(values)
    if finite.any():
        lo, hi = np.percentile(values[finite], [0, 100])
        q = np.clip((values[finite]-lo)/(hi-lo),0,1) if hi > lo else np.zeros(finite.sum())
        rgb[finite] = np.column_stack((35+220*q, 105+85*(1-np.abs(2*q-1)), 235-200*q)).astype(np.uint8)
        return rgb, f"Blue {lo:.5g} → red {hi:.5g}; gray = unavailable. Display range only."
    return rgb, "No finite values available."


class GeometryInspectorDialog(QDialog):
    def __init__(self, parent, result, results, *, selected_stage=None):
        super().__init__(parent)
        self.setWindowTitle("Geometry Inspector — native detail")
        self.resize(1040, 720)
        self.result, self.results = result, results
        self.arrays = {}
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="geometry-inspector")
        self.future = None
        self.cancel = Event()
        self.closing = False
        self.message = ""
        self.ownership = ExitStack()
        self.canvas = None
        self.faces = self.vertices = None
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"Artifact {result.id[:12]} · {selected_stage or result.metadata['stage']} · full resolution"))
        self.reference = QComboBox()
        self.reference.addItem("No reference — individual mesh", None)
        for ref in results:
            if ref.id != result.id:
                self.reference.addItem(f"{ref.metadata['stage']} · {ref.id[:12]}", ref)
        layout.addWidget(self.reference)
        row = QHBoxLayout()
        self.intersections = QCheckBox("Include full-resolution self-intersections (expensive; both meshes if comparable)")
        row.addWidget(self.intersections)
        self.run_button = QPushButton("Analyze / reuse")
        self.run_button.clicked.connect(self.start_analysis)
        row.addWidget(self.run_button)
        self.cancel_button = QPushButton("Cancel analysis")
        self.cancel_button.setEnabled(False)
        self.cancel_button.clicked.connect(self.cancel_analysis)
        row.addWidget(self.cancel_button)
        layout.addLayout(row)
        self.status = QLabel("Select a reference if needed, then Analyze / reuse.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.mode = QComboBox()
        self.mode.addItem("Clay")
        self.mode.currentTextChanged.connect(self.update_mode)
        row.addWidget(self.mode)
        self.isolate = QCheckBox("Isolate affected faces")
        self.isolate.toggled.connect(self.update_mode)
        row.addWidget(self.isolate)
        orbit = QComboBox()
        orbit.addItems(("Front","Side","Rear","Three-quarter"))
        orbit.currentIndexChanged.connect(lambda i: self.canvas and self.canvas.reset_camera((0,90,180,45)[i]))
        row.addWidget(orbit)
        layout.addLayout(row)
        self.legend = QLabel("Native detail; no display proxy.")
        self.legend.setWordWrap(True)
        layout.addWidget(self.legend)
        self.split = QSplitter()
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.split.addWidget(self.report)
        layout.addWidget(self.split, 1)
        self.timer = QTimer(self)
        self.timer.setInterval(100)
        self.timer.timeout.connect(self.poll_analysis)
        # Native geometry is loaded on demand, after analysis in the worker.
        # Dialog stays usable while hash verification and computation run.

    def start_analysis(self):
        if self.future is not None:
            return
        self.cancel = Event()
        self.message = "Starting analysis"
        self.run_button.setEnabled(False)
        self.reference.setEnabled(False)
        self.intersections.setEnabled(False)
        self.cancel_button.setEnabled(True)
        self.future = self.pool.submit(inspect_artifact, self.result, self.reference.currentData(),
                                       self.results, self.cancel, self.set_progress,
                                       intersections=self.intersections.isChecked())
        self.timer.start()

    def set_progress(self, message):
        self.message = message

    def cancel_analysis(self):
        self.cancel.set()
        self.cancel_button.setEnabled(False)
        self.status.setText("Cancellation requested; preserving completed phases.")

    def poll_analysis(self):
        self.status.setText(self.message if not self.cancel.is_set() else "Cancelling; preserving completed phases.")
        if self.future is None or not self.future.done():
            return
        future, self.future = self.future, None
        self.timer.stop()
        try:
            arrays, summary, folder = future.result()
        except Exception as error:
            self.report.setPlainText(f"Analysis failed: {type(error).__name__}: {error}")
            self.status.setText("Analysis failed; existing geometry unchanged.")
        else:
            self.arrays = arrays
            self.report.setPlainText(json.dumps(summary, indent=2))
            self.status.setText(f"{summary.get('status','complete')} · persisted in {folder}")
            if arrays and not self.closing:
                self.load_canvas()
                self.mode.blockSignals(True)
                self.mode.clear()
                self.mode.addItem("Clay")
                self.mode.addItems([name for name,(key,_) in MODES.items() if key in arrays])
                self.mode.blockSignals(False)
                self.update_mode()
        self.run_button.setEnabled(True)
        self.reference.setEnabled(True)
        self.intersections.setEnabled(True)
        self.cancel_button.setEnabled(False)
        if self.closing:
            self.close()

    def load_canvas(self):
        if self.canvas is None:
            # Geometry mapping integrity is verified again before visualization.
            self.vertices,self.faces = self.ownership.enter_context(mapped_mesh(self.result))
            self.canvas = HighPolyCanvas(self.vertices,self.faces)
            self.split.insertWidget(0,self.canvas)
            self.split.setSizes([650,360])

    def update_mode(self, *_):
        if self.canvas is None:
            return
        selected = self.mode.currentText()
        valid = ~self.arrays.get("invalid_faces", np.zeros(len(self.faces),bool))
        rgb = None
        label = "Clay · full-resolution native geometry"
        if selected in MODES:
            key,kind = MODES[selected]
            values = self.arrays[key]
            rgb,label = face_colors(values,kind)
            if self.isolate.isChecked() and kind == "event":
                valid &= values.astype(bool)
        if not valid.all():
            faces = self.faces[valid]
            rgb = rgb[valid] if rgb is not None else None
        else:
            faces = self.faces
        self.canvas.replace_geometry(self.vertices,faces,ExitStack())
        self.canvas.set_diagnostic_colors(rgb)
        self.legend.setText(label + f" · {int(valid.sum()):,} displayed triangles")

    def reject(self):
        self.close()

    def closeEvent(self,event):
        if self.future is not None:
            self.closing = True
            self.cancel_analysis()
            event.ignore()
            return
        self.timer.stop()
        if self.canvas is not None:
            self.canvas.stop_render()
        self.ownership.close()
        self.pool.shutdown(wait=True)
        super().reject()
        event.accept()
