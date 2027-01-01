"""
The main lines (`lines_of`), a Profile viewer button that labels them, the rest wavelength of a spectral window and
the Doppler velocity from it, as a Profile x unit and top axis.
"""

import math
import os
from functools import cache

import numpy as np
from glue.config import viewer_tool
from glue.core import Subset
from glue.core.data import Data
from glue.core.hub import HubListener
from glue.core.message import DataUpdateMessage
from glue.core.units import SimpleAstropyUnitConverter, UnitConverter
from glue.viewers.common.tool import Tool
from glue.viewers.profile.state import ProfileViewerState
from glue_qt.utils.decorators import messagebox_on_error
from matplotlib.lines import Line2D
from matplotlib.text import Text
from matplotlib.ticker import Locator, MaxNLocator, ScalarFormatter
from matplotlib.transforms import blended_transform_factory
from qtpy import QtWidgets
from qtpy.QtCore import Qt

import astropy.units as u

from glue_solar import describe
from glue_solar.actions import layer_action

__all__ = [
    "ClockTicks",
    "DopplerConverter",
    "LineTool",
    "LinesInRangeTool",
    "VelocityTool",
    "lines_of",
    "main_lines",
    "rest_wavelength",
    "rest_wavelength_iris",
]

_NAMES = {2796.352: "Mg II k", 2803.53: "Mg II h"}  # irispy names both "Mg II"


@cache
def main_lines():
    """irispy's IRIS lines from publications, as (name, vacuum wavelength in Angstrom)."""
    from irispy.lines import get_lines

    lines = get_lines(published_only=True)
    waves = lines["wavelength"].to_value(u.AA).tolist()
    return tuple((_NAMES.get(wave, str(ion)), wave) for ion, wave in zip(lines["ion"], waves, strict=True))


# The lines ground-based telescopes observe, those of DKIST's ViSP, Cryo-NIRSP, DL-NIRSP and VBI and of SST's CRISP
# and CHROMIS, as (name, air and vacuum wavelengths in Angstrom): NIST ASD's observed wavelengths, else its Ritz ones,
# in air up to 2 µm, and in vacuum from its wavenumbers above 1 µm
# (https://physics.nist.gov/PhysRefData/ASD/lines_form.html, 2026-10-28)
GROUND_LINES = (
    ("Ca II K", 3933.66, 3934.77),
    ("Ca II H", 3968.47, 3969.59),
    ("H-beta", 4861.35, 4862.71),
    ("Na I D2", 5889.95095, 5891.583264),
    ("Na I D1", 5895.92424, 5897.558147),
    ("Fe I", 6173.3352, 6175.0435),
    ("Fe I", 6301.5008, 6303.2435),
    ("Fe I", 6302.4932, 6304.2361),
    ("H-alpha", 6562.79, 6564.60),
    ("Fe XI", 7891.8, 7894.0),
    ("Ca II", 8498.02, 8500.35),
    ("Ca II", 8542.09, 8544.44),
    ("Ca II", 8662.14, 8664.52),
    ("Fe XIII", 10746.8, 10749.8),
    ("Fe XIII", 10797.9, 10800.9),
    ("Si I", 10827.091, 10830.057),
    ("He I", 10829.09115, 10832.05748),  # its triplet, Ritz
    ("He I", 10830.25011, 10833.21676),
    ("He I", 10830.33978, 10833.30645),
    ("Si X", 14301.0, 14304.9),  # Ritz
    ("Fe I", 15648.514, 15652.789),
    ("Fe I", 15652.873, 15657.151),
)


def lines_of(data):
    """
    The main lines of ``data``, as (name, wavelength in Angstrom): the ground-based lines (`GROUND_LINES`) in air or
    vacuum as its ``meta['WAVEREF']``, 'Air' or 'Vacuum', says, as DKIST's headers give it, or in air on an SST cube,
    as SSTRED's wavelengths are, else IRIS's (`main_lines`).
    """
    sst = "air" if describe.role(data) == "sst" else ""
    column = {"air": 1, "vacuum": 2}.get(str(data.meta.get("WAVEREF", sst)).lower())
    return main_lines() if column is None else tuple((line[0], line[column]) for line in GROUND_LINES)


