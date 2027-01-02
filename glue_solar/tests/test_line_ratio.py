"""
'Line ratio diagnostic…', on line moments of irispy's test raster and on synthetic maps: what glue gets of
irispy's calculate_density, on a table and on a stand-in for fiasco, which CI does not install.
"""

import sys
from types import SimpleNamespace

import numpy as np
import pytest
from glue.core import Data
from glue.core.component import Component
from glue.core.data_factories import load_data
from irispy.density import calculate_density
from qtpy import QtWidgets

import astropy.units as u
from astropy.table import MaskedColumn
from astropy.wcs import WCS

from glue_solar.conftest import SCAN, find_irispy_test_file
from glue_solar.linking import keep_hpc_linked, link_hpc
from glue_solar.sources import analysis
from glue_solar.sources.line_ratio import O_IV, line_ratio, o_iv_density
from glue_solar.sources.loaders.iris import raster_data
from glue_solar.sources.moments import line_moments
from glue_solar.tests.helpers import press_ok, refused
from glue_solar.tests.test_dkist import small_visp, small_visp_dated_2044

ACTION = "Line ratio diagnostic…"
# A synthetic theoretical ratio, increasing with log10 n_e in cm^-3
LOG_NE = np.linspace(9, 13, 41)
CURVE = 0.15 + 0.3 / (1 + np.exp(4 * (11 - LOG_NE)))
# The O IV preset's densities before it took typed ones, in cm^-3
DENSITIES = np.logspace(8, 13, 51)


@pytest.fixture
def table(tmp_path):
    """A text table of the synthetic curve, with a # header."""
    path = tmp_path / "ratio.txt"
    np.savetxt(path, np.column_stack([LOG_NE, CURVE]), header="log10 n_e [cm^-3], ratio")
    return str(path)


def answer(monkeypatch, table, picks=(), quantity=None, accept=True, browse=False):
    """
    Make each dialog return as if ``table`` were typed, or picked with Browse…, the numerator and denominator at
    ``picks`` and any ``quantity`` chosen, and OK, or Cancel, pressed; returns what each dialog opened with.
    """
    opened = []

    def exec_(dialog):
        boxes = [dialog.findChild(QtWidgets.QComboBox, name) for name in ("numerator", "denominator", "quantity")]
        opened.append(tuple(box.currentText() for box in boxes))
        if browse:
            monkeypatch.setattr(QtWidgets.QFileDialog, "getOpenFileName", lambda *args: (table, ""))
            dialog.findChild(QtWidgets.QPushButton, "browse").click()
        else:
            dialog.findChild(QtWidgets.QLineEdit, "table").setText(table)
        for box, index in zip(boxes, picks):
            box.setCurrentIndex(index)
        if quantity is not None:
            boxes[2].setEditText(quantity)
        return press_ok(dialog, accept)

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    return opened


def run(app, layers):
    """Trigger the action on the selected ``layers``."""
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers(layers)
    tree._actions[ACTION].trigger()
    return app.data_collection[-1]


def direct(numerator, denominator, quantity=LOG_NE, curve=CURVE):
    """irispy's own map from the ratio of the arrays ``numerator`` to ``denominator``, NaN where it is not above 0."""
    found = calculate_density(numerator, denominator, quantity, curve)
    return found["ratio"].value, found["density"].value


def points(quantity, ratio):
    """A curve's record in ``meta``, its points as text."""
    return "log n_e and the ratio at it: " + "; ".join(f"{x:.9g} {y:.9g}" for x, y in zip(quantity, ratio))


