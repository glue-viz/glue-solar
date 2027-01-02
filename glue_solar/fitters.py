"""
Lines on a background, composed in Settings, for the Fit tab of glue's Profile viewer, which glue imports with its
first Profile viewer.
"""

import contextlib
import copy
import functools
import json
import operator
import time
import warnings
import weakref

import numpy as np
from glue.config import fit_plugin
from glue.core.fitters import AstropyFitter1D
from glue.core.link_manager import is_convertible_to_single_pixel_cid
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.viewers.profile.profile_tools import ProfileTools
from matplotlib.colors import to_hex, to_rgb
from qtpy import QtCore, QtWidgets
from scipy import signal, special

import astropy.units as u
from astropy import constants
from astropy.modeling import fitting, models

from glue_solar import describe
from glue_solar.glue_patches import _get_fitter
from glue_solar.lines import KM_S, _doppler_rest, line_choices, lines_of
from glue_solar.sources.loaders.lazy import at_ceiling

_KINDS = {
    "Gaussian": models.Gaussian1D,
    "Lorentzian": models.Lorentz1D,
    "Moffat": models.Moffat1D,
    "Voigt": models.Voigt1D,
    "Constant": models.Const1D,
    "Linear": models.Linear1D,
    "Polynomial": models.Polynomial1D,
}
# What each parameter of a line is, by its name in astropy, whose lines share neither names, number nor order
_ROLES = {
    models.Gaussian1D: {"amplitude": "height", "mean": "center", "stddev": "width"},
    models.Lorentz1D: {"amplitude": "height", "x_0": "center", "fwhm": "width"},
    models.Moffat1D: {"amplitude": "height", "x_0": "center", "gamma": "width", "alpha": "shape"},
    models.Voigt1D: {"amplitude_L": "height", "x_0": "center", "fwhm_G": "width", "fwhm_L": "width"},
}
_POSITIVE = ("width", "shape")


def roles(leaf):
    """What each parameter of ``leaf``, a component of a model, is, by its name (`_ROLES`): none for a background."""
    return _ROLES.get(type(leaf), {})


def _of_role(leaf, role):
    """The parameter of ``leaf`` that is its ``role``, the first of two, or None."""
    return next((name for name, its in roles(leaf).items() if its == role), None)


def _tied_to(leaf, name, line):
    """The parameter of ``line`` that ``name`` of ``leaf`` ties to, the same or of its role, or None but between lines."""
    return name if roles(leaf) and name in roles(line) else _of_role(line, roles(leaf).get(name))


def _measures(leaf):
    """
    The full width at half maximum of ``leaf``, a line, and its integral, each with its slope with every parameter that
    enters it, by name. They are those of irispy's ``make_fit_maps``, which takes no Voigt: the width of one is within
    0.02 % of its profile's (Olivero & Longbothum 1977), and the integral that of the Lorentzian its amplitude is of.
    """
    value = dict(zip(leaf.param_names, leaf.parameters, strict=True))
    value.update({name: abs(value[name]) for name, role in roles(leaf).items() if role == "width"})
    if isinstance(leaf, models.Voigt1D):
        height, lorentz, gauss = (value[name] for name in ("amplitude_L", "fwhm_L", "fwhm_G"))
        root = np.hypot(np.sqrt(0.2166) * lorentz, gauss)
        fwhm = 0.5346 * lorentz + root, {"fwhm_L": 0.5346 + 0.2166 * lorentz / root, "fwhm_G": gauss / root}
        half = np.pi / 2
        return fwhm, (half * height * lorentz, {"amplitude_L": half * lorentz, "fwhm_L": half * height})
    if isinstance(leaf, models.Moffat1D):
        alpha = value["alpha"]
        to_fwhm = 2 * np.sqrt(np.expm1(np.log(2) / alpha))
        to_area = special.beta(alpha - 0.5, 0.5) if alpha > 0.5 else np.inf  # of wings too broad for one
    elif isinstance(leaf, models.Gaussian1D):
        to_fwhm, to_area = np.sqrt(8 * np.log(2)), np.sqrt(2 * np.pi)
    else:
        to_fwhm, to_area = 1, np.pi / 2
    amplitude, _, width, *shape = roles(leaf)
    height, spread = value[amplitude], value[width]
    fwhm = to_fwhm * spread, {width: to_fwhm}
    area = to_area * height * spread, {amplitude: to_area * spread, width: to_area * height}
    if shape:
        fwhm[1]["alpha"] = -2 * np.log(2) * 2 ** (1 / alpha) / (alpha**2 * to_fwhm) * spread
        area[1]["alpha"] = area[0] * (special.digamma(alpha - 0.5) - special.digamma(alpha))
    return fwhm, area


def _nearest(wave, lines):
    """
    The line of ``lines``, (name, wavelength), at ``wave``, else the nearest, of a blend, whose lines are within 0.1 Å as
    irispy has it, the reddest: the stronger of C II 1335.66 and 1335.71 Å and of Mg II 2798.75 and 2798.82 Å.
    """
    line = min(lines, key=lambda line: abs(line[1] - wave))
    if abs(line[1] - wave) < 1e-4:  # one typed or fixed, which km / s and back rounds
        return line
    return max((other for other in lines if abs(other[1] - line[1]) < 0.1), key=lambda other: other[1])


