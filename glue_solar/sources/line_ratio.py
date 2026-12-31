"""
'Line ratio diagnostic…': a quantity such as log n_e or log T, mapped by irispy from the ratio of two maps on the
same grid, as a new dataset; from a table, or from CHIANTI's O IV ratio through fiasco.
"""

import os

import numpy as np
from glue.core.component import Component
from glue.core.data import Data
from glue_qt.utils.decorators import messagebox_on_error
from qtpy import QtWidgets

import astropy.units as u
from astropy.io import ascii
from astropy.utils.data import get_readable_fileobj

from glue_solar import describe
from glue_solar.glue_patches import layer_action
from glue_solar.sources import analysis
from glue_solar.sources.dkist import DKISTData
from glue_solar.sources.loaders.iris import one_observer

__all__ = ["line_ratio", "line_ratio_iris", "o_iv_density"]

# The names the dialog offers for the quantity, the first column of the theoretical ratio table, or one typed
QUANTITIES = ("log n_e", "log T")
# The dialog's preset: O IV's lines at CHIANTI's wavelengths in Angstrom, as in irispy's O IV example, and their ratio
# on electron densities in cm^-3, 0.1 dex apart, from and to those typed, at first log n_e 8 to 13, at the temperature
# typed, about O IV's, at first log T 5.15, its formation temperature
O_IV = "O IV 1399.8/1401.2 (CHIANTI, fiasco)"
O_IV_LINES = (1399.780, 1401.157)
LOG_DENSITIES = (8.0, 13.0)
LOG_TEMPERATURE = 5.15
LOG_TEMPERATURES = (4.5, 6.0)


def _same_grid(a, b):
    """Whether datasets ``a`` and ``b`` have one shape, and at every pixel the same world coordinates from one observer."""
    if a.shape != b.shape:
        return False
    if a.coords is b.coords:  # the same dataset, or maps made from it
        return True
    if a.coords is None or b.coords is None:
        return False
    for name in ("world_axis_units", "world_axis_physical_types"):
        if list(getattr(a.coords, name)) != list(getattr(b.coords, name)):
            return False
    if not one_observer(a, b):
        return False
    pixels = np.indices(a.shape)[::-1]  # in the WCS's order
    worlds = (data.coords.pixel_to_world_values(*pixels) for data in (a, b))
    # within 1e-6 of a degree, arcsec or second: allclose's own tolerance grows with the longitude, to 13" at 360 deg
    return np.allclose(*worlds, rtol=0, atol=1e-6, equal_nan=True)


def line_ratio(numerator, denominator, quantity, ratio, name=QUANTITIES[0]):
    """
    ``name`` from the ratio of ``numerator`` to ``denominator``, two components in the same unit on the same grid,
    mapped by irispy's `~irispy.utils.density.density_diagnostic` on the theoretical ``ratio`` at each ``quantity``,
    as one dataset on that grid.

    Its components are ``ratio``, NaN where the denominator is 0, and ``name``, interpolated linearly in ``quantity``,
    NaN where the ratio is missing or outside the theoretical one, and the numerator's ``Time``, if any. ``meta`` holds
    the numerator's ``OBSID`` and ``STARTOBS``, ``ratio_numerator`` and ``ratio_denominator``, each
    ``<dataset label>: <component label>``, and ``ratio_curve``, the points of the theoretical ratio as text.

    Parameters
    ----------
    numerator, denominator : `~glue.core.component_id.ComponentID`
        The intensities, such as the ``intensity`` of two line moments maps.
    quantity : array-like or `~astropy.units.Quantity`
        The quantity at which ``ratio`` is sampled, such as log10 of the electron density in cm^-3, strictly increasing
        or decreasing.
    ratio : array-like
        The theoretical ratio of the numerator's line to the denominator's, monotonic in ``quantity``.
    name : str
        The quantity's component label.

    Raises
    ------
    ValueError
        For components on different grids or in different units, a ``ratio`` irispy cannot map from, or a ``name`` of the
        dataset's other components.
    """
    from irispy.utils.density import density_diagnostic

    if name.lower() in ("ratio", "time"):  # a FITS file's extensions have them in capitals
        raise ValueError(f"{name} names another component of the map: give the quantity another name.")
    # a table's blank cells, which astropy reads as masked with 0 beneath
    quantity, ratio = (x.astype(float).filled(np.nan) if np.ma.isMaskedArray(x) else x for x in (quantity, ratio))
    ratio = u.Quantity(ratio, u.one, dtype=float).value
    known = np.isfinite(ratio)  # irispy drops the rows without a ratio or a quantity
    if np.shape(quantity) == ratio.shape:  # else irispy says that they differ
        known &= np.isfinite(u.Quantity(quantity).value)
    at = ratio[known]
    if (np.diff(at) == 0).any():  # irispy refuses a repeated ratio, as rounded tables have: part them by rounding errors
        ratio[known] = at + np.sign(at[-1] - at[0]) * np.arange(at.size) * np.spacing(np.abs(at).max())

    def mapped(over, under):
        result = density_diagnostic(over, under, quantity, ratio)
        return result["ratio"].value, result["density"], (u.Quantity(quantity).value[known], at)

    return _map(numerator, denominator, name, mapped)