def test_the_action_adds_irispys_map_of_two_moments_maps_as_one_linked_dataset_in_a_viewer(
    app, monkeypatch, irispy_test_files, table
):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["Si IV 1403"])
    lines = [line_moments(raster, center) for center in (1399.77, 1401.16)]  # O IV
    collection = app.data_collection
    collection.extend([raster, *lines])
    keep_hpc_linked(collection)
    opened = answer(monkeypatch, table)
    result = run(app, lines)
    names = [f"{maps.label}: intensity" for maps in lines]
    assert opened == [(*names, "log n_e")]  # their intensities
    assert result.label == f"{lines[0].label} / {lines[1].label} log n_e"
    assert result.meta == {
        "OBSID": raster.meta["OBSID"],
        "STARTOBS": raster.meta["STARTOBS"],
        "ratio_numerator": names[0],
        "ratio_denominator": names[1],
        "ratio_curve": points(LOG_NE, CURVE),
        "ratio_table": table,
    }
    assert [(cid.label, result.get_component(cid).units) for cid in result.main_components] == [
        ("ratio", ""),
        ("log n_e", ""),
        ("Time", ""),
    ]
    [[viewer]] = app.viewers  # glue's Image viewer of its first map
    assert viewer.state.layers[0].attribute is result.main_components[0]
    # on the maps' raster steps and slit pixels, their helioprojective coordinates linked with the others'
    assert result.coords is lines[0].coords
    assert link_hpc(collection) == []
    linked = {cid for link in collection.links for cid in (link.get_to_id(), *link.get_from_ids())}
    assert set(result.world_component_ids) <= linked
    ratio, log_ne = direct(lines[0]["intensity"], lines[1]["intensity"])
    np.testing.assert_array_equal(result["ratio"], ratio)
    np.testing.assert_array_equal(result["log n_e"], log_ne)
    assert np.isfinite(log_ne).any()
    assert np.isnan(log_ne).any()


def test_the_line_moments_of_a_stack_give_irispys_map_of_each_scan(app, monkeypatch, stack_paths, table):
    """Maps of (scan, step, slit), as every analysis gives a stack's."""
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    lines = [line_moments(stack, center) for center in (1399.77, 1401.16)]
    app.data_collection.extend([stack, *lines])
    answer(monkeypatch, table)
    result = run(app, lines)
    assert result.shape == stack.shape[:-1]
    ratio, log_ne = direct(lines[0]["intensity"], lines[1]["intensity"])
    np.testing.assert_array_equal(result["ratio"], ratio)
    np.testing.assert_array_equal(result["log n_e"], log_ne)
    assert np.isfinite(log_ne).any()
    assert run(app, lines).label == f"{result.label}_01"


def test_a_synthetic_ratio_gives_irispys_quantity(app, monkeypatch, tmp_path):
    """
    Two maps whose ratio is known give irispy's own quantity for it, here from a decreasing curve in a CSV table with
    a comment and a header, picked with Browse…, the numerator and denominator swapped and the quantity typed: NaN for
    a ratio outside the curve, a denominator of 0 or below, or a missing sample.
    """
    path = tmp_path / "ratio.csv"
    rows = "".join(f"{x}, {y}\n" for x, y in zip(LOG_NE[::-1], CURVE))
    path.write_text(f"# from CHIANTI\nlog_t, ratio\n{rows}")  # a comment of as many words as columns
    known = np.array([[CURVE[0], CURVE[13], CURVE[20], CURVE[40]], [0.1, 0.3, 0.3, 0.3]])
    values = np.array([[2.0, 4.0, 8.0, 0.5], [1.0, -16.0, 0.0, np.nan]])  # powers of 2: the ratio is exactly known
    over, under = Data(label="over"), Data(label="under")
    over.add_component(Component(known * values, units="DN / s"), "intensity")
    under.add_component(Component(values, units="DN / s"), "intensity")
    app.data_collection.extend([under, over])
    opened = answer(monkeypatch, str(path), (1, 0), "log T", browse=True)
    result = run(app, [under, over])
    assert opened == [("under: intensity", "over: intensity", "log n_e")]
    assert result.label == "over / under log T"
    assert result.meta["ratio_table"] == str(path)
    ratio, log_t = direct(known * values, values, LOG_NE[::-1])
    np.testing.assert_array_equal(result["ratio"], ratio)
    np.testing.assert_array_equal(result["log T"], log_t)
    np.testing.assert_allclose(log_t[0], LOG_NE[::-1][[0, 13, 20, 40]], rtol=0, atol=1e-12)
    assert np.isnan(log_t[1]).all()


