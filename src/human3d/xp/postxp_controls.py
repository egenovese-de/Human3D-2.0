"""Desktop controls for native HighPoly and regional surface parameters."""
from dataclasses import asdict, fields

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QScrollArea, QVBoxLayout, QWidget,
)

from .highpoly_settings import HighPolySettings
from .postxp import LABELS, PostXPSettings
from .postxp_views import REGIONS, UNASSIGNED

SURFACE_PARAMETERS = ("sources", "weights", "resolution", "depth_filter")


def edit_dialog(parent, title, reader, build):
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    dialog.resize(510, 420)
    layout = QVBoxLayout(dialog)
    scroll = QScrollArea()
    scroll.setWidgetResizable(True)
    content = QWidget()
    scroll.setWidget(content)
    form = QFormLayout(content)
    layout.addWidget(scroll)
    build(form)
    buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
    layout.addWidget(buttons)
    result = None

    def accept():
        nonlocal result
        try:
            result = reader()
        except (ValueError, TypeError) as error:
            QMessageBox.warning(dialog, title, str(error))
            return
        dialog.accept()

    buttons.accepted.connect(accept)
    buttons.rejected.connect(dialog.reject)
    dialog.exec()
    return result


def edit_highpoly(parent, settings):
    parameters = asdict(settings)
    widgets = {}
    optional_int = {"subject_index", "photo_solver_iterations"}

    def build(form):
        form.addRow(QLabel(f"Final native grid {settings.grid}"))
        for parameter in fields(settings):
            name = parameter.name
            if name == "grid":
                continue
            value = parameters[name]
            if isinstance(value, bool):
                widget = QCheckBox()
                widget.setChecked(value)
            else:
                text = "" if value is None else ", ".join(map(str, value)) if isinstance(value, (tuple, list)) else str(value)
                widget = QLineEdit(text)
            form.addRow(name.replace("_", " ").capitalize(), widget)
            widgets[name] = widget

    def reader():
        for name, widget in widgets.items():
            value = parameters[name]
            if isinstance(widget, QCheckBox):
                parameters[name] = widget.isChecked()
                continue
            text = widget.text().strip()
            if name == "crop":
                parameters[name] = tuple(map(int, text.split(","))) if text else None
            elif name == "mask":
                parameters[name] = text or None
            elif name in optional_int:
                parameters[name] = int(text) if text else None
            else:
                parameters[name] = type(value)(text)
        return HighPolySettings(**parameters)

    return edit_dialog(parent, "HighPoly settings", reader, build)


def edit_postxp(parent, settings):
    names = ("Global defaults", *REGIONS, UNASSIGNED)
    stored = {name: dict(options) for name, options in settings.regional.items()}
    defaults = {name: getattr(settings, name) for name in SURFACE_PARAMETERS}
    active = names[0]
    widgets = {}

    def capture():
        values = {
            "sources": tuple(name for name, widget in widgets["sources"].items() if widget.isChecked()),
            "weights": tuple(float(value) for value in widgets["weights"].text().split(",")),
            "resolution": int(widgets["resolution"].text()),
            "depth_filter": float(widgets["depth_filter"].text()),
        }
        PostXPSettings(**values)
        return values

    def store():
        if active == names[0]:
            defaults.update(capture())
        elif widgets["override"].isChecked():
            stored[active] = capture()
        else:
            stored.pop(active, None)

    def sync():
        values = {**defaults, **stored.get(active, {})}
        use_override = active in stored
        override = widgets["override"]
        override.setVisible(active != names[0])
        override.setChecked(use_override)
        for name, check in widgets["sources"].items():
            check.setChecked(name in values["sources"])
            check.setEnabled(active == names[0] or use_override)
        for name in SURFACE_PARAMETERS[1:]:
            value = values[name]
            widgets[name].setText(", ".join(map(str, value)) if name == "weights" else str(value))
            widgets[name].setEnabled(active == names[0] or use_override)

    def change(index):
        nonlocal active
        try:
            store()
        except (ValueError, TypeError) as error:
            combo = widgets["section"]
            combo.blockSignals(True)
            combo.setCurrentIndex(names.index(active))
            combo.blockSignals(False)
            QMessageBox.warning(parent, "postXP settings", str(error))
            return
        active = names[index]
        sync()

    def build(form):
        combo = QComboBox()
        combo.addItems(names)
        form.addRow("Region", combo)
        widgets["section"] = combo
        override = QCheckBox("Override global defaults for this region")
        form.addRow(override)
        widgets["override"] = override
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(0, 0, 0, 0)
        widgets["sources"] = {}
        for name in ("S1", "S2", "S3"):
            check = widgets["sources"][name] = QCheckBox(LABELS[name])
            row.addWidget(check)
        form.addRow("Normal sources", holder)
        for name, label in (("resolution", "Surface raster resolution"), ("weights", "Depth weight (comma-separated variants)"),
                            ("depth_filter", "Depth filter scale (XP units)")):
            widgets[name] = QLineEdit()
            form.addRow(label, widgets[name])

        def enable_override(enabled):
            for widget in (*widgets["sources"].values(), *(widgets[key] for key in SURFACE_PARAMETERS[1:])):
                widget.setEnabled(enabled or active == names[0])

        override.toggled.connect(enable_override)
        combo.currentIndexChanged.connect(change)
        sync()

    def reader():
        store()
        return PostXPSettings(**defaults, regional=stored)

    return edit_dialog(parent, "Experimental postXP settings", reader, build)