def _o_iv_grid(log_densities, log_temperature):
    """
    The electron densities, in cm^-3, from and to ``log_densities``, 0.1 dex apart, and the temperature, in K, of
    ``log_temperature`` that `o_iv_density` takes; raises why for densities that do not increase or a temperature
    outside `LOG_TEMPERATURES`.
    """
    low, high = log_densities
    if not low < high:
        raise ValueError(f"The densities, from log n_e {low:g} to {high:g}, do not increase.")
    bounds = LOG_TEMPERATURES
    if not bounds[0] <= log_temperature <= bounds[1]:
        raise ValueError(
            f"log T {log_temperature:g} is outside fiasco's O IV temperatures, {bounds[0]:g} to {bounds[1]:g}."
        )
    return np.logspace(low, high, max(2, round((high - low) * 10) + 1)) * u.cm**-3, 10**log_temperature * u.K


def _o_iv_curve(densities, temperature):
    """
    CHIANTI's ratio of `O_IV_LINES` at ``temperature`` by fiasco, on the longest stretch of ``densities`` where it only
    rises or only falls, as irispy takes it, and those densities.
    """
    import fiasco

    # ask_before: else fiasco asks on stdin; show_progress: its build's progress bar fails on a worker in a terminal
    ion = fiasco.Ion("O IV", [temperature.to_value(u.K)] * u.K, ask_before=False, show_progress=False)
    # CHIANTI has no two-ion data for O IV, as fiasco warns
    contribution = ion.contribution_function(densities, use_two_ion_model=False)[0]
    lines = ion.transitions.wavelength[ion.transitions.is_bound_bound]
    # each line its transitions within 0.02 Å, as in irispy's O IV example: 1401.157 Å is two, a blend
    over, under = (contribution[:, np.abs(lines - line * u.AA) <= 0.02 * u.AA].sum(axis=-1) for line in O_IV_LINES)
    ratio = (over / under).to_value(u.one)
    # it falls below about log n_e 7.3, rises, and falls again above 13, from 12.8 at log T 6
    turns = np.flatnonzero(np.diff(np.sign(np.diff(ratio)))) + 1
    ends = [0, *turns, ratio.size - 1]
    start = int(np.argmax(np.diff(ends)))
    rising = slice(ends[start], ends[start + 1] + 1)
    return densities[rising], ratio[rising]


def o_iv_density(numerator, denominator, log_densities=LOG_DENSITIES, log_temperature=LOG_TEMPERATURE):
    """
    ``log n_e`` from the ratio of ``numerator``, O IV 1399.8 Å, to ``denominator``, O IV 1401.2 Å, two components in
    the same unit on the same grid, by irispy's `~irispy.utils.density.density_diagnostic` on CHIANTI's ratio, which
    fiasco computes on electron densities from and to ``log_densities``, 10^8 to 10^13 cm^-3 unless changed, 0.1 dex
    apart, at ``log_temperature``, O IV's formation temperature, 5.15, unless changed, as one dataset on that grid, as
    `line_ratio`'s; its ``meta`` holds ``ratio_preset`` too, with ``ratio_log_n_e`` and ``ratio_log_t``, the densities
    and temperature. Where the ratio turns within those densities, as below 10^7.5 and above 10^12.8 cm^-3, the
    longest stretch where it only rises or only falls is taken, and ``log n_e`` is NaN off it.

    fiasco (``pip install 'glue-solar[density]'``) downloads and builds the CHIANTI database on
    its first use, in ``~/.fiasco`` or where its ``~/.fiasco/fiascorc`` says.

    Raises
    ------
    ValueError
        For components on different grids or in different units, densities that do not increase, or a temperature
        outside log T 4.5 to 6.
    """
    from irispy.utils.density import density_diagnostic

    grid = _o_iv_grid(log_densities, log_temperature)

    def mapped(over, under):
        densities, ratio = _o_iv_curve(*grid)
        result = density_diagnostic(over, under, densities, ratio)
        log_n_e, points = (np.log10(x.to_value(u.cm**-3)) for x in (result["density"], densities))
        return result["ratio"].value, u.Quantity(log_n_e), (points, ratio)

    result = _map(numerator, denominator, QUANTITIES[0], mapped)
    result.meta.update(ratio_preset=O_IV, ratio_log_n_e=tuple(log_densities), ratio_log_t=log_temperature)
    return result