MERGE = 0.01  # lines closer than this fraction of the plotted range share a label
KM_S = u.km / u.s


def _icon(name):
    """The file of glue-solar's icon ``name``: glue-qt's toolbar takes a path as a tool's ``icon``."""
    return os.path.join(os.path.dirname(__file__), "icons", f"{name}.png")


def _check(tool):
    """Check the Profile viewer button of ``tool``, a plain tool, while it is ``shown``."""
    action = tool.viewer.toolbar.actions[tool.tool_id]
    action.setCheckable(True)
    action.setChecked(tool.shown)


@viewer_tool
class LineTool(Tool):
    """
    The 'Main lines' button of a Profile viewer plotted against wavelength: it marks and names the main lines
    (`lines_of`) in the plotted range, less those in ``hidden`` and with those in ``labeled``, which 'Lines in this
    range…' fills (see :ref:`Viewer tools <glue_solar_users_guide_viewer_tools_and_windows>`).
    """

    icon = "glue_spectrum"
    tool_id = "solar:lines"
    action_text = "Main lines"
    tool_tip = "Show or hide the main lines: IRIS's, or the ground-based lines on DKIST data and SST cubes"

    def __init__(self, viewer):
        super().__init__(viewer)
        self.shown = True
        self.artists = []
        self.labeled = []  # (name, wavelength in Angstrom) of lines ticked in 'Lines in this range…'
        self.hidden = set()  # the wavelengths of main lines unticked there
        for prop in ("reference_data", "x_att", "x_display_unit", "x_min", "x_max"):
            viewer.state.add_callback(prop, self.refresh)
        self._resized = viewer.figure.canvas.mpl_connect("resize_event", self.refresh)  # the labels' overlaps change
        self.refresh()
        viewer.toolbar_added.connect(lambda: _check(self))

    def activate(self):
        self.shown = not self.shown
        self.refresh()
        _check(self)

    def close(self):
        for prop in ("reference_data", "x_att", "x_display_unit", "x_min", "x_max"):
            self.viewer.state.remove_callback(prop, self.refresh)
        self.viewer.figure.canvas.mpl_disconnect(self._resized)
        super().close()

    def positions(self):
        """Each label and its x, within the plotted range, or none where the x axis is not a wavelength."""
        state = self.viewer.state
        if not self.shown or not _shows_wavelength(state) or None in (state.x_min, state.x_max):
            return []
        data = state.reference_data
        lines = [line for line in lines_of(data) if line[1] not in self.hidden] + self.labeled
        native = u.Unit(data.get_component(state.x_att).units or "Angstrom")
        waves = (np.array([wave for _, wave in lines]) * u.AA).to_value(native)
        x = np.asarray(UnitConverter().to_unit(data, state.x_att, waves, state.x_display_unit), float)
        low, high = sorted((state.x_min, state.x_max))
        labels = []
        for (name, _), at in sorted(zip(lines, x), key=lambda pair: pair[1]):
            if low <= at <= high:
                if labels and at - labels[-1][1][-1] < MERGE * (high - low):
                    if name not in labels[-1][0]:
                        labels[-1][0].append(name)
                    labels[-1][1].append(at)
                else:
                    labels.append(([name], [at]))
        return [(", ".join(names), xs) for names, xs in labels]

    def refresh(self, *_):
        """Draw the lines and names of `positions` in place of those drawn before, no name over another."""
        for artist in self.artists:
            artist.remove()
        self.artists = []
        axes = self.viewer.axes
        transform = blended_transform_factory(axes.transData, axes.transAxes)
        boxes = []  # the labels' extents on screen
        for label, xs in self.positions():
            for at in xs:
                line = Line2D([at, at], [0, 1], transform=transform, color="0.5", linewidth=0.5, zorder=0)
                self.artists.append(axes.add_artist(line))
            text = Text(np.mean(xs), 0.98, label, transform=transform, rotation=90, ha="right", va="top", fontsize=7,
                        color="0.35")
            self.artists.append(axes.add_artist(text))
            box = text.get_window_extent()
            # below the lowest label it would overlap, such as Mg II k's and the triplet's on a narrow panel
            below = [other.y0 for other in boxes if other.x0 < box.x1 and box.x0 < other.x1]
            if below:
                text.set_y(axes.transAxes.inverted().transform((0, min(below) - 2))[1])
                box = text.get_window_extent()
            boxes.append(box)
        self.viewer.figure.canvas.draw_idle()