def line_rests(model, rest, lines, scale=1, shift=0):
    """
    The rest wavelength, in Angstrom, that the velocity of each component of ``model`` is from, None for a background,
    for centers at λ = scale x + shift. It is that of the nearest of ``lines``, the main lines
    (`~glue_solar.lines.lines_of`): one of the ion of ``rest``, the window's, within 200 km / s, such as Mg II h beside
    k, or another's within 50, where the center is farther from ``rest`` than a second component of its line may be
    shifted, 200 km / s, or 40 for a neutral atom's, of the low atmosphere, such as O I beside C I. Else it is ``rest``.
    Another ion's main line about as near ``rest`` as that, such as Ni II 1393.33 Å beside Si IV, cannot be told from
    such a component: a center is of one, as of any main line, where it is tied to another line's by their separation. A
    ``rest`` set within 50 km / s of a main line is that line's on the file's wavelengths, and moves the others by as
    many Angstrom, as 'IRIS: Mg II features…' does h.

    One chosen in Settings (`_Settings`), a component's ``meta['chosen_rest']``, takes the place of the rule's: a main
    line's, moved as the others, or any other as typed. Of the other components it changes those tied with it alone: to
    the main line as far from it as their centers are apart, or to itself at the same center.
    """

    def speed(wave, other):
        return abs(wave / other - 1) * constants.c.to_value(KM_S)

    def may_be(center, line):
        name, wave = line
        if name.split()[:2] == ion:
            if center == first and max(speed(wave, rest), speed(center, rest)) <= reach:
                # He I 10830.25 Å 20 km / s to the blue, not 10829.09 Å 12 to the red, which has a line of its own beside
                return False
            # the nearer of the ion's lines, but in a blend: else C II 1334.53 Å shifted 64 km / s to the red, as in a
            # flare, is 1335.71 Å's, and Fe I 6302.49 Å 7 km / s to the blue is 6301.50 Å's
            return abs(center - wave) < abs(center - rest) and abs(wave - rest) > 0.1 and speed(center, wave) <= 200
        return speed(center, rest) > reach and speed(center, wave) <= 50

    leaves, (name, own), ion, reach = _leaves(model), _nearest(rest, lines), None, 200
    chosen = [leaf.meta.get("chosen_rest") or 0 for leaf in leaves]  # 0 for none, where no line is
    if speed(rest, own) <= 50:
        ion = name.split()[:2]  # 'Mg II' of 'Mg II k'
        reach = 40 if ion[-1] == "I" else 200
        moved = {wave: rest if wave == own else round(wave + rest - own, 6) for _, wave in lines}
        lines = [(name, moved[wave]) for name, wave in lines]
        chosen = [moved.get(wave, wave) for wave in chosen]

    def at(wave, *picked):
        """The main line at ``wave``, or the one ``picked`` there, to half a blend's width, else None."""
        line = min((*picked, *(wave for _, wave in lines)), key=lambda line: abs(line - wave))
        return line if abs(line - wave) < 0.02 else None

    apart = [line for line in lines if line[0].split()[:2] == ion or speed(line[1], rest) > 1.25 * reach]
    rests, roots = [], []  # and the line each is tied to, else itself
    names = [_name(_of_role(leaf, "center"), index, leaves) if roles(leaf) else None for index, leaf in enumerate(leaves)]
    centers = [name and scale * getattr(model, name).value + shift for name in names]
    first = min(filter(None, centers), key=lambda center: abs(center - rest), default=None)
    for index, (name, center) in enumerate(zip(names, centers, strict=True)):
        line, other = None, index
        if name:
            near = [line for line in apart if may_be(center, line)]
            line = _nearest(center, near)[1] if near else rest
            if args := getattr(model.tied[name], "args", None):  # `_tie`'s, to a line above
                other = int(args[0].rpartition("_")[2])
                apart_by = center - centers[other]
                if tied := at(rests[other] + apart_by):
                    line = tied
                elif target := at(line - apart_by):  # tied the other way round, as Si IV to Ni II 1393.33 Å
                    rests[other] = target
        rests.append(line)
        roots.append(other)
    for index, picked in enumerate(chosen):  # once the rule is through, as with none chosen, whatever the lines' order
        for other, root in enumerate(roots):
            if picked and root == roots[index] and not chosen[other]:  # tied with it
                rests[other] = at(picked + centers[other] - centers[index], picked) or rests[other]
    return [picked or line for picked, line in zip(chosen, rests, strict=True)]


def _component(leaf):
    """``leaf``, an astropy model, as a component of `GaussianConstantFitter`, each parameter's settings at first."""
    settings = {name: {"value": None, "fixed": False, "limits": None, "tie": None} for name in leaf.param_names}
    if isinstance(leaf, models.Moffat1D):
        # from a Lorentzian to nearly a Gaussian: above, alpha runs away with gamma, and at 0.5 the integral is infinite
        settings["alpha"]["limits"] = (1, 100)
    return leaf, settings


def _name(name, index, components):
    """Parameter ``name`` of component ``index`` of ``components`` as astropy names it in their sum."""
    return f"{name}_{index}" if len(components) > 1 else name


def _kind(leaf):
    """The key of `_KINDS` that component ``leaf`` is."""
    return next(kind for kind, cls in _KINDS.items() if isinstance(leaf, cls))


def _label(leaf):
    """The kind of component ``leaf`` is."""
    kind = _kind(leaf)
    return f"{kind}, degree {leaf.degree}" if isinstance(leaf, models.Polynomial1D) else kind


def _sign(setting):
    """1 for emission, -1 for absorption, as an amplitude's ``setting`` bounds it, else None."""
    lower, upper = setting["limits"] or (None, None)
    return 1 if lower is not None and lower >= 0 else -1 if upper is not None and upper <= 0 else None


def _within(values, limits):
    """Whether ``values`` are within a parameter's ``limits``."""
    lower, upper = limits or (None, None)
    return (values >= (-np.inf if lower is None else lower)) & (values <= (np.inf if upper is None else upper))


def _leaves(model):
    """The components of ``model``."""
    return [model[index] for index in range(model.n_submodels)] if model.n_submodels > 1 else [model]


def kinds(model):
    """The kind of each component of ``model`` in words, as a session or a file can keep them (`of_kinds`)."""
    return [_label(leaf) for leaf in _leaves(model)]


def of_kinds(kinds):
    """The model whose components are of ``kinds`` (`kinds`), its parameters named as there, their values astropy's."""
    parts = [kind.partition(", degree ") for kind in kinds]
    return functools.reduce(
        operator.add, [_KINDS[kind](int(degree)) if degree else _KINDS[kind]() for kind, _, degree in parts]
    )


def _tie(other, factor, offset):
    """
    astropy's tie of a parameter to ``other``, times ``factor`` plus ``offset``: a closure, which dask pickles to its
    processes by value, and its ``args`` for `fit_maps._in_angstrom` to convert the offset.
    """

    def tie(model):
        return getattr(model, other).value * factor + offset

    tie.args = other, factor, offset
    return tie


def _number(edit):
    """The number in ``edit``, a line edit, or None for none."""
    return float(text) if (text := edit.text().strip()) else None