def test_a_table_may_repeat_a_ratio():
    """As one rounded to two decimals does near its low and high densities, rising or falling."""
    quantity, curve = np.arange(8.0, 14), np.array([0.17, 0.17, 0.28, 0.38, 0.42, 0.42])
    observed = np.array([0.16, 0.225, 0.28, 0.40, 0.42, 0.43])
    missing = np.r_[np.nan, curve[1:]]  # a row without a ratio, as the first of the two at 0.17
    blank = MaskedColumn([0, *curve[1:]], mask=[True, *[False] * 5])  # and as astropy reads a blank cell
    for over, theoretical in (
        (observed, curve),
        (1 - observed, 1 - curve),
        (observed, 100 * curve * u.percent),
    ):
        maps = Data(label="maps", over=over, under=np.ones(6))
        result = line_ratio(maps.id["over"], maps.id["under"], quantity, theoretical)
        np.testing.assert_allclose(result["log n_e"], [np.nan, 9.5, 10, 11.5, 12, np.nan], atol=1e-9)
    for theoretical in (missing, blank):  # still one repeated, at the end
        result = line_ratio(maps.id["over"], maps.id["under"], quantity, theoretical)
        np.testing.assert_allclose(result["log n_e"], [np.nan, 9.5, 10, 11.5, 12, np.nan], atol=1e-9)
    # a row without a quantity, whose ratio is on the curve's other side
    result = line_ratio(maps.id["over"], maps.id["under"], np.r_[quantity, np.nan], np.r_[curve, 0.1])
    np.testing.assert_allclose(result["log n_e"], [np.nan, 9.5, 10, 11.5, 12, np.nan], atol=1e-9)


def test_refusals_and_errors_show_why(app, monkeypatch, tmp_path, irispy_test_files, table):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["Si IV 1403"])
    maps = line_moments(raster, 1399.77)
    shape = maps.shape
    small = Data(label="small", intensity=np.ones((2, 3)))
    plain = Data(label="plain", intensity=np.ones(shape))
    shifted = Data(label="shifted", intensity=np.ones(shape), coords=WCS(naxis=2))
    counts = Data(label="counts", intensity=np.ones(shape), coords=maps.coords)
    timed = Data(label="timed", intensity=np.ones(shape), Time=np.full(shape, np.datetime64("2014-03-29", "ns")))
    partner = Data(label="partner", coords=maps.coords)
    partner.add_component(Component(np.ones(shape), units="DN_IRIS_FUV / s"), "intensity")
    collection = app.data_collection
    collection.extend([raster, maps, small, plain, shifted, counts, timed, partner])
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    opened = answer(monkeypatch, table)
    for data in (raster, timed):  # one map and its times
        app._layer_widget.ui.layerTree.set_selected_layers([data])
        refused(app._layer_widget._actions[ACTION])
    assert opened == []  # refused before asking
    for other in (small, plain, shifted, counts):
        run(app, [maps, other])
    one_column, curl = tmp_path / "one.txt", tmp_path / "curl.txt"
    one_column.write_text("1\n2\n")
    curl.write_text("1 0.1\n2 0.3\n3 0.2\n")
    for path in (tmp_path / "none.txt", one_column, curl):
        answer(monkeypatch, str(path))
        run(app, [maps, partner])
    assert all(text.startswith("Could not apply the settings\n") for text in shown[2:])
    with pytest.raises(FileNotFoundError) as error:  # the system's own words, with the path as Python writes it
        (tmp_path / "none.txt").read_bytes()
    assert [text.split("\n", 1)[1] for text in shown] == [
        *["Select two maps on the same grid, such as the line moments of two lines."] * 2,
        f"{maps.label} and small are not on the same grid.",
        f"{maps.label} and plain are not on the same grid.",
        f"{maps.label} and shifted are not on the same grid.",
        f"{maps.label}: intensity is in 'DN_IRIS_FUV / s' but counts: intensity in ''.",
        str(error.value),
        f"{one_column} is not a table of two columns: the quantity and the theoretical ratio.",
        "theoretical_ratio must increase or decrease strictly over the selected interval.",
    ]
    # a blank table or quantity, or Cancel, adds nothing
    for typed, quantity, accept in (("", None, True), (table, " ", True), (table, None, False)):
        answer(monkeypatch, typed, quantity=quantity, accept=accept)
        run(app, [maps, partner])
    assert shown[9:] == ["Could not apply the settings\nPick a ratio table and name its quantity."] * 2
    for name in ("time", "Ratio"):  # the map had two of them, and its FITS file no times
        answer(monkeypatch, table, quantity=name)
        run(app, [maps, partner])
        said = f"{name} names another component of the map: give the quantity another name."
        assert shown[-1] == f"Could not apply the settings\n{said}"
    assert len(collection) == 8


