"""Render HighPoly inspection snapshots with a Qt-free CPU worker."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from math import ceil, cos, radians, sin
from time import perf_counter
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw
from PySide6.QtCore import QTimer
from PySide6.QtGui import QColor, QImage, QPainter

from ..body_preview import MeshCanvas

_render_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="highpoly-viewport")


def draw_snapshot(state, width, height, scale):
    """Use only owned raster data and numerical camera state off the GUI thread.

    Preserve the HighPoly orthographic camera, depth ordering and clay colors.
    No Qt objects (including QImage, QColor or QPainter) are created or used
    by the worker. Qt conversion and widget painting happen in present().
    """
    started = perf_counter()
    image = Image.new("RGB", (max(1, ceil(width * scale)), max(1, ceil(height * scale))), "#18222c")
    if state.stop.is_set() or not len(state.faces):
        return image, perf_counter() - started
    vertices, faces = state.points, state.faces
    angle, tilt = radians(state.angle), radians(state.elevation)
    horizontal = vertices[:, 0] * cos(angle) + vertices[:, 2] * sin(angle)
    depth = -vertices[:, 0] * sin(angle) + vertices[:, 2] * cos(angle)
    projected = np.stack((horizontal, vertices[:, 1] * cos(tilt) - depth * sin(tilt),
                          vertices[:, 1] * sin(tilt) + depth * cos(tilt)), axis=1)
    visible = projected[faces.ravel(), :2]
    low, high = visible.min(axis=0), visible.max(axis=0)
    ratio = .88 * state.zoom * min(width / max(high[0] - low[0], .001),
                                    height / max(high[1] - low[1], .001))
    center = (low + high) / 2
    polygons = projected[faces]
    coords = (polygons[:, :, :2] - center) * ratio
    coords[:, :, 0] += width / 2 + state.pan[0]
    coords[:, :, 1] = height / 2 - coords[:, :, 1] + state.pan[1]
    coords *= scale
    draw = ImageDraw.Draw(image)
    if faces.shape[1] == 2:
        for index, edge in enumerate(coords):
            if index % 2048 == 0 and state.stop.is_set():
                break
            draw.line([tuple(map(float, xy)) for xy in edge], fill="#9fe4f1", width=max(1, round(scale)))
        return image, perf_counter() - started
    normals = np.cross(polygons[:, 1] - polygons[:, 0], polygons[:, 2] - polygons[:, 0])
    shading = .55 + .45 * np.abs(normals[:, 2]) / np.maximum(np.linalg.norm(normals, axis=1), 1e-9)
    order = np.argsort(polygons[:, :, 2].mean(axis=1), kind="stable")
    wireframe = state.mode == "Wireframe"
    for progress, index in enumerate(order):
        if progress % 2048 == 0 and state.stop.is_set():
            break
        corners = [tuple(map(float, xy)) for xy in coords[index]]
        if wireframe:
            draw.line(corners + [corners[0]], fill="#647685", width=max(1, round(scale)))
        else:
            colors = getattr(state, "diagnostic_colors", None)
            if colors is not None:
                draw.polygon(corners, fill=tuple(map(int, colors[index])))
            else:
                shade = shading[index]
                draw.polygon(corners, fill=(int(177 * shade), int(203 * shade), int(216 * shade)))
    return image, perf_counter() - started


class HighPolyCanvas(MeshCanvas):
    def __init__(self, vertices, faces):
        from threading import Event

        super().__init__({"vertices": vertices}, vertices, vertices, minimum=(220, 190),
                         face_indices=faces, cache_frames=True)
        self._stop = Event()
        self.pending = None
        self._geometry = ExitStack()
        self.snapshot = None
        self.diagnostic_colors = None
        self.request_key = None
        self.shown_key = None
        self.poll = QTimer(self)
        self.poll.setInterval(35)
        self.poll.timeout.connect(self.present)

    def paintEvent(self, _event):
        self.paint_stats["requests"] += 1
        width, height, scale = self.width(), self.height(), self.devicePixelRatioF()
        points = self.vertices[0]
        key = (width, height, scale, self.angle, self.elevation, self.zoom, self.pan.x(), self.pan.y(),
               self.mode, id(points), id(self.faces), id(self.diagnostic_colors))
        if self.pending is None and key != self.shown_key and not self._stop.is_set():
            state = SimpleNamespace(
                points=points, faces=self.faces, angle=self.angle, elevation=self.elevation,
                zoom=self.zoom, pan=(self.pan.x(), self.pan.y()), mode=self.mode, stop=self._stop,
                diagnostic_colors=self.diagnostic_colors,
            )
            self.request_key = key
            self.pending = _render_pool.submit(draw_snapshot, state, width, height, scale)
            self.poll.start()
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("#18222c"))
            if self.snapshot is not None:
                painter.drawImage(0, 0, self.snapshot)
                if self.shown_key == key:
                    self.paint_stats["cache_hits"] += 1
            if self.shown_key != key:
                painter.setPen(QColor("#dce8f1"))
                painter.drawText(12, 24, "Drawing HighPoly surface…")
        finally:
            painter.end()

    def present(self):
        if self.pending is None or not self.pending.done():
            return
        finished, self.pending = self.pending, None
        self.poll.stop()
        try:
            raster, seconds = finished.result()
            # Copy into Qt-owned memory on the GUI thread before releasing bytes.
            self.snapshot = QImage(raster.tobytes(), raster.width, raster.height,
                                   raster.width * 3, QImage.Format.Format_RGB888).copy()
            self.snapshot.setDevicePixelRatio(self.request_key[2])
        except Exception as error:
            self.snapshot = None
            self.setToolTip(f"The viewport frame could not be drawn: {error}")
        else:
            self.paint_stats["renders"] += 1
            self.paint_stats["render_seconds"] += seconds
        self.shown_key = self.request_key
        self.update()

    def drain_render(self):
        """Stop queued work and join running work before releasing its input arrays."""
        self._stop.set()
        self.poll.stop()
        pending, self.pending = self.pending, None
        if pending is not None and not pending.cancel():
            pending.result()

    def replace_geometry(self, vertices, faces, ownership):
        """Transfer ownership of a selected detail mesh only after the old frame ends."""
        from threading import Event

        try:
            self.drain_render()
        except BaseException:
            ownership.close()
            raise
        self._geometry.close()
        self._geometry = ownership
        self.vertices = (vertices, vertices)
        self.faces = faces
        self.diagnostic_colors = None
        self.snapshot = None
        self.request_key = self.shown_key = None
        self._stop = Event()
        self.update()

    def set_diagnostic_colors(self, colors):
        if colors is not None and colors.shape != (len(self.faces), 3):
            raise ValueError("Diagnostic colors must match displayed native face indices.")
        self.diagnostic_colors = colors
        self.update()

    def stop_render(self):
        try:
            self.drain_render()
        finally:
            self._geometry.close()
            # No queued snapshot can read the released mappings after the join.
            self.vertices = (np.empty((0,3)), np.empty((0,3)))
            self.bootstrap = self.vertices[0]
            self.faces = None
            self.diagnostic_colors = None
            self.snapshot = None

    def closeEvent(self, event):
        self.stop_render()
        super().closeEvent(event)