class _Settings(QtWidgets.QDialog):
    """
    The IRIS fitter's Settings, glue-qt's dialog for a fitter's ``settings_widget`` (`glue_patches._on_settings`):
    its components, added and removed, and each parameter's start, Fixed, either bound and, for a line, a tie to a line
    above it: its amplitude or width that line's times the ratio, blank for 1, or its center that line's plus the
    separation, in the x unit; each line's rest wavelength, 'Automatic' for the rule's (`line_rests`), else a main line
    of the window or one typed; "Mg II two peaks" sets the components to two lines on a constant; "Save…" and "Open…"
    write and read them as JSON.
    """

    def __init__(self, fitter, parent=None):
        super().__init__(parent)
        self.fitter, self.components, self.table = fitter, copy.deepcopy(fitter.components), None
        self.choices = {"Automatic": None, **(fitter.line_choices or {})}  # of each line's rest wavelength
        self.setWindowTitle(f"{fitter.label} settings")
        self.kind, self.degree, add = QtWidgets.QComboBox(), QtWidgets.QSpinBox(), QtWidgets.QPushButton("Add")
        mg_ii = QtWidgets.QPushButton("Mg II two peaks")
        mg_ii.setToolTip(
            "Two Gaussians on a constant, for the blue and red emission peaks of the Mg II k or h line in the Fit range,"
            " each starting at its peak (IRIS Technical Note 39)"
        )
        mg_ii.clicked.connect(self._mg_ii)
        save, load = QtWidgets.QPushButton("Save…"), QtWidgets.QPushButton("Open…")
        save.setToolTip("Write the components and their settings to a file, in the x unit they are in")
        load.setToolTip("Read components and their settings from a file Save… wrote")
        save.clicked.connect(self._save)
        load.clicked.connect(self._load)
        self.kind.addItems(_KINDS)
        self.kind.currentTextChanged.connect(lambda kind: self.degree.setEnabled(kind == "Polynomial"))
        self.degree.setRange(2, 5)
        self.degree.setPrefix("degree ")
        self.degree.setEnabled(False)
        add.clicked.connect(self._add)
        bar = QtWidgets.QHBoxLayout()
        for widget in (self.kind, self.degree, add, mg_ii, save, load):
            bar.addWidget(widget)
        bar.addStretch()
        buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        self.box = QtWidgets.QVBoxLayout(self)
        self.box.addLayout(bar)
        self.box.addWidget(buttons)
        self._build()

    def _build(self):
        """A title and Remove for each component, then a row of each parameter's settings."""
        if self.table is not None:  # out of the dialog at once, deleted once the Remove clicked in it returns
            self.table.setParent(None)
            self.table.deleteLater()
        self.table = QtWidgets.QWidget()
        grid = QtWidgets.QGridLayout(self.table)
        for column, title in enumerate(["", "Start", "Fixed", "Lower", "Upper", "Tied to", "Ratio or separation"]):
            grid.addWidget(QtWidgets.QLabel(title), 0, column)
        self.rows, self.rests = {}, {}  # each parameter's widgets, by its name in the model, and each line's, by index
        for index, (leaf, settings) in enumerate(self.components):
            row = grid.rowCount()
            grid.addWidget(QtWidgets.QLabel(f"<b>{index}: {_label(leaf)}</b>"), row, 0, 1, 3 if roles(leaf) else 6)
            if roles(leaf):
                # no wavelength typed is listed: the box would complete a shorter one typed over it to it
                rest = QtWidgets.QComboBox(editable=True, insertPolicy=QtWidgets.QComboBox.NoInsert)
                chosen = leaf.meta.get("chosen_rest")
                shown = next((text for text, wave in self.choices.items() if wave == chosen), str(chosen))
                rest.addItems(self.choices)
                rest.setCurrentIndex(rest.findText(shown))
                rest.setEditText(shown)
                rest.setEnabled(self.fitter.line_choices is not None)
                rest.setToolTip(
                    "What this line's velocity is from. Automatic: the main line its center is of; else pick a main line"
                    " of the window, or type a wavelength"
                )
                grid.addWidget(QtWidgets.QLabel("Rest wavelength [Å]"), row, 3, 1, 2, QtCore.Qt.AlignRight)
                grid.addWidget(rest, row, 5)
                self.rests[index] = rest
            remove = QtWidgets.QPushButton("Remove")
            remove.clicked.connect(functools.partial(self._remove, index))
            grid.addWidget(remove, row, 6)
            for name in leaf.param_names:
                setting = settings[name]
                target, tied_by = setting["tie"] or (None, None)
                start, lower, upper, by = (
                    QtWidgets.QLineEdit("" if value is None else str(value))
                    for value in (setting["value"], *(setting["limits"] or (None, None)), tied_by)
                )
                fixed, tie = QtWidgets.QCheckBox(), QtWidgets.QComboBox()
                fixed.setChecked(setting["fixed"])
                tie.addItem("", None)
                for other, (line, _) in enumerate(self.components[:index]):
                    if like := _tied_to(leaf, name, line):  # of a line above it
                        tie.addItem(_name(like, other, self.components), other)
                tie.setCurrentIndex(max(tie.findData(target), 0))
                tie.setEnabled(tie.count() > 1)
                by.setEnabled(tie.count() > 1)
                row, full = grid.rowCount(), _name(name, index, self.components)
                grid.addWidget(QtWidgets.QLabel(full), row, 0)
                self.rows[full] = start, fixed, lower, upper, tie, by
                for column, widget in enumerate(self.rows[full], 1):
                    grid.addWidget(widget, row, column)
        self.box.insertWidget(1, self.table)

    def _read(self):
        """Set ``components`` from the rows; raises for a field that is not a number."""
        for index, (leaf, settings) in enumerate(self.components):
            if rest := self.rests.get(index):
                # the main line named, in capitals or not, as the box completes what is typed
                text = rest.itemText(rest.findText(rest.currentText().strip(), QtCore.Qt.MatchFixedString))
                leaf.meta["chosen_rest"] = self.choices[text] if text in self.choices else _number(rest.lineEdit())
            for name in settings:
                start, fixed, lower, upper, tie, by = self.rows[_name(name, index, self.components)]
                limits = _number(lower), _number(upper)
                settings[name] = {
                    "value": _number(start),
                    "fixed": fixed.isChecked(),
                    "limits": None if limits == (None, None) else limits,
                    "tie": None if tie.currentData() is None else (tie.currentData(), _number(by)),
                }

    @messagebox_on_error("Could not add the component")
    def _add(self, *_):
        self._read()
        cls = _KINDS[self.kind.currentText()]
        self.components.append(_component(cls(self.degree.value()) if cls is models.Polynomial1D else cls()))
        self._build()

    def _mg_ii(self, *_):
        self.components = [_component(leaf) for leaf in (models.Const1D(), models.Gaussian1D(), models.Gaussian1D())]
        for _, settings in self.components[1:]:
            settings["amplitude"]["limits"] = (0, None)  # emission peaks
        self._build()

    @messagebox_on_error("Could not save the model")
    def _save(self, *_):
        self._read()
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save the model", "", "Model (*.json)")
        if path:
            model = [
                {
                    "kind": _kind(leaf),
                    "degree": getattr(leaf, "degree", None),
                    "rest_wavelength": leaf.meta.get("chosen_rest"),
                    "parameters": settings,
                }
                for leaf, settings in self.components
            ]
            with open(path, "w") as file:
                json.dump(model, file, indent=1)

    @messagebox_on_error("Could not open the model")
    def _load(self, *_):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open a model", "", "Model (*.json)")
        if path:
            with open(path) as file:
                model = json.load(file)
            components = []
            for entry in model:
                cls = _KINDS[entry["kind"]]
                leaf, settings = _component(cls(entry["degree"]) if cls is models.Polynomial1D else cls())
                leaf.meta["chosen_rest"] = entry.get("rest_wavelength")  # none in a file of an older version
                for name in settings:  # a parameter the file lacks raises
                    saved = entry["parameters"][name]
                    settings[name] = {
                        "value": saved["value"],
                        "fixed": saved["fixed"],
                        "limits": None if saved["limits"] is None else tuple(saved["limits"]),
                        "tie": None if saved["tie"] is None else tuple(saved["tie"]),
                    }
                components.append((leaf, settings))
            self.components = components
            self._build()

    @messagebox_on_error("Could not remove the component")
    def _remove(self, index, *_):
        self._read()
        del self.components[index]
        for _, settings in self.components:  # ties to it dropped, to those after it renumbered
            for setting in settings.values():
                if setting["tie"] is not None:
                    target, by = setting["tie"]
                    setting["tie"] = None if target == index else (target - (target > index), by)
        self._build()

    @messagebox_on_error("Could not apply the settings")
    def accept(self):
        self._read()
        if not self.components:
            raise ValueError("Add a component to fit.")
        for index, (leaf, settings) in enumerate(self.components):
            chosen = leaf.meta.get("chosen_rest")
            if chosen is not None and not 0 < chosen < np.inf:
                raise ValueError(f"The rest wavelength of line {index}, {chosen:g} Å, is no positive number.")
            for name, setting in settings.items():
                full, (lower, upper) = _name(name, index, self.components), setting["limits"] or (None, None)
                if (role := roles(leaf).get(name)) in _POSITIVE:  # as `fit` keeps it
                    lower = max(lower or 0, 0)
                    if setting["value"] is not None and setting["value"] <= 0:
                        raise ValueError(f"The {role} {full}, {setting['value']:g}, is not above 0.")
                if None not in (lower, upper) and not lower < upper:
                    raise ValueError(f"The lower bound of {full}, {lower:g}, is not below its upper bound, {upper:g}.")
        self.fitter.components = self.components
        super().accept()