def _shows_wavelength(state):
    """
    Whether a Profile viewer plots against the one wavelength axis of its reference data, a glue Data, as glue's x unit
    choices check: a path diagram has no ``get_component``.
    """
    data = state.reference_data
    return isinstance(data, Data) and data.coords is not None and _is_wavelength(data, state.x_att)


def _is_wavelength(data, cid):
    """
    Whether ``cid`` is glue's world attribute along the one wavelength axis of ``data``, a length: glue gives axis i
    world axis ``world_n_dim - 1 - i``, another one in a gWCS of more world axes than pixel axes, such as dkist's own,
    whose unit then raised in glue's x_att callback.
    """
    axes = describe.spectral_axes(data)
    if len(axes) != 1 or cid is not data.world_component_ids[min(axes)]:
        return False
    coords = data.coords  # a path diagram's too, which has no get_component
    return u.Unit(coords.world_axis_units[coords.world_n_dim - 1 - min(axes)] or "Angstrom").is_equivalent(u.AA)


_REGIONS = {"Quiet Sun": "quiet_sun", "Active region": "active_region", "Flare": "flare"}


@viewer_tool
class LinesInRangeTool(Tool):
    """
    The 'Lines in this range…' button of a Profile viewer: it lists the lines within the Fit and Collapse range, else
    the plotted range, each ticked while `LineTool` labels it (see
    :ref:`Viewer tools <glue_solar_users_guide_viewer_tools_and_windows>`).
    """

    #: :meta hide-value:
    icon = _icon("solar_lines_in_range")
    tool_id = "solar:lines_in_range"
    action_text = "Lines in this range…"
    tool_tip = "List the lines in the Fit range, else the plotted range: IRIS's strongest first, or ground-based ones"
    dialog = None

    @messagebox_on_error("Could not list the lines")
    def activate(self):
        from irispy.lines import get_lines

        if self.dialog is not None:  # one list per viewer, of the range it was asked for last
            self.dialog.close()
            self.dialog.deleteLater()  # else each press keeps a hidden dialog under the viewer
            self.dialog = None  # not the deleted one, if this press raises
        state = self.viewer.state
        if not _shows_wavelength(state):
            raise ValueError("Plot IRIS data against its wavelength first")
        mode = self.viewer.toolbar.tools["profile-analysis"]._profile_tools.rng_mode
        ends = mode.state.x_range if mode.active and None not in mode.state.x_range else (state.x_min, state.x_max)
        data = state.reference_data
        native = u.Unit(data.get_component(state.x_att).units or "Angstrom")
        ends = UnitConverter().to_native(data, state.x_att, np.array(ends, float), state.x_display_unit) * native
        low, high = sorted(ends.to_value(u.AA))
        ours = lines_of(data)
        iris = ours is main_lines()
        title = (
            f"{'IRIS' if iris else 'SST' if describe.role(data) == 'sst' else 'DKIST'} lines in {low:.2f}–{high:.2f} Å"
        )
        self.dialog = dialog = QtWidgets.QDialog(self.viewer, windowTitle=title)
        region, abundance, listing = QtWidgets.QComboBox(), QtWidgets.QComboBox(), QtWidgets.QListWidget()
        region.addItems(_REGIONS)
        abundance.addItems(["Coronal", "Photospheric"])
        layout = QtWidgets.QFormLayout(dialog)
        if iris:  # the ground-based lines have no strengths
            layout.addRow("Strongest in", region)
            layout.addRow("Abundances", abundance)
        layout.addRow(listing)

        lines, main = self.viewer.toolbar.tools[LineTool.tool_id], {wave for _, wave in ours}

        def fill(*_):
            listing.clear()
            if iris:
                model = _REGIONS[region.currentText()], abundance.currentText().lower()
                catalog = get_lines([low, high] * u.AA, region=model[0], abundance=model[1], min_strength=0)
                strengths = np.asarray(catalog["strength_{}_{}".format(*model)], float)
                rows = zip(catalog["ion"], catalog["wavelength"].to_value(u.AA).tolist(), strengths)
            else:  # irispy's catalog is of IRIS's wavelengths only
                rows = [(name, wave, -1) for name, wave in ours if low <= wave <= high]
            for ion, wave, strength in rows:
                item = QtWidgets.QListWidgetItem(f"{ion} {wave:.3f} Å" + (f", {strength:.2g}" if strength >= 0 else ""))
                item.setData(Qt.UserRole, (str(ion), wave))
                shown = wave not in lines.hidden if wave in main else (str(ion), wave) in lines.labeled
                item.setCheckState(Qt.Checked if shown else Qt.Unchecked)  # before it is listed: no itemChanged
                listing.addItem(item)

        def tick(item):
            line, on = item.data(Qt.UserRole), item.checkState() == Qt.Checked
            if line[1] in main:
                (lines.hidden.discard if on else lines.hidden.add)(line[1])
            elif on:
                lines.labeled.append(line)
            elif line in lines.labeled:  # not when the catalog lists it twice, as a multiplet's components
                lines.labeled.remove(line)
            lines.shown = True
            lines.refresh()
            _check(lines)

        region.currentTextChanged.connect(fill)
        abundance.currentTextChanged.connect(fill)
        listing.itemChanged.connect(tick)
        fill()
        dialog.show()