def _names(numerator, denominator):
    """The names of the two components in `_map`'s ``meta``; raises why for others than of one grid and one unit."""
    top, bottom = numerator.parent, denominator.parent
    if not _same_grid(top, bottom):
        raise ValueError(f"{top.label} and {bottom.label} are not on the same grid.")
    names = [f"{cid.parent.label}: {cid.label}" for cid in (numerator, denominator)]
    units = [cid.parent.get_component(cid).units for cid in (numerator, denominator)]
    if units[0] != units[1]:
        raise ValueError(f"{names[0]} is in '{units[0]}' but {names[1]} in '{units[1]}'.")
    return names


def _map(numerator, denominator, name, mapped):
    """
    The dataset of `line_ratio`, with ``mapped(numerator values, denominator values)`` giving its ratio, ``name`` and the
    curve's points, the quantity and the theoretical ratio at each.
    """
    names, top, bottom = _names(numerator, denominator), numerator.parent, denominator.parent
    observed, quantity, points = mapped(top[numerator], bottom[denominator])
    points = "; ".join(f"{at:.9g} {ratio:.9g}" for at, ratio in zip(*points))
    result = Data(label=f"{top.label} / {bottom.label} {name}", coords=top.coords)
    result.meta = {key: top.meta[key] for key in ("OBSID", "STARTOBS") if key in top.meta}
    result.meta.update(
        ratio_numerator=names[0], ratio_denominator=names[1], ratio_curve=f"{name} and the ratio at it: {points}"
    )
    result.add_component(Component(observed), "ratio")
    result.add_component(Component(quantity.value, units=str(quantity.unit)), name)
    if (time := top.find_component_id("Time")) is not None:  # an analysis's, last as there
        result.add_component(top[time], "Time")
    return result


def _has_fiasco():
    """Whether fiasco, which computes the O IV preset's ratio, is installed."""
    try:
        import fiasco  # noqa: F401
    except ImportError:
        return False
    return True


def _numbers(datasets):
    """The numerical components of ``datasets``, all but a map's ``Time``."""
    return [cid for data in datasets for cid in data.main_components if data.get_kind(cid) == "numerical"]