class GaussianConstantFitter(AstropyFitter1D):
    """
    The sum of the components set in Settings (`_Settings`), at first the ``lines`` on a constant, fitted with astropy's
    ``TRFLSQFitter`` to the finite samples, as an IRIS window's fill is NaN, one at least per free parameter, but for
    those ``saturated``, a lower bound only, which place the starts alone. Starts left blank come from the data: the
    first background at their median, flat, and each line at its peak from it, emission or absorption, among the samples
    nearer its center than any other line's and within the center's bounds, the center its start, its tie, or else one
    of the most prominent peaks, of the sign the amplitude bounds of the lines so started agree on, if any, and its full
    width at half maximum that of its samples above half the peak (`_measures`). An amplitude with no bounds keeps its
    start's sign, as a blend otherwise fits as one line up and one down, but a line alone is fitted each way, and lines
    tied by their centers twice, the second time from the centers found. The summary says why a fit did not converge and
    adds each line's center, its Doppler velocity and full width at half maximum from its rest wavelength
    (`line_rests`) and its integrated intensity, as irispy's ``make_fit_maps`` gives them, each value's standard
    deviation, from the fit's covariance to first order, but for those a fixed or tied parameter or one of variance 0
    enters, how many saturated samples were left out and how many kept include saturated pixels.
    """

    label = "Gaussian + constant"
    fitting_cls = fitting.TRFLSQFitter
    settings_widget = _Settings  # glue-qt's Settings, with `glue_patches._on_settings`
    lines = ("Gaussian",)  # of `_KINDS`, at first
    line_choices = None  # the window's main lines, for its Settings (`_on_settings`)

    def __init__(self, **params):
        self.components = [_component(_KINDS[kind]()) for kind in ("Constant", *self.lines)]
        super().__init__(**params)

    @property
    def param_names(self):
        return list(self.constraints)

    @property
    def constraints(self):  # glue's, of each parameter not tied, as glue sets no ties
        return {
            _name(name, index, self.components): {key: setting[key] for key in ("value", "fixed", "limits")}
            for index, (_, settings) in enumerate(self.components)
            for name, setting in settings.items()
            if setting["tie"] is None
        }

    def set_constraint(self, parameter_name, value=None, fixed=None, limits=None):  # glue's, into `components`
        settings = {
            _name(name, index, self.components): setting
            for index, (_, each) in enumerate(self.components)
            for name, setting in each.items()
            if setting["tie"] is None
        }
        given = {"value": value, "fixed": fixed, "limits": limits}
        settings[parameter_name].update({key: to for key, to in given.items() if to is not None})

    def model_cls(self, **starts):  # glue's hook, given each parameter's start
        model = functools.reduce(operator.add, [leaf.copy() for leaf, _ in self.components])
        for index, (leaf, settings) in enumerate(self.components):
            for name in leaf.param_names:
                role = roles(leaf).get(name)
                full, tie = _name(name, index, self.components), settings[name]["tie"]
                parameter = getattr(model, full)
                if starts.get(full) is not None:
                    parameter.value = starts[full]
                if role == "height":  # keeps its sign
                    parameter.bounds = (0, None) if parameter.value >= 0 else (None, 0)
                if role in _POSITIVE:  # as irispy's
                    parameter.bounds = (models.Gaussian1D.stddev.bounds[0], None)
                if tie is not None:  # a center's separation, an amplitude's or width's ratio, blank for the same
                    target, by = tie
                    other = _name(_tied_to(leaf, name, self.components[target][0]), target, self.components)
                    # to the root of a chain, through its target's tie, set above: astropy computes each tie from the
                    # values before any tie (fitting.py `fitter_to_model_params_array`), so a tie to a tied one is stale
                    # until astropy #20726, for the fit: `line_rests` also reads a tie's line as the root of its chain
                    root, factor, offset = getattr(getattr(model, other).tied, "args", (other, 1, 0))
                    ratio, separation = (1, by or 0) if role == "center" else (1 if by is None else by, 0)
                    parameter.tied = _tie(root, factor * ratio, offset * ratio + separation)
        return model

    # the options are read from the fitter; ``again``: lines tied by their centers are fitted twice
    def fit(self, x, y, dy, constraints, saturated=False, again=True, **options):
        lines = [(index, _of_role(leaf, "height")) for index, (leaf, _) in enumerate(self.components) if roles(leaf)]
        heights = [self.components[index][1][name] for index, name in lines]
        # a line alone that may be up or down: each way, and the closer, as no level of its samples tells which where it
        # fills the range or lies at an end of it
        if len(lines) == 1 and heights[0]["value"] is heights[0]["limits"] is None:
            [(index, name)], fits = lines, []
            for limits in ((0, None), (None, 0)):
                signed = GaussianConstantFitter(components=copy.deepcopy(self.components))
                signed.components[index][1][name]["limits"] = limits
                with contextlib.suppress(ValueError), warnings.catch_warnings():  # said below, or by the report
                    warnings.simplefilter("ignore")
                    fits.append(signed.fit(x, y, dy, signed.constraints, saturated))
            if fits:
                center = _of_role(self.components[index][0], "center")
                start = self.components[index][1][center]["value"]

                def cost(fit):
                    # the way from the center's start counts, up to three times the squares across the range: else a dip
                    # over the gap between two lines, often a little closer to the samples, beats the line pointed at
                    way = 0 if start is None else abs(getattr(_leaves(fit[0])[index], center).value - start)
                    return fit[1].fit_info["cost"] * (1 + 2 * way / np.ptp(x))

                return min(fits, key=cost)
        # lines tied by their centers, as a blend's, once more, from the centers the first fit found: from ones some
        # km / s off, a tied line starts from a sample or two of its neighbor's wing and ends as a spike or a
        # background, the others off. The second is kept only if it converged and is closer
        tied = [settings[_of_role(leaf, "center")]["tie"] for leaf, settings in self.components if roles(leaf)]
        if again and any(tied):
            with warnings.catch_warnings():  # the report says why the one kept did not converge
                warnings.simplefilter("ignore")
                first = self.fit(x, y, dy, constraints, saturated, again=False)
                moved = GaussianConstantFitter(components=copy.deepcopy(self.components))
                for (leaf, settings), found in zip(moved.components, _leaves(first[0]), strict=True):
                    if roles(leaf):
                        settings[_of_role(leaf, "center")]["value"] = getattr(found, _of_role(leaf, "center")).value
                with contextlib.suppress(ValueError):  # the first stands
                    second = moved.fit(x, y, dy, moved.constraints, saturated, again=False)
                    if second[1].fit_info["success"] and 1.001 * second[1].fit_info["cost"] < first[1].fit_info["cost"]:
                        return second
            return first
        keep = np.isfinite(y)
        fitted = (keep & np.logical_not(saturated))[keep]
        free, finite = sum(not constraint["fixed"] for constraint in constraints.values()), np.count_nonzero(fitted)
        if finite < free:  # in place of scipy's "Improper input" traceback
            raise ValueError(
                f"{self.label} needs at least {free} finite, unsaturated samples in the range, one per free parameter, "
                f"and has {finite}: widen the range"
            )
        x, y, dy = x[keep], y[keep], dy if dy is None else dy[keep]
        for name, start in self.parameter_guesses(x, y, dy).items():  # glue leaves one fixed with no estimate None
            if constraints[name]["fixed"] and constraints[name]["value"] is None:
                constraints[name]["value"] = start
        model, fitter = self._get_model_fitter(x, y, dy, constraints)
        voigt = any(isinstance(leaf, models.Voigt1D) for leaf, _ in self.components)
        # positive, as irispy's, whatever the bounds set in Settings, as an upper one alone, (None, upper); a Voigt's
        # widths, which astropy divides by, a tenth of a sample at least, as the samples resolve no less
        for index, (leaf, _) in enumerate(self.components):
            least = 0.1 * np.ptp(x) / (len(x) - 1) if isinstance(leaf, models.Voigt1D) else 0
            for name, role in roles(leaf).items():
                if role in _POSITIVE:
                    full = _name(name, index, self.components)
                    parameter = getattr(model, full)
                    parameter.min = max(parameter.min or 0, least)
                    bounded = parameter.max is not None and not (parameter.fixed or parameter.tied)
                    if bounded and parameter.max <= parameter.min:
                        raise ValueError(
                            f"{full} is bounded to {parameter.max:g} at most and fitted from a tenth of a sample, "
                            f"{least:.3g}: raise its upper bound in Settings, or fix it"
                        )
        for name, (lower, upper) in model.bounds.items():  # a start from the data within the bounds set in Settings
            if not (model.fixed[name] or model.tied[name]):
                parameter = getattr(model, name)
                parameter.value = np.clip(
                    parameter.value, -np.inf if lower is None else lower, np.inf if upper is None else upper
                )
        x, y, dy = x[fitted], y[fitted], dy if dy is None else dy[fitted]
        # in units of the largest value, and back: scipy stops where the squares' slope is under 1e-8, which is where it
        # starts for an SST cube's values, of 1e-8
        size = float(np.max(np.abs(y)) or 1)  # not float32, which would round the bounds alone
        # x too where it is tiny, as an NDCube's wavelengths, in metres: scipy moves a start less than 1e-10 from its
        # bound that far off it, which made every line an Angstrom wide; no other x, as its fits then keep every figure
        span = float(np.max(np.abs(x)))
        span = span if 0 < span < 1e-3 else 1
        units = {  # of each parameter, but a Moffat's alpha, which has none
            _name(name, index, self.components): unit
            for index, (leaf, _) in enumerate(self.components)
            for name, unit in leaf._parameter_units_for_data_units({"x": span}, {"y": size}).items()
        }
        kept = {name: (model.bounds[name], model.tied[name]) for name in units}
        for name, (limits, tie) in kept.items():
            parameter = getattr(model, name)
            parameter.value /= units[name]
            parameter.bounds = [None if limit is None else limit / units[name] for limit in limits]
            if tie:
                other, factor, offset = tie.args
                parameter.tied = _tie(other, factor, offset / units[name])
        weights = None if dy is None else size * self._sigma_to_weights(dy)
        # a Voigt takes up to some 600, not astropy's 100, as its height and widths make up for each other
        model = fitter(model, x / span, y / size, weights=weights, maxiter=1000 if voigt else 100)
        for name, (limits, tie) in kept.items():
            parameter = getattr(model, name)
            parameter.value *= units[name]
            parameter.bounds, parameter.tied = limits, tie
        if fitter.fit_info["param_cov"] is not None:  # of the free parameters
            free = [name for name in model.param_names if not (model.fixed[name] or model.tied[name])]
            scales = [units.get(name, 1) for name in free]
            fitter.fit_info["param_cov"] *= np.outer(scales, scales)
        return model, fitter

    def parameter_guesses(self, x, y, dy):
        level, spacing = np.median(y), np.ptp(x) / (len(x) - 1)
        lines = [
            (index, leaf, settings)
            for index, (leaf, settings) in enumerate(self.components)
            if roles(leaf)
        ]
        centered = {index: settings[_of_role(leaf, "center")] for index, leaf, settings in lines}  # centers' settings
        unset = {index: center for index, center in centered.items() if center["tie"] is center["value"] is None}
        # above the level, or below it, where those lines' amplitude bounds agree, so that a range edge or a central
        # reversal on the other side is no line, as in an Mg II core; zero beyond the range, so that a line at its
        # edge is a peak
        signs = {
            _sign(settings[_of_role(leaf, "height")])
            for index, leaf, settings in lines
            if index in unset
        }
        peaked = next(iter(signs)) * (y - level) if signs in ({1}, {-1}) else np.abs(y - level)
        # of samples exactly equal at a line's top, as counts often are, the last alone the highest: scipy gives each
        # the line's whole prominence, and both would start a line
        peaked = peaked * (1 + 1e-9 * np.arange(len(y)))
        peaks, found = signal.find_peaks(np.pad(peaked, 1), prominence=0)
        if len(peaks) < len(unset):
            raise ValueError(
                f"{self.label} needs a peak in the range for each line without a start, {len(unset)}, and finds "
                f"{len(peaks)}: widen the range, or give lines starts or remove some in Settings"
            )
        peaks = list(x[peaks[np.argsort(-found["prominences"], kind="stable")] - 1])  # the most prominent first
        centers = dict(zip(unset, sorted(peaks[: len(unset)])))
        if not all(_within(centers[index], center["limits"]) for index, center in unset.items()):
            centers = {}  # to those with bounds first, the first peak within them
            for index, center in unset.items():
                own = [peak for peak in peaks if _within(peak, center["limits"])]
                if own and center["limits"] is not None:
                    centers[index] = own[0]
                    peaks.remove(own[0])
            rest = [index for index in unset if index not in centers]
            centers.update(zip(rest, sorted(peaks[: len(rest)])))
        for index, center in centered.items():  # a center's start, tie, to a line above, or else a peak
            if center["tie"] is not None:
                target, by = center["tie"]
                centers[index] = centers[target] + (by or 0)
            elif index not in unset:
                centers[index] = center["value"]
        starts = {}
        for index, leaf, settings in lines:
            # emission or absorption, as its amplitude's bounds set, else the stronger
            sign = _sign(settings[_of_role(leaf, "height")])
            excess = np.abs(y - level) if sign is None else sign * (y - level)
            distance = np.abs(x - centers[index])
            # the samples nearer its center than any other line's, its nearest at least
            cell = np.all([distance <= np.abs(x - other) for other in centers.values()], 0) | (
                distance == distance.min()
            )
            inside = cell & _within(x, centered[index]["limits"])
            near = np.where(inside if inside.any() else cell, excess, -np.inf)
            peak = np.argmax(near)
            fwhm = (np.count_nonzero(near >= near[peak] / 2) or 1) * spacing
            unit = type(leaf)()  # astropy's own line, at 0, scaled to the peak
            if shape := _of_role(leaf, "shape"):
                setattr(unit, shape, settings[shape]["value"] or 1)  # by it the width
            elif isinstance(leaf, models.Voigt1D):  # nearly a Gaussian, as most lines are: from others some fits stick
                unit.fwhm_L = 0.1 * unit.fwhm_G
            scale = {"height": (y[peak] - level) / unit(0), "width": fwhm / _measures(unit)[0][0]}
            for name, role in roles(leaf).items():
                start = x[peak] if role == "center" else getattr(unit, name).value * scale.get(role, 1)
                starts[_name(name, index, self.components)] = start
        backgrounds = [(index, leaf) for index, (leaf, _) in enumerate(self.components) if not roles(leaf)]
        for number, (index, leaf) in enumerate(backgrounds):  # the first at the level, flat
            for name in leaf.param_names:
                starts[_name(name, index, self.components)] = (
                    level if number == 0 and name in ("amplitude", "intercept", "c0") else 0
                )
        names = self.param_names
        return {name: start for name, start in starts.items() if name in names}

    def plot(self, fit_result, axes, x, linewidth=None, alpha=None, color=None, normalize=None):
        """
        glue's curve of the fit, then each line's on the background, dashed (kept by `glue_patches._plot_fit`), in a
        shade of the layer's color, wider and above the data, so the fit stands out from its spectrum.
        """
        if color is not None:
            rgb = np.array(to_rgb(color))
            # darker, or lighter for a dark color, such as black, which a darker shade would not change
            # a string, as glue's own plot passes it as matplotlib's format
            color = to_hex(rgb * 0.55 if rgb @ [0.299, 0.587, 0.114] > 0.3 else rgb + (1 - rgb) * 0.5)
        linewidth = 3 * (linewidth or 0.5)  # 1.5 times the layer's: glue-qt passes half its width
        artists = super().plot(fit_result, axes, x, linewidth, alpha, color, normalize)
        leaves = _leaves(fit_result[0])
        background = sum(leaf(x) for leaf in leaves if not roles(leaf))
        for leaf in leaves:
            if roles(leaf):
                y = background + leaf(x)
                y = y if normalize is None else normalize(y)
                artists += axes.plot(x, y, color=color, lw=linewidth, alpha=alpha, ls="--", scalex=False, scaley=False)
        for artist in artists:
            artist.set_zorder(100)  # above every layer's
        return artists

    def summarize(self, fit_result, x, y, dy=None):
        model, fitter = fit_result  # glue-qt summarizes with a new fitter, its components at their defaults
        rest, unit, leaves = model.meta.get("rest_wavelength"), model.meta.get("x_unit"), _leaves(model)
        free = [name for name in model.param_names if not (model.fixed[name] or model.tied[name])]
        covariance = fitter.fit_info["param_cov"]  # of the free parameters; None with no sample more than those
        # one that changes the model at no sample has a variance of 0, and an unknown error, as irispy's maps have it
        known = set() if covariance is None else {name for name, var in zip(free, np.diag(covariance)) if var}

        def error(gradient, scale=1):
            """' ± ' and the standard deviation of ``scale`` times what has ``gradient`` by parameter name."""
            if not set(gradient) <= known:
                return ""
            slopes = np.array([gradient.get(name, 0) for name in free])
            return f" ± {scale * np.sqrt(slopes @ covariance @ slopes):.2g}"

        converged, blank, *values = super().summarize(fit_result, x, y, dy).split("\n")
        if not fitter.fit_info["success"]:  # glue says 'Converged' of any fit
            converged = f"Not converged: {fitter.fit_info['message']}"
        values = [value + error({value.split(" ")[0]: 1}) for value in values]
        text = "\n".join([converged, blank, *values, ""])
        angstrom, units = 1, [unit, model.meta.get("y_unit")]  # the integrated intensity's, in Angstrom where known
        if rest is not None:
            doppler, units[0] = u.doppler_optical(rest * u.AA), "Å"
            zero, one = ([0, 1] * u.Unit(unit)).to_value(u.AA, doppler)
            angstrom = one - zero
            rests = line_rests(model, rest, model.meta["lines"], angstrom, zero)
        for index, leaf in enumerate(leaves):
            if not roles(leaf):
                continue
            (fwhm, by_fwhm), (area, by_area) = [
                (value, {_name(name, index, leaves): slope for name, slope in slopes.items()})
                for value, slopes in _measures(leaf)
            ]
            center = _of_role(leaf, "center")
            middle, moved = getattr(leaf, center).value, {_name(center, index, leaves): 1}
            text += f"\ncenter_{index} = {middle:#.10g}{error(moved)}"  # in any unit, as metres
            if rest is not None:
                speed = constants.c.to_value(KM_S) / rests[index] * angstrom
                velocity = speed / angstrom * (zero + angstrom * middle - rests[index])
                text += f"\nvelocity_{index} = {velocity:+.2f}{error(moved, speed)} {KM_S} from {rests[index]} Å"
                text += f"\nfwhm_velocity_{index} = {speed * fwhm:.2f}{error(by_fwhm, speed)} {KM_S}"
            if not np.isfinite(area):  # a Moffat's, once Settings lets its wings fall so slowly
                text += f"\nintegrated_intensity_{index} infinite, as alpha is not above 0.5"
                continue
            text += f"\nintegrated_intensity_{index} = {angstrom * area:.5g}"
            text += f"{error(by_area, angstrom)} {' × '.join(filter(None, units))}"
        if count := model.meta.get("saturated"):
            text += f"\n{count} saturated sample{'s' if count > 1 else ''} left out"
        if count := model.meta.get("partly_saturated"):  # their mean biased low
            text += f"\n{count} wavelength{'s include' if count > 1 else ' includes'} saturated pixels"
        return text