def _within(data):
    """The main lines within the wavelengths of ``data``, which has one wavelength axis, as (name, wavelength)."""
    wavelengths, _ = describe.wavelengths(data)
    return [(name, wave) for name, wave in lines_of(data) if np.nanmin(wavelengths) <= wave <= np.nanmax(wavelengths)]


def line_choices(data):
    """The main lines within the wavelengths of ``data`` for a rest wavelength's list, as {'C II 1334.5326': 1334.5326}."""
    return {f"{name} {wave}": wave for name, wave in _within(data)}


def rest_wavelength(data):
    """
    The rest wavelength of the line in ``data``, in Angstrom, or None: ``meta['rest_wavelength']`` where set,
    else the one main line within its wavelengths (`lines_of`) or, of several, the one of the window's own ion (C I
    1355.85 is nearer 1356 than O I 1355.60) nearest the wavelength its window is named for, such as 2796 in Mg II k
    2796, or a DKIST dataset's ``WAVEBAND`` and ``LINEWAV``, such as He I 1083.0 nm in 'He I (1083.0 nm)', or an SST
    cube's line core, if within 1 Å; never the window's TWAVE, which is not the line's.
    """
    if data.meta.get("rest_wavelength") is not None:
        return float(data.meta["rest_wavelength"])
    if len(describe.spectral_axes(data)) != 1:
        return None
    within = _within(data)
    if len(within) > 1:
        dkist = "LINEWAV" in data.meta
        title = str(data.meta.get("WAVEBAND") if dkist else describe.window(data)[0])
        try:
            if describe.role(data) == "sst":  # its line core's, the tuning `sst_data` takes at its line
                named = describe.wavelengths(data)[0][data.coords.core]
            else:
                named = float(data.meta["LINEWAV"]) * 10 if dkist else float(title.split()[-1])  # DKIST's in nm
        except (IndexError, ValueError):  # no name, or no wavelength in it
            return None
        within = [line for line in within if title.startswith(f"{line[0]} ")] or within
        nearest = min((wave for _, wave in within), key=lambda wave: abs(wave - named))
        return nearest if abs(nearest - named) <= 1 else None
    return within[0][1] if within else None


