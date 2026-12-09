"""Desktop controls for native HighPoly and regional surface parameters."""
from dataclasses import asdict, fields

from PySide6.QtCore import Qt

from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QScrollArea, QVBoxLayout, QWidget,
)

from .highpoly_settings import HighPolySettings
from .postxp import LABELS, PostXPSettings
from .postxp_application import APPLICATION_METHODS, CUT_REPLACE, PostXPConfiguration
from .postxp_views import REGIONS, UNASSIGNED

CONNECTIVITY = "native_depth_interval_connectivity"
SURFACE_PARAMETERS = ("sources", "weights", "resolution", "depth_filter", CONNECTIVITY)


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
    baseline = {}

    def capture():
        values = {
            "sources": (widgets["sources"].currentData(),),
            "weights": (float(widgets["weights"].text()),),
            "resolution": int(widgets["resolution"].text()),
            "depth_filter": float(widgets["depth_filter"].text()),
        }
        state = widgets[CONNECTIVITY].checkState()
        # A partial regional checkbox means inherit the global policy, not False.
        if state != Qt.CheckState.PartiallyChecked:
            values[CONNECTIVITY] = state == Qt.CheckState.Checked
        PostXPSettings(**values)
        return values

    def store():
        if active == names[0]:
            values = capture()
            defaults.update({key: value for key,value in values.items()
                             if value != baseline.get(key)})
        elif widgets["override"].isChecked():
            values = capture()
            previous = stored.get(active, {})
            # Visiting a partial override must not freeze inherited controls.
            # Only retain explicitly stored or actually edited values.
            stored[active] = {key: previous[key] if key in previous and value == baseline.get(key) else value
                              for key, value in values.items() if key in previous or value != baseline.get(key)}
        else:
            stored.pop(active, None)

    def sync():
        values = {**defaults, **stored.get(active, {})}
        use_override = active in stored
        override = widgets["override"]
        override.setVisible(active != names[0])
        override.setChecked(use_override)
        widgets["sources"].setCurrentIndex(widgets["sources"].findData(values["sources"][0]))
        widgets["sources"].setEnabled(active == names[0] or use_override)
        for name in ("weights", "resolution", "depth_filter"):
            value = values[name]
            widgets[name].setText(str(value[0] if name == "weights" else value))
            widgets[name].setEnabled(active == names[0] or use_override)
        policy = widgets[CONNECTIVITY]
        policy.setTristate(active != names[0])
        inherited = active != names[0] and CONNECTIVITY not in stored.get(active, {})
        policy.setCheckState(Qt.CheckState.PartiallyChecked if inherited else
                             Qt.CheckState.Checked if values[CONNECTIVITY] else Qt.CheckState.Unchecked)
        policy.setEnabled(active == names[0] or use_override)
        baseline.clear()
        baseline.update(capture())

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
        combo.setObjectName("postxp-region")
        method = QComboBox()
        method.setObjectName("surface_application_method")
        for value, label in APPLICATION_METHODS.items():
            method.addItem(label, value)
        method.setCurrentIndex(method.findData(getattr(settings, "surface_application_method", CUT_REPLACE)))
        method.setToolTip("Global application method. Both choices reuse the same photographic reconstruction.")
        widgets["method"] = method
        form.addRow("Surface application method", method)
        form.addRow("Region", combo)
        widgets["section"] = combo
        override = QCheckBox("Override global defaults for this region")
        form.addRow(override)
        widgets["override"] = override
        source = QComboBox()
        for name in ("S1", "S2", "S3"):
            source.addItem(LABELS[name], name)
        widgets["sources"] = source
        form.addRow("Normal source", source)
        for name, label in (("resolution", "Surface raster resolution"), ("weights", "Depth weight"),
                            ("depth_filter", "Depth filter scale (XP units)")):
            widgets[name] = QLineEdit()
            form.addRow(label, widgets[name])

        policy = QCheckBox()
        policy.setObjectName(CONNECTIVITY)
        policy.setToolTip("When enabled, neighboring photographic samples are disconnected if their native "
                          "PIFuHD depth intervals do not overlap. When disabled, the photographic integration "
                          "graph does not use this restriction. A partially checked regional setting inherits "
                          "the global policy. Native depth remains positional evidence in both modes.")
        widgets[CONNECTIVITY] = policy
        form.addRow("Native depth interval connectivity", policy)

        def enable_override(enabled):
            for widget in (widgets[key] for key in SURFACE_PARAMETERS):
                widget.setEnabled(enabled or active == names[0])

        override.toggled.connect(enable_override)
        combo.currentIndexChanged.connect(change)
        sync()

    def reader():
        store()
        return PostXPConfiguration(**defaults, regional=stored,
                                   surface_application_method=widgets["method"].currentData())

    return edit_dialog(parent, "Experimental postXP settings", reader, build)