class TwoGaussiansFitter(GaussianConstantFitter):
    """
    Two Gaussians on a constant, both up or both down: the closest of the fits from three starts each way (`_starts`),
    as no one start suits both a narrow core with a broad wing and two peaks. Once Settings starts or ties a center,
    bounds one line up and one down or changes the lines, it fits as any `GaussianConstantFitter`, from one start.
    """

    label = "Two Gaussians + constant"
    lines = ("Gaussian", "Gaussian")

    def fit(self, x, y, dy, constraints, saturated=False, **options):
        lines = {index: settings for index, (leaf, settings) in enumerate(self.components) if roles(leaf)}
        two = [type(self.components[index][0]) for index in lines] == [models.Gaussian1D] * 2
        two = two and {_sign(settings["amplitude"]) for settings in lines.values()} != {1, -1}
        fits = []
        if two and all(settings["mean"]["value"] is settings["mean"]["tie"] is None for settings in lines.values()):
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")  # of a start that leads nowhere: the report says so of the closest fit
                for limits, start in self._starts(x, y, saturated):
                    started = GaussianConstantFitter(components=copy.deepcopy(self.components))
                    for index, line in zip(lines, start, strict=True):
                        settings = started.components[index][1]
                        for name, value in line.items():
                            if settings[name]["value"] is None:
                                settings[name]["value"] = value
                        settings["amplitude"]["limits"] = settings["amplitude"]["limits"] or limits
                        if settings["stddev"]["limits"] is None:  # at half maximum a sample wide at least, as a
                            # narrower line lies in between two, and the range at most, as a wider one is background:
                            # any height fits either
                            narrow, wide = np.ptp(x) / [len(x) - 1, 1] / np.sqrt(8 * np.log(2))
                            settings["stddev"]["limits"] = narrow, wide
                        if settings["mean"]["limits"] is None:  # else a line of noise lies far outside
                            settings["mean"]["limits"] = np.min(x), np.max(x)
                    with contextlib.suppress(ValueError):  # of too few samples, as said below
                        fits.append(started.fit(x, y, dy, started.constraints, saturated))
        if not fits:
            return super().fit(x, y, dy, constraints, saturated, **options)
        costs = [fitter.fit_info["cost"] for _, fitter in fits]
        # several starts may reach it: the first of them, so that of two peaks the bluer is the first line
        return next(fit for fit, cost in zip(fits, costs, strict=True) if cost <= 1.001 * min(costs))

    @staticmethod
    def _starts(x, y, saturated):
        """
        The parameters of the two lines, by name, at each start, up and then down: the two most prominent peaks, two
        halves of the highest one, the second twice as wide, and a Gaussian's fit and the most it leaves; each after
        the amplitudes' bounds, up or down, as the samples nearest one of two peaks may all lie on the other side.
        """
        keep = np.isfinite(y)

        def lines(fitter, y):
            starts = fitter.parameter_guesses(x[keep], y[keep], None)
            count = len(fitter.components)
            return [{name: starts[f"{name}_{index}"] for name in fitter.components[1][1]} for index in range(1, count)]

        for limits in ((0, None), (None, 0)):
            one, two = GaussianConstantFitter(), GaussianConstantFitter()
            two.components.append(_component(models.Gaussian1D()))
            for _, settings in one.components[1:] + two.components[1:]:
                settings["amplitude"]["limits"] = limits
            with contextlib.suppress(ValueError):  # of one peak alone
                yield limits, lines(two, y)
            with contextlib.suppress(ValueError):  # of no peak, or of too few samples
                [line] = lines(one, y)
                half = {**line, "amplitude": line["amplitude"] / 2}
                yield limits, (half, {**half, "stddev": 2 * half["stddev"]})
                model, _ = one.fit(x, y, None, one.constraints, saturated)
                yield limits, (dict(zip(line, model[1].parameters, strict=True)), *lines(one, y - model(x)))