def _doppler_rest(data, cid):
    """The `rest_wavelength` of ``data``, or of a subset's data, where ``cid`` is its wavelength, else None."""
    data = data.data if isinstance(data, Subset) else data
    return rest_wavelength(data) if _is_wavelength(data, cid) else None


class DopplerConverter(SimpleAstropyUnitConverter):
    """
    glue's own unit converter, with `VELOCITY` too for the wavelength of data with a `rest_wavelength`: the optical
    Doppler velocity from it, c (λ / rest - 1). glue-solar makes it glue's 'default' converter, so a Profile viewer
    offers it as an x unit, after the lengths; data without a rest wavelength get the lengths only. IRIS counts keep
    their own unit, the one the fits and maps are in.
    """

    VELOCITY = KM_S.to_string()  # 'km / s', as glue lists units

    def equivalent_units(self, data, cid, units):
        if "DN_IRIS_" in units:  # a line's integrated intensity too, in Angstrom DN_IRIS_FUV
            return [units]
        units = list(super().equivalent_units(data, cid, units))
        return units if _doppler_rest(data, cid) is None else [*units, self.VELOCITY]

    def to_unit(self, data, cid, values, original_units, target_units):
        # they convert through photons, which would draw a NUV window beside an FUV one at 4.5 times its counts
        if "DN_IRIS_" in original_units:
            raise u.UnitConversionError(f"{original_units} is shown in no other unit, not in {target_units}")
        try:
            return super().to_unit(data, cid, values, original_units, target_units)
        except u.UnitConversionError:  # a wavelength to or from km / s
            rest = _doppler_rest(data, cid)
            if rest is None:
                raise
            return (values * u.Unit(original_units)).to_value(target_units, u.doppler_optical(rest * u.AA))