def test_maps_a_little_apart_or_in_other_units_are_not_on_the_same_grid():
    def map_at(start=359.9, step=0.001, unit="deg", shape=(2, 3000)):
        wcs = WCS(naxis=2)
        wcs.wcs.crval, wcs.wcs.crpix, wcs.wcs.cdelt, wcs.wcs.cunit = (start, 0), (1, 1), (step, 0.001), (unit, "deg")
        return Data(label="map", intensity=np.ones(shape), coords=wcs)

    def mapped(other):
        return line_ratio(map_at().id["intensity"], other.id["intensity"], LOG_NE, CURVE)

    assert mapped(map_at()).shape == (2, 3000)
    # 1.8 arcsec apart, a step longer by 1e-8 deg, which shows along the 3000 columns alone, and another unit
    for other in (map_at(start=359.9005), map_at(step=0.00100001), map_at(unit="s")):
        with pytest.raises(ValueError, match="^map and map are not on the same grid.$"):
            mapped(other)


@small_visp_dated_2044
def test_a_dkist_dataset_is_not_offered_and_one_dataset_s_grid_is_not_computed(app, monkeypatch):
    # a VBI tile's values and exposure times passed for two maps of a stack, and its 47 frames' coordinates were
    # computed twice, to compare the tile with itself: 32 GB, glue frozen for minutes
    tile = load_data(str(small_visp()))
    app.data_collection.append(tile)
    app._layer_widget.ui.layerTree.set_selected_layers([tile])
    assert not app._layer_widget._actions[ACTION].isVisible()
    maps = Data(label="maps", over=np.full((2, 3), 0.3), under=np.ones((2, 3)), coords=WCS(naxis=2))
    computed = []
    monkeypatch.setattr(WCS, "pixel_to_world_values", lambda *args: computed.append(args))
    assert line_ratio(maps.id["over"], maps.id["under"], LOG_NE, CURVE).shape == (2, 3)
    assert computed == []


@pytest.mark.filterwarnings("ignore::astropy.wcs.FITSFixedWarning")  # MJD-OBS from DATE-OBS
def test_maps_of_the_same_numbers_from_another_place_or_in_another_frame_are_not_on_the_same_grid():
    def seen(longitude, frame="HP"):
        header = {"CTYPE1": f"{frame}LN-TAN", "CTYPE2": f"{frame}LT-TAN", "CDELT1": 0.01, "CDELT2": 0.01}
        place = {"DATE-OBS": "2021-09-05T00:30:00", "HGLN_OBS": longitude, "HGLT_OBS": 7.2, "DSUN_OBS": 1.5e11}
        return Data(label="map", intensity=np.ones((2, 3)), coords=WCS({**header, **place}))

    def mapped(other):
        return line_ratio(seen(0).id["intensity"], other.id["intensity"], LOG_NE, CURVE)

    assert mapped(seen(0.1)).shape == (2, 3)  # as a spacecraft about the Earth
    for other in (seen(40), seen(0, "HG")):  # as STEREO, and heliographic
        with pytest.raises(ValueError, match="^map and map are not on the same grid.$"):
            mapped(other)


def o_iv_ratio(densities, log_temperature=5.15):
    """A synthetic ratio of the preset's lines, shifted by the temperature's log T less 5.15."""
    return 0.15 + 0.3 / (1 + np.exp(4 * (11 + log_temperature - 5.15 - np.log10(densities))))


@pytest.fixture
def fiasco(monkeypatch, tmp_path):
    """
    A stand-in for fiasco whose O IV has the two lines of the preset as transitions, the second a blend of two as
    CHIANTI's, and one of neither, their contributions in the ``ratio``, `o_iv_ratio`, and no CHIANTI database built;
    ``calls`` holds what its ``Ion`` and each ion's ``contribution_function`` were given.
    """
    calls = []

    def ion(*args, **kwargs):
        calls.append(("Ion", args, kwargs))
        wavelengths = [1399.776, 1401.149, 1401.163, 1401.35] * u.AA

        def contribution_function(density, **options):
            calls.append(("contribution_function", density, options))
            [log_temperature] = np.log10(args[1].to_value(u.K))
            ratio = fake.ratio(density.to_value(u.cm**-3), log_temperature)
            half = np.full(ratio.shape, 0.5)
            return np.stack([ratio, half, half, 9 * half], axis=-1)[np.newaxis] * u.erg * u.cm**3 / u.s

        transitions = SimpleNamespace(wavelength=wavelengths, is_bound_bound=np.ones(4, bool))
        return SimpleNamespace(transitions=transitions, contribution_function=contribution_function)

    fake = SimpleNamespace(Ion=ion, defaults={"hdf5_dbase_root": tmp_path / "none.h5"}, calls=calls, ratio=o_iv_ratio)
    monkeypatch.setitem(sys.modules, "fiasco", fake)
    return fake