class LorentzianConstantFitter(GaussianConstantFitter):
    """A Lorentzian on a constant."""

    label = "Lorentzian + constant"
    lines = ("Lorentzian",)


class MoffatConstantFitter(GaussianConstantFitter):
    """A Moffat on a constant."""

    label = "Moffat + constant"
    lines = ("Moffat",)


class VoigtConstantFitter(GaussianConstantFitter):
    """A Voigt on a constant."""

    label = "Voigt + constant"
    lines = ("Voigt",)


# glue-qt's ProfileTools, the Fit tab, is patched in two more places: glue_patches.py, whose `_fit` and `_on_settings`
# these wrap where glue-qt needs them, and sources/fit_maps.py, which wraps `enable` and `_report_fit`
_profile_fit = ProfileTools._fit


def _saturated(layer, state):
    """
    Which samples of the profile of ``layer``, IRIS data or a subset of them, in a Profile viewer of ``state`` are
    saturated, a lower bound only, and which combine saturated DN with others, a mean biased low: the first where
    every DN its function combines is at the ceiling (`at_ceiling`), any for its Maximum, the second where some are,
    from glue's minimum and maximum of the DN over the same subset, which read what the profile reads; none for other
    data.
    """
    data = layer.data
    if describe.role(data) not in ("raster", "sji"):
        return False, False
    axis = is_convertible_to_single_pixel_cid(data, state.x_att_pixel).axis
    axes = tuple(i for i in range(data.ndim) if i != axis)
    subset_state = getattr(layer, "subset_state", None)
    cid = data.main_components[0]
    some = at_ceiling(data.compute_statistic("maximum", cid, axis=axes, subset_state=subset_state))
    if state.function == "maximum":
        return some, False
    every = at_ceiling(data.compute_statistic("minimum", cid, axis=axes, subset_state=subset_state))
    return every, some & ~every