def _ask(datasets):
    """
    The `line_ratio` of the numerator and denominator picked among the components of ``datasets``, on the theoretical
    ratio table typed, or for the `O_IV` preset what `o_iv_density` takes: the two and the typed densities and
    temperature; or None for Cancel.
    """
    dialog, form = analysis.form("Line ratio diagnostic")
    cids = _numbers(datasets)
    intensities = [index for index, cid in enumerate(cids) if cid.label == "intensity"]
    boxes = []
    for side, index in zip(("numerator", "denominator"), intensities if len(intensities) > 1 else (0, 1)):
        box = QtWidgets.QComboBox(objectName=side)
        for cid in cids:
            box.addItem(f"{cid.parent.label}: {cid.label}", cid)
        box.setCurrentIndex(index)
        form.addRow(f"{side.capitalize()}:", box)
        boxes.append(box)
    table = QtWidgets.QLineEdit(objectName="table", placeholderText="columns: the quantity, the ratio")
    browse = QtWidgets.QPushButton("Browse…", objectName="browse")
    browse.clicked.connect(
        lambda: table.setText(
            QtWidgets.QFileDialog.getOpenFileName(dialog, "Theoretical ratio table")[0] or table.text()
        )
    )
    row = QtWidgets.QHBoxLayout()
    row.addWidget(table)
    row.addWidget(browse)
    form.addRow("Ratio table:", row)
    quantity = QtWidgets.QComboBox(objectName="quantity", editable=True)
    quantity.addItems(QUANTITIES)
    preset = QtWidgets.QCheckBox(O_IV, objectName="preset")
    # its densities, in log10 cm^-3, 0.1 apart, and temperature, in log10 K, within fiasco's O IV temperatures
    densities = [
        QtWidgets.QDoubleSpinBox(objectName=name, decimals=1, minimum=6, maximum=16, singleStep=0.1)
        for name in ("from", "to")
    ]
    temperature = QtWidgets.QDoubleSpinBox(objectName="log T", decimals=2, minimum=4.5, maximum=6, singleStep=0.05)
    for box, value in zip((*densities, temperature), (*LOG_DENSITIES, LOG_TEMPERATURE)):
        box.setValue(value)
        box.setEnabled(False)  # until the preset is ticked
        preset.toggled.connect(box.setEnabled)
    preset.toggled.connect(lambda on: [widget.setDisabled(on) for widget in (table, browse, quantity)])
    if _has_fiasco():  # imports fiasco, at the first dialog rather than at the plugin's load
        preset.setToolTip("log n_e from irispy's density_diagnostic, in place of a table")
    else:
        preset.setEnabled(False)
        preset.setToolTip("Needs fiasco: pip install 'glue-solar[density]'")
    form.addRow("Or:", preset)
    form.addRow("Densities from [log cm⁻³]:", densities[0])
    form.addRow("Densities to [log cm⁻³]:", densities[1])
    form.addRow("Temperature [log K]:", temperature)
    form.addRow("Quantity:", quantity)

    def read():
        picked = boxes[0].currentData(), boxes[1].currentData()
        if preset.isChecked():
            typed = tuple(box.value() for box in densities), temperature.value()
            _names(*picked)
            _o_iv_grid(*typed)
            return *picked, *typed
        path, name = table.text().strip(), quantity.currentText().strip()
        if not path or not name:
            raise ValueError("Pick a ratio table and name its quantity.")
        with get_readable_fileobj(os.path.expanduser(path)) as file:
            # without the # comments, as astropy takes one of as many words as there are columns for the header line
            curve = ascii.read([line for line in file if not line.lstrip().startswith("#")])
        if len(curve.colnames) < 2:
            raise ValueError(f"{path} is not a table of two columns: the quantity and the theoretical ratio.")
        result = line_ratio(*picked, curve.columns[0], curve.columns[1], name)
        result.meta["ratio_table"] = path
        return result

    return analysis.accepted(dialog, form, read)


def _maps(layers):
    """
    The maps of ``layers``, 2-D or a stack's (scan, step, slit), not loaded cubes, such as DKIST images, whose two
    components are their values and exposure times; raise why they do not hold two components between them.
    """
    datasets = [
        layer
        for layer in layers
        if isinstance(layer, Data)
        and not isinstance(layer, DKISTData)
        and (layer.ndim == 2 or (layer.ndim == 3 and describe.role(layer) is None))
    ]
    if len(_numbers(datasets)) < 2:
        raise ValueError("Select two maps on the same grid, such as the line moments of two lines.")
    return datasets


@layer_action(
    "Line ratio diagnostic…",
    single=False,
    check=_maps,
    tooltip="Add a quantity such as log n_e mapped by irispy from the ratio of two maps on the same grid",
)
@messagebox_on_error("Could not map the line ratio")
def line_ratio_iris(layers, data_collection):
    """
    Add the `line_ratio`, on a table, of two components picked among the maps of ``layers``, or their `o_iv_density`,
    the latter computed in the background.
    """
    asked = _ask(_maps(layers))
    if asked is None:
        return
    if not isinstance(asked, Data):  # the O IV preset
        import fiasco

        first = "" if fiasco.defaults["hdf5_dbase_root"].is_file() else "; fiasco first builds CHIANTI, for minutes"
        text, title = f"Mapping the O IV density{first}…", "Could not map the line ratio"
        analysis.start(data_collection, text, title, o_iv_density, *asked, view=True)
        return
    analysis._add(data_collection, analysis._application(data_collection), None, None, True, None, asked)