# The dialog's widgets for a table, disabled while the O IV preset is ticked, and for the preset, enabled only then
TABLE_WIDGETS = ((QtWidgets.QLineEdit, "table"), (QtWidgets.QPushButton, "browse"), (QtWidgets.QComboBox, "quantity"))
PRESET_BOXES = ("from", "to", "log T")


def preset(monkeypatch, typed=()):
    """
    Make each dialog tick the O IV preset, if it can, type any densities from and to and temperature ``typed``, and
    press OK; returns whether it could, its tooltip and what the preset's boxes opened with.
    """
    opened = []

    def exec_(dialog):
        box = dialog.findChild(QtWidgets.QCheckBox, "preset")
        numbers = [dialog.findChild(QtWidgets.QDoubleSpinBox, name) for name in PRESET_BOXES]
        opened.append((box.isEnabled(), box.toolTip(), tuple(number.value() for number in numbers)))
        assert not any(number.isEnabled() for number in numbers)
        assert [number.singleStep() for number in numbers] == [0.1, 0.1, 0.05]  # densities 0.1 dex, as fiasco's
        box.setChecked(box.isEnabled())  # as a click would
        disabled = [not dialog.findChild(kind, name).isEnabled() for kind, name in TABLE_WIDGETS]
        assert disabled == [box.isChecked()] * 3
        assert [number.isEnabled() for number in numbers] == [box.isChecked()] * 3
        for number, value in zip(numbers, typed):
            number.setValue(value)
        return press_ok(dialog)

    monkeypatch.setattr(QtWidgets.QDialog, "exec", exec_)
    return opened


def test_the_o_iv_preset_adds_irispys_calculate_density_of_two_moments_maps(
    app, monkeypatch, qtbot, irispy_test_files, fiasco
):
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, SCAN)], ["Si IV 1403"])
    lines = [line_moments(raster, center) for center in (1399.77, 1401.16)]
    collection = app.data_collection
    collection.extend([raster, *lines])
    keep_hpc_linked(collection)
    opened = preset(monkeypatch)
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers(lines)
    tree._actions[ACTION].trigger()
    assert opened == [(True, "log n_e from irispy's calculate_density, in place of a table", (8, 13, 5.15))]
    assert analysis.RUNNING  # on glue-qt's worker, as fiasco may first download and build CHIANTI
    assert app.statusBar().currentMessage() == "Mapping the O IV density; fiasco first builds CHIANTI, for minutes…"
    qtbot.waitUntil(lambda: len(collection) == 4 and not analysis.RUNNING)
    assert app.statusBar().currentMessage() == ""
    result = collection[-1]
    names = [f"{maps.label}: intensity" for maps in lines]
    assert result.label == f"{lines[0].label} / {lines[1].label} log n_e"
    assert result.meta == {
        "OBSID": raster.meta["OBSID"],
        "STARTOBS": raster.meta["STARTOBS"],
        "ratio_numerator": names[0],
        "ratio_denominator": names[1],
        "ratio_curve": points(np.log10(DENSITIES), o_iv_ratio(DENSITIES)),
        "ratio_preset": O_IV,
        "ratio_log_n_e": (8, 13),
        "ratio_log_t": 5.15,
    }
    assert [(cid.label, result.get_component(cid).units) for cid in result.main_components] == [
        ("ratio", ""),
        ("log n_e", ""),
        ("Time", ""),
    ]
    [[viewer]] = app.viewers  # glue's Image viewer of its first map
    assert viewer.state.layers[0].attribute is result.main_components[0]
    assert result.coords is lines[0].coords
    assert link_hpc(collection) == []
    # fiasco's O IV, never asking on stdin, and its ratio of irispy's O IV lines on the densities, as before they were
    # typed, at its formation temperature
    [(_, ion_args, ion_kwargs), (_, densities, ratio_kwargs)] = fiasco.calls
    assert ion_args[0] == "O IV"
    np.testing.assert_allclose(ion_args[1].to_value(u.K), [10**5.15], rtol=1e-12)
    assert ion_kwargs == {"ask_before": False, "show_progress": False}
    np.testing.assert_array_equal(densities, DENSITIES * u.cm**-3)
    assert ratio_kwargs == {"use_two_ion_model": False}
    over, under = (maps["intensity"] for maps in lines)
    direct = calculate_density(over, under, DENSITIES * u.cm**-3, o_iv_ratio(DENSITIES))
    np.testing.assert_array_equal(result["ratio"], direct["ratio"].value)
    np.testing.assert_allclose(result["log n_e"], np.log10(direct["density"].to_value(u.cm**-3)), rtol=1e-9)
    assert np.isfinite(result["log n_e"]).any()
    # typed densities and temperature; once built, the status bar says no more
    fiasco.defaults["hdf5_dbase_root"].touch()
    fiasco.calls.clear()
    preset(monkeypatch, (9, 12, 5.4))
    tree.ui.layerTree.set_selected_layers(lines)
    tree._actions[ACTION].trigger()
    assert app.statusBar().currentMessage() == "Mapping the O IV density…"
    qtbot.waitUntil(lambda: len(collection) == 5 and not analysis.RUNNING)
    typed = collection[-1]
    curve = points(np.linspace(9, 12, 31), o_iv_ratio(np.logspace(9, 12, 31), 5.4))
    assert typed.meta == {**result.meta, "ratio_curve": curve, "ratio_log_n_e": (9, 12), "ratio_log_t": 5.4}
    [_, (_, densities, _)] = fiasco.calls
    np.testing.assert_array_equal(densities, np.logspace(9, 12, 31) * u.cm**-3)
    direct = calculate_density(over, under, densities, o_iv_ratio(densities.value, 5.4))
    np.testing.assert_allclose(typed["log n_e"], np.log10(direct["density"].to_value(u.cm**-3)), rtol=1e-9)
    both = np.isfinite(typed["log n_e"]) & np.isfinite(result["log n_e"])
    assert both.any()
    assert (typed["log n_e"][both] != result["log n_e"][both]).all()
    # errors are shown as the table's are, before anything starts
    counts = Data(label="counts", intensity=np.ones(lines[0].shape), coords=lines[0].coords)
    collection.append(counts)
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    preset(monkeypatch, (13, 8))
    tree.ui.layerTree.set_selected_layers(lines)
    tree._actions[ACTION].trigger()
    assert not analysis.RUNNING
    preset(monkeypatch)
    tree.ui.layerTree.set_selected_layers([lines[0], counts])
    tree._actions[ACTION].trigger()
    assert not analysis.RUNNING
    assert shown == [
        "Could not apply the settings\nThe densities, from log n_e 13 to 8, do not increase.",
        f"Could not apply the settings\n{names[0]} is in 'DN_IRIS_FUV / s' but counts: intensity in ''.",
    ]
    assert len(collection) == 6
    # a temperature outside fiasco's O IV temperatures, which the dialog cannot take
    with pytest.raises(ValueError, match=r"^log T 6.5 is outside fiasco's O IV temperatures, 4.5 to 6\.$"):
        o_iv_density(*(maps.id["intensity"] for maps in lines), log_temperature=6.5)


