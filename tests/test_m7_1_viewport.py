"""Exercise actual Qt painting and interaction without changing anatomical geometry."""
import os
import unittest
import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QPointF, QPoint, Qt, QEvent
from PySide6.QtGui import QColor, QMouseEvent, QWheelEvent
from PySide6.QtWidgets import QApplication
from human3d.body_preview import MeshCanvas


class ViewportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_render_cache_and_all_camera_interactions(self):
        rest = np.array([[0.,0.,0.],[1.,0.,0.],[1.,2.,.2],[0.,2.,0.]])
        target = rest.copy()
        target[2,0] += .5
        faces = np.array([[0,1,2,3]])
        canvas = MeshCanvas({"vertices":rest}, rest, target, [QColor("red")],
                            minimum=(200,180), face_indices=faces, cache_frames=True)
        canvas.resize(320, 240)
        canvas.show()
        self.addCleanup(canvas.close)
        self.app.processEvents()
        original = canvas.grab().toImage()
        count = canvas.paint_stats["renders"]
        self.assertGreater(count, 0)
        self.assertEqual(original, canvas.grab().toImage())
        self.assertEqual(canvas.paint_stats["renders"], count)
        self.assertGreater(canvas.paint_stats["cache_hits"], 0)
        def changed():
            nonlocal count
            canvas.grab()
            self.assertGreater(canvas.paint_stats["renders"], count)
            count = canvas.paint_stats["renders"]
        canvas.set_angle(45)
        changed()
        def drag(button):
            start, finish = QPointF(70,70), QPointF(100,90)
            self.app.sendEvent(canvas, QMouseEvent(QEvent.Type.MouseButtonPress, start, start, button, button, Qt.KeyboardModifier.NoModifier))
            self.app.sendEvent(canvas, QMouseEvent(QEvent.Type.MouseMove, finish, finish, Qt.MouseButton.NoButton, button, Qt.KeyboardModifier.NoModifier))
            self.app.sendEvent(canvas, QMouseEvent(QEvent.Type.MouseButtonRelease, finish, finish, button, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
        angle = canvas.angle
        drag(Qt.MouseButton.LeftButton)
        self.assertNotEqual(canvas.angle, angle)
        changed()
        drag(Qt.MouseButton.RightButton)
        self.assertNotEqual(canvas.pan, QPointF())
        changed()
        wheel = QWheelEvent(QPointF(70,70), QPointF(70,70), QPoint(), QPoint(0,120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                            Qt.ScrollPhase.NoScrollPhase, False)
        self.app.sendEvent(canvas, wheel)
        self.assertGreater(canvas.zoom, 1)
        changed()
        canvas.reset_camera()
        self.assertEqual((canvas.angle,canvas.elevation,canvas.zoom,canvas.pan), (0,0,1,QPointF()))
        changed()
        canvas.set_posed(True)
        changed()
        canvas.mode = "Textured"
        changed()
        canvas.mode = "Wireframe"
        changed()
        canvas.garment = (rest, faces)
        changed()
        canvas.show_garment = False
        changed()
        canvas.resize(350, 260)
        changed()
        np.testing.assert_array_equal(rest, [[0.,0.,0.],[1.,0.,0.],[1.,2.,.2],[0.,2.,0.]])
        np.testing.assert_array_equal(faces, [[0,1,2,3]])