def _room(axis, width=5):
    """
    How many tick labels fit side by side on the x axis ``axis``, each with ``width`` times its height: 5 for one such as
    '2797.5' or '17:05:30'. matplotlib gives them 3.
    """
    return max(axis.get_tick_space() * 3 // width, 1)


class _FewTicks(MaxNLocator):
    """matplotlib's own ticks, no more than have `_room`, and two at least from where a step half as long still fits."""

    def __init__(self):
        super().__init__(steps=[1, 2, 2.5, 5, 10])

    def __call__(self):
        room = _room(self.axis)
        self.set_params(nbins=min(room, 9), min_n_ticks=1 if room < 3 else 2)
        return super().__call__()


# the seconds between two of a clock's ticks
_CLOCK = (1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200)


class ClockTicks(Locator):
    """
    Ticks at whole clock times, as many as have `_room`, and their labels, such as '17:05' (`text`), for an x axis of
    ``unit`` seconds from ``start``, in seconds since 1970: by default, matplotlib's days.
    """

    def __init__(self, unit=86400, start=0):
        self.unit, self.start = unit, start

    def __call__(self):
        low, high = np.sort(self.axis.get_view_interval()) * self.unit + self.start
        minutes = _room(self.axis, 4)  # shorter labels
        fits = (step for step in _CLOCK if (high - low) / step <= (minutes if step >= 60 else _room(self.axis)))
        self.step = next(fits, 86400 * math.ceil((high - low) / minutes / 86400))
        times = np.arange(math.ceil(low / self.step), high // self.step + 1) * self.step
        return (times - self.start) / self.unit

    def text(self, value, _position):
        """The label of the tick at ``value``: its clock time, with seconds between close ticks, or midnight's date."""
        time = str(np.datetime64(round(value * self.unit + self.start), "s"))
        if time[11:] == "00:00:00":  # the day it starts, as the axis's label names the first alone
            return time[5:10]
        return time[11 : 19 if self.step < 60 else 16]


@viewer_tool
class VelocityTool(Tool, HubListener):
    """
    The 'Velocity axis' button of a Profile viewer: a top axis of the Doppler velocity (`DopplerConverter`) from the
    `rest_wavelength` of its data, while its x axis is their wavelength in a length unit; it also gives glue's axes
    their units, in labels that fit a small panel (see :ref:`Viewer tools <glue_solar_users_guide_viewer_tools_and_windows>`).
    """

    #: :meta hide-value:
    icon = _icon("solar_velocity_axis")
    tool_id = "solar:velocity"
    action_text = "Velocity axis"
    tool_tip = "Show or hide a top axis of the Doppler velocity from the rest wavelength"

    WATCHED = ("reference_data", "x_att", "x_display_unit", "x_axislabel_size", "x_ticklabel_size")
    # after glue's own x label, which these reset
    LABELED = ("reference_data", "x_att", "x_display_unit", "y_display_unit", "normalize")
    TICKED = ("reference_data", "x_att", "x_display_unit", "x_log")

    def __init__(self, viewer):
        super().__init__(viewer)
        self.shown = False
        self.axis = None
        self._rest = None  # the rest wavelength `refresh` last took
        for prop in self.WATCHED:
            viewer.state.add_callback(prop, self.refresh)
        for prop in self.LABELED:
            viewer.state.add_callback(prop, self._label_x)
        for prop in self.TICKED:
            viewer.state.add_callback(prop, self._tick_x)
        self._shown = None  # the layers and attributes `_unit_y` last saw
        viewer.state.add_callback("layers", self._unit_y)  # after glue's own y unit choices
        self._label_x()
        self._unit_y()
        self._tick_x()
        viewer.axes.yaxis.label.set_wrap(True)  # 'Data values [DN_IRIS_NUV]' is longer than a quicklook's row is high
        self._hub = viewer.session.hub
        self._hub.subscribe(self, DataUpdateMessage, handler=self._rest_changed, filter=self._is_reference_meta)
        viewer.destroyed.connect(self._forget)  # also for a viewer torn down without closing its tools
        viewer.toolbar_added.connect(self.refresh)

    def activate(self):
        self.shown = not self.shown
        self.refresh()

    def close(self):
        self._forget()
        for prop in self.WATCHED:
            self.viewer.state.remove_callback(prop, self.refresh)
        for prop in self.LABELED:
            self.viewer.state.remove_callback(prop, self._label_x)
        for prop in self.TICKED:
            self.viewer.state.remove_callback(prop, self._tick_x)
        self.viewer.state.remove_callback("layers", self._unit_y)
        super().close()

    def _forget(self, *_):
        self._hub.unsubscribe_all(self)

    def _first_time(self):
        """The time at the first pixel of data along a time x axis, such as an SST cube's scans, else None."""
        state = self.viewer.state
        data, unit = state.reference_data, u.Unit(state.x_display_unit or "", parse_strict="silent")
        if not (isinstance(data, Data) and unit.is_equivalent(u.s) and data.find_component_id("Time")):
            return None
        time = np.asarray(data[data.find_component_id("Time"), (0,) * data.ndim])
        return time if time.dtype.kind == "M" and not np.isnat(time) else None

    def _tick_x(self, *_):
        """Few enough x ticks, along time clock times in place of the seconds since a cube's reference time."""
        state, axis, time = self.viewer.state, self.viewer.axes.xaxis, self._first_time()
        if time is not None:
            self._label_x()  # of the clock's day, or of a logarithmic axis's unit
        if state.x_log:
            return  # matplotlib's
        ticks, text = _FewTicks(), ScalarFormatter(useOffset=False)  # a narrow window's wavelengths in full
        if time is not None:
            data, cid = state.reference_data, state.x_att
            seconds = data[cid, (0,) * data.ndim] * u.Unit(data.get_component(cid).units).to(u.s)
            start = time.astype("datetime64[us]").astype(float) / 1e6 - seconds
            ticks = ClockTicks(u.Unit(state.x_display_unit).to(u.s), start)
            text = ticks.text
        axis.set_major_locator(ticks)
        axis.set_major_formatter(text)

    def _label_x(self, *_):
        """
        glue's x label with its display unit, which glue leaves out, such as 'Wavelength [Angstrom]', and in km / s
        the top axis's, such as 'Velocity from 2796.352 Å [km / s]'; along time, unless logarithmic, the day the clock
        times start.
        """
        state, time = self.viewer.state, self._first_time()
        if time is not None and not state.x_log:
            state.x_axislabel = f"Time from {np.datetime_as_string(time, unit='D')}"
        elif state.x_att is not None and state.x_display_unit:
            velocity = state.x_display_unit == DopplerConverter.VELOCITY and state.reference_data is not None
            rest = _doppler_rest(state.reference_data, state.x_att) if velocity else None
            quantity = state.x_att.label if rest is None else f"Velocity from {rest} Å"
            state.x_axislabel = f"{quantity} [{state.x_display_unit}]"

    def _unit_y(self, *_):
        """
        The layers' one unit as the y display unit, so glue labels the axis 'Data values [DN / s]', as their data or
        attributes change and while it is glue's 'Native units'; glue offers the units of its Data layers only. Of
        several units that do not convert to the one shown, such as DN and DN / s, glue's 'Native units': it cannot draw
        one layer in another's.
        """
        if self.viewer is None:  # closed by an earlier callback of the same change, glue's layer-artist sync
            return
        state = self.viewer.state
        shown = [(id(layer.layer), id(layer.attribute)) for layer in state.layers]  # as glue checks them
        if shown == self._shown:
            return
        self._shown = shown
        layers = [(layer.layer.data, layer.attribute) for layer in state.layers]
        # glue's own data only, not a path diagram's
        layers = [(data, att) for data, att in layers if isinstance(data, Data) and att is not None]
        units = {data.get_component(att).units for data, att in layers} - {"", None}
        if len(units) > 1:
            try:
                for data, att in layers:
                    UnitConverter().to_unit(data, att, 1.0, state.y_display_unit)
            except ValueError:  # astropy's UnitConversionError, or of a unit it does not know
                state.y_display_unit = None
        elif state.y_display_unit is None and units:
            [unit] = units
            if unit in ProfileViewerState.y_display_unit.get_choices(state):
                limits = state.y_min, state.y_max
                state.y_display_unit = unit
                if any(layer.viewer_state is None for layer in state.layers):
                    # a session's layers, not yet the viewer's: glue has no profile to set the range from, and takes 0 to 1
                    state.y_min, state.y_max = limits

    def _is_reference_meta(self, message):
        return message.attribute == "meta" and message.sender is self.viewer.state.reference_data

    def _rest_changed(self, message):
        state = self.viewer.state
        if state.x_att is None:
            return
        unit, rest = state.x_display_unit, _doppler_rest(state.reference_data, state.x_att)
        velocity = unit == DopplerConverter.VELOCITY
        if velocity and rest != self._rest and None not in (rest, self._rest, state.x_min, state.x_max):
            # the velocities from the new one of the wavelengths shown, which stay in view
            shown = (np.array([state.x_min, state.x_max]) * KM_S).to(u.AA, u.doppler_optical(self._rest * u.AA))
            state.x_min, state.x_max = shown.to_value(KM_S, u.doppler_optical(rest * u.AA))
        lost = velocity and rest is None
        if lost:  # glue cannot convert the x range from km / s now
            state._previous_x_att = None
        state._update_x_display_unit_choices()  # glue's own, which sets the data's unit
        if lost:
            state._reset_x_limits()
        elif unit in ProfileViewerState.x_display_unit.get_choices(state):
            state.x_display_unit = unit  # glue converts the x range and redraws the profiles
        self.refresh()

    def refresh(self, *_):
        """Draw the top axis from the data's rest wavelength as it is now, or remove it where it has no place."""
        state, axes = self.viewer.state, self.viewer.axes
        rest = None if state.reference_data is None else _doppler_rest(state.reference_data, state.x_att)
        self._rest = rest
        if self.tool_id in self.viewer.toolbar.actions:  # once glue-qt has added the button
            _check(self)
            self.viewer.toolbar.actions[self.tool_id].setEnabled(rest is not None)
        if not (self.shown and state.x_display_unit and u.Unit(state.x_display_unit).is_equivalent(u.AA)):
            rest = None
        if rest is None and self.axis is None:
            return
        if rest is None:
            self.axis.remove()
            self.axis = None
            axes.resizer.margins = self.margins
        else:
            unit, doppler = u.Unit(state.x_display_unit), u.doppler_optical(rest * u.AA)
            functions = (lambda x: (x * unit).to_value(KM_S, doppler), lambda v: (v * KM_S).to_value(unit, doppler))
            if self.axis is None:
                self.margins = axes.resizer.margins
                axes.resizer.margins = [*self.margins[:3], 0.5]  # glue's bottom margin, for the ticks and label
                self.axis = axes.secondary_xaxis("top", functions=functions)
            else:
                self.axis.set_functions(functions)
            self.axis.set_xlabel(f"Velocity from {rest} Å [{DopplerConverter.VELOCITY}]", size=state.x_axislabel_size)
            self.axis.tick_params(labelsize=state.x_ticklabel_size)
        axes.resizer.on_resize(None)  # also draws


def _wavelength(text, data):
    """``text``, typed in Angstrom, as a float within the wavelengths of ``data``; raises why for one that is not."""
    try:
        value = float(text)
    except ValueError:
        raise ValueError(f"'{text}' is not a wavelength in Angstrom, such as 1402.77.") from None
    wavelengths, _ = describe.wavelengths(data)
    first, last = np.nanmin(wavelengths), np.nanmax(wavelengths)
    if not first <= value <= last:
        raise ValueError(f"{text} Å is outside {data.label} ({first:.2f} to {last:.2f} Å).")
    return value


def _check_wavelength(data):
    """Raise why ``data`` has not one wavelength axis."""
    if len(describe.spectral_axes(data)) != 1:
        raise ValueError(f"{data.label} has no wavelength axis.")


@layer_action(
    "Set rest wavelength…",
    single=True,
    data=True,
    check=_check_wavelength,
    tooltip="Set the rest wavelength of the line in this spectral window, which the line dialogs start from",
)
@messagebox_on_error("Could not set the rest wavelength")
def rest_wavelength_iris(data, data_collection):
    """
    Set ``meta['rest_wavelength']`` of ``data`` to a main line picked or a wavelength typed, or remove it for none.
    """
    _check_wavelength(data)
    choices = line_choices(data)
    rest = rest_wavelength(data)
    shown = next((text for text, wave in choices.items() if wave == rest), "" if rest is None else str(rest))
    items = list(choices) if shown in choices else [shown, *choices]
    title, label = f"Rest wavelength of {data.label}", "Rest wavelength [Å], blank for the main line's:"
    text, ok = QtWidgets.QInputDialog.getItem(
        QtWidgets.QApplication.activeWindow(), title, label, items, items.index(shown), True
    )
    text = text.strip()
    if ok and text:
        data.meta["rest_wavelength"] = choices[text] if text in choices else _wavelength(text, data)
    elif ok:
        data.meta.pop("rest_wavelength", None)
    if ok:
        data.broadcast("meta")  # for the Profile viewers' velocities (`VelocityTool`)