def test_the_o_iv_preset_takes_the_longest_stretch_where_the_ratio_only_rises_or_only_falls(fiasco):
    """
    CHIANTI's ratio falls to log n_e 7.3, rises to about 13 and falls again, and irispy takes no curve that turns: from
    log n_e 6 to 16 the rise is taken, a ratio on it gives its own density and one below it none.
    """
    fiasco.ratio = lambda densities, _: 0.3 + 0.1 * np.sin((np.log10(densities) - 10) * np.pi / 6)  # rises 7 to 13
    rising = np.array([7.5, 10.0, 12.5])
    under = Data(label="under", intensity=np.ones((1, 4)))
    over = Data(label="over", intensity=np.append(fiasco.ratio(10**rising, None), 0.1)[np.newaxis])
    log_ne = o_iv_density(over.id["intensity"], under.id["intensity"], (6, 16))["log n_e"]
    np.testing.assert_allclose(log_ne, [[*rising, np.nan]], rtol=0, atol=1e-6)


def test_the_o_iv_preset_needs_fiasco(app, monkeypatch):
    monkeypatch.setitem(sys.modules, "fiasco", None)  # import fiasco fails
    over, under = Data(label="over", intensity=np.ones((2, 3))), Data(label="under", intensity=np.ones((2, 3)))
    app.data_collection.extend([over, under])
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    opened = preset(monkeypatch)
    run(app, [over, under])
    assert shown == ["Could not apply the settings\nPick a ratio table and name its quantity."]
    assert opened == [(False, "Needs fiasco: pip install 'glue-solar[density]'", (8, 13, 5.15))]
    assert len(app.data_collection) == 2  # unticked, with no table: nothing added