def _fit(self, fitter, xlim=None):
    """
    glue-qt's fit of each layer, an IRIS fit with the layer's saturated samples left out (`_saturated`) and its model
    given what `GaussianConstantFitter.summarize`, which glue-qt passes neither layer nor viewer, and 'Fit every
    spectrum' take: the layer's rest wavelength, main lines and attribute, the viewer's x unit and function, the range,
    how many saturated samples it left out and how many it kept that include saturated DN; the viewer keeps its last
    IRIS fit of each dataset while the dataset lives, of the layer listed last where a dataset and a subset of it are
    both fitted; and the spectra any fit takes (`glue_solar.sources.fit_maps._PointFit`).
    """
    layers = [layer for layer in self.viewer.layers if layer.enabled and layer.visible]
    self._fitted = weakref.WeakKeyDictionary({layer: layer.state.profile for layer in layers})
    if not isinstance(fitter, GaussianConstantFitter):
        return _profile_fit(self, fitter, xlim)
    if not hasattr(ProfileTools, "_get_fitter"):  # else glue-qt gives its own, which its Settings set
        fitter = _get_fitter(self, type(fitter))  # as `_profile_fit`
    state, fits = self.viewer.state, vars(self).setdefault("_iris_fits", weakref.WeakKeyDictionary())
    results, x, y = {}, np.empty(0), np.empty(0)  # for no visible layer, which glue-qt's loop leaves unbound
    for layer in self.viewer.layers:  # glue-qt's loop, as it gives a fitter no layer
        if layer.enabled and layer.visible:
            x, y = (np.asarray(values) for values in layer.state.profile)
            if len(x) > 0:
                keep = (x >= min(xlim)) & (x <= max(xlim))
                every, some = _saturated(layer.layer, state)
                saturated = (keep & every)[keep]
                # the options too, as glue's ``build_and_fit``
                model, _ = results[layer] = fitter.fit(
                    x[keep], y[keep], None, fitter.constraints, saturated, **fitter.options
                )
                model.meta.update(
                    rest_wavelength=_doppler_rest(layer.layer, state.x_att),
                    lines=lines_of(layer.layer.data),
                    x_unit=state.x_display_unit,
                    y_unit=state.y_display_unit or layer.layer.data.get_component(layer.state.attribute).units,
                    function=state.function,
                    attribute=layer.state.attribute.label,
                    x_range=tuple(sorted(xlim)),
                    saturated=int(saturated.sum()),
                    partly_saturated=int((keep & some).sum()),
                    converged=bool(results[layer][1].fit_info["success"]),
                    fitted=time.monotonic(),
                )
                fits[layer.layer.data] = model  # a subset's data too
    return results, x, y


ProfileTools._fit = _fit

_profile_settings = ProfileTools._on_settings


def _on_settings(self):
    """
    The picked fitter's Settings, given the main lines of the viewer's window, its reference data, to pick a line's rest
    wavelength from, or None for one without a rest wavelength, of whose lines a fit gives no velocity.
    """
    data = self.viewer.state.reference_data
    known = data is not None and _doppler_rest(data, self.viewer.state.x_att) is not None
    _get_fitter(self, self.fit_function).line_choices = line_choices(data) if known else None
    _profile_settings(self)


ProfileTools._on_settings = _on_settings


def setup():
    for fitter in (
        GaussianConstantFitter,
        TwoGaussiansFitter,
        LorentzianConstantFitter,
        MoffatConstantFitter,
        VoigtConstantFitter,
    ):
        if fitter not in fit_plugin:  # glue_solar.setup() may run more than once
            fit_plugin.add(fitter)
