"""Render HighPoly inspection snapshots on an off-UI-thread CPU painter."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from math import ceil
from time import perf_counter
from types import SimpleNamespace

from PySide6.QtCore import QPointF, QRect, QTimer
from PySide6.QtGui import QColor, QImage, QPainter

from ..body_preview import MeshCanvas

_render_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="highpoly-viewport")


def draw_snapshot(state, width, height, scale):
    started = perf_counter()
    image = QImage(max(1, ceil(width * scale)), max(1, ceil(height * scale)), QImage.Format.Format_RGB32)
    image.setDevicePixelRatio(scale)
    image.fill(QColor("#18222c"))
    if not state.stop.is_set():
        painter = QPainter(image)
        try:
            MeshCanvas._draw_mesh(state, painter)
        finally:
            painter.end()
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
               self.mode, id(points), id(self.faces))
        if self.pending is None and key != self.shown_key and not self._stop.is_set():
            state = SimpleNamespace(
                width=lambda: width, height=lambda: height, rect=lambda: QRect(0, 0, width, height),
                vertices=(points, points), faces=self.faces,
                bootstrap=points, show_bootstrap=False, angle=self.angle, elevation=self.elevation,
                zoom=self.zoom, pan=QPointF(self.pan), posed=False, show_garment=False, garment=None,
                skeleton=None, face_colors=None, mode=self.mode, stop=self._stop,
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
            self.snapshot, seconds = finished.result()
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
        self.snapshot = None
        self.request_key = self.shown_key = None
        self._stop = Event()
        self.update()

    def stop_render(self):
        try:
            self.drain_render()
        finally:
            self._geometry.close()
            # No queued snapshot can read the released mappings after the join.
            self.vertices = (self.bootstrap, self.bootstrap)
            self.faces = None
            self.snapshot = None

    def closeEvent(self, event):
        self.stop_render()
        super().closeEvent(event)
