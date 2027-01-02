"""
'Fit every spectrum' on a Profile viewer's Fit tab, on int16 copies of irispy's test scans: the button, the viewer's
own last IRIS fit handed to the window's fit, in Angstrom from a length or km / s, the dataset and links it adds, a
stack's scans together, Cancel and the refusals. dask's synchronous scheduler stands in for its processes, which take
seconds to start.
"""

import functools
import gc
import operator
import re
import sys
import threading
import weakref

import dask.local
import dask.multiprocessing
import irispy.fitting
import numpy as np
import pytest
from glue.core.fitters import PolynomialFitter
from glue.core.link_helpers import LinkSame
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue_qt.app.application import GlueApplication
from glue_qt.viewers.profile import ProfileViewer
from matplotlib.colors import to_hex
from qtpy import QtWidgets

import astropy.modeling.fitting
import astropy.units as u
from astropy import constants
from astropy.io import fits
from astropy.modeling import models
from astropy.modeling.fitting import TRFLSQFitter

import glue_solar
from glue_solar import describe
from glue_solar.coordinates import WCS_LOCK
from glue_solar.fitters import GaussianConstantFitter, VoigtConstantFitter, _component, line_rests
from glue_solar.glue_patches import _get_fitter
from glue_solar.lines import GROUND_LINES, main_lines
from glue_solar.linking import keep_hpc_linked, link_hpc
from glue_solar.sources import analysis, fit_maps
from glue_solar.sources.loaders import iris
from glue_solar.sources.loaders.iris import raster_data
from glue_solar.tests.helpers import add_component, click, fit_settings

LINE = (1401.9, 1403.7)  # Si IV 1402.77, in Angstrom: seven of the window's 0.25 Å samples
REST = 1402.77  # the window's rest wavelength


@pytest.fixture(autouse=True)
def _synchronous(monkeypatch):
    monkeypatch.setattr(dask.multiprocessing, "get", dask.local.get_sync)


@pytest.fixture
def calls(monkeypatch):
    """The keyword arguments of each call of astropy's ``parallel_fit_dask``, which runs as it would."""
    made, fit = [], astropy.modeling.fitting.parallel_fit_dask
    monkeypatch.setattr(astropy.modeling.fitting, "parallel_fit_dask", lambda **kw: made.append(kw) or fit(**kw))
    return made


@pytest.fixture
def once(monkeypatch, calls):
    """One iteration of each spectrum's fit, where the fitted values do not matter, as CI's coverage run is slow."""
    fit = astropy.modeling.fitting.parallel_fit_dask
    monkeypatch.setattr(
        astropy.modeling.fitting,
        "parallel_fit_dask",
        lambda **kw: fit(**{**kw, "fitter_kwargs": {**kw["fitter_kwargs"], "maxiter": 1}}),
    )


def profile(app, data, unit="Angstrom", function="mean"):
    """The Fit tab of a new Profile viewer of ``data`` against its wavelength in ``unit``, with the IRIS fitter."""
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[-1]
    viewer.state.x_display_unit = unit
    viewer.state.function = function
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    return tools


def fit(qtbot, tools, x_range=LINE):
    """Fit over ``x_range`` on ``tools``; returns the model the viewer keeps of its reference data."""
    data = tools.viewer.state.reference_data
    before = getattr(tools, "_iris_fits", {}).get(data)
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = x_range
    tools.ui.button_fit.click()
    tools.wait_for_fit()  # its thread, which keeps it
    qtbot.waitUntil(tools.ui.button_fit.isEnabled)  # for the next fit
    model = tools._iris_fits[data]
    assert model is not before
    return model


def run(app, qtbot, tools):
    """Press 'Fit every spectrum' on ``tools``; returns the dataset it adds."""
    collection, (data, _) = app.data_collection, fit_maps._viewer_fit(tools)
    count = len(collection)
    tools.button_fit_every.click()
    assert analysis.RUNNING  # on glue-qt's worker
    assert app.statusBar().currentMessage() == f"Fitting every spectrum of {data.label}…"
    qtbot.waitUntil(lambda: len(collection) == count + 1 and not analysis.RUNNING, timeout=60_000)
    qtbot.waitUntil(lambda: not app.findChildren(QtWidgets.QProgressDialog))  # closed once done
    return collection[-1]


def test_the_button_follows_the_viewer_s_iris_fit(app, qtbot, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    button = tools.button_fit_every
    [row] = [row for row in tools.findChildren(QtWidgets.QHBoxLayout) if row.indexOf(button) >= 0]
    assert row.indexOf(button) == row.indexOf(tools.ui.button_fit) + 1  # beside Fit
    none = (
        "This viewer has no IRIS fit: fit a spectrum of a raster window with 'Gaussian + constant', or another line on a "
        "constant, first."
    )
    assert (button.isEnabled(), button.toolTip()) == (False, none)
    tools.fit_function = PolynomialFitter  # glue's own
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = LINE
    tools.ui.button_fit.click()
    tools.wait_for_fit()
    qtbot.waitUntil(tools.ui.button_fit.isEnabled)
    assert (button.isEnabled(), button.toolTip()) == (False, none)
    tools.fit_function = GaussianConstantFitter
    fit(qtbot, tools)
    assert button.isEnabled()
    assert button.toolTip() == f"Fit every spectrum of {raster.label} with this viewer's last IRIS fit"
    tools.fit_function = VoigtConstantFitter
    fit(qtbot, tools)
    voigt = "A Voigt line fits single spectra only: fit with 'Moffat + constant', whose wings vary too, to fit every one."
    assert (button.isEnabled(), button.toolTip()) == (False, voigt)


def test_a_failed_fit_shows_its_reason_alone(app, qtbot, monkeypatch, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    log = tools.ui.text_log
    reason = (
        "Gaussian + constant needs at least 4 finite, unsaturated samples in the range, one per free parameter, and "
        "has 2: widen the range"
    )

    def broken(*args, **kwargs):
        raise ValueError("x < 3 & y")

    for narrow, said in ((True, reason), (False, "x < 3 & y")):
        fit(qtbot, tools)
        assert "Converged" in log.toPlainText()
        assert log.lineWrapMode() == log.LineWrapMode.NoWrap  # its columns
        assert tools._fit_artists
        with monkeypatch.context() as patch:
            if narrow:
                tools.rng_mode.state.x_max = LINE[0] + 0.5
            else:
                patch.setattr(GaussianConstantFitter, "fit", broken)
            tools.ui.button_fit.click()
            tools.wait_for_fit()
            qtbot.waitUntil(tools.ui.button_fit.isEnabled)
        assert log.toPlainText() == f"Error during fitting: {said}"
        assert log.lineWrapMode() == log.LineWrapMode.WidgetWidth
        assert tools._fit_artists == []  # not the curve of the fit before


@pytest.mark.filterwarnings("ignore:The fit may be unsuccessful")  # astropy's, which no one sees in glue
def test_a_fit_that_did_not_converge_fits_no_other_spectrum(app, qtbot, monkeypatch, scan_path):
    """Its line may lie on noise, where every spectrum's line would be sought, and called good."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    call = TRFLSQFitter.__call__
    monkeypatch.setattr(TRFLSQFitter, "__call__", lambda *args, **kw: call(*args, **{**kw, "maxiter": 1}))
    fit(qtbot, tools)
    assert "Not converged" in tools.ui.text_log.toPlainText()
    button = tools.button_fit_every
    assert (button.isEnabled(), button.toolTip()) == (
        False,
        f"The last IRIS fit of {raster.label} did not converge: fit a spectrum whose line is brighter, or another range.",
    )


@pytest.mark.parametrize("line", [models.Gaussian1D(), models.Lorentz1D(), models.Moffat1D()])
@pytest.mark.parametrize("unit", ["Angstrom", "km / s"])
def test_the_report_gives_a_line_as_every_spectrums_maps_do(app, qtbot, monkeypatch, scan_path, line, unit):
    """
    A window with one spectrum, a noisy line, its own Mean: the Profile fit's velocity, width and integrated intensity, and the
    error of each, and of its background, are irispy's in the maps of every spectrum.
    """
    monkeypatch.setattr(iris, "LAZY", False)
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    cid = raster.main_components[0]
    values, one, wavelengths = np.full(raster.shape, np.nan, np.float32), (2, 20), describe.wavelengths(raster)[0]
    noise = np.random.default_rng(1).normal(0, 1, wavelengths.size)
    values[one] = 12 + 60 * np.exp(-0.5 * ((wavelengths - 1402.9) / 0.4) ** 2) + noise
    raster.update_components({cid: values})
    app.data_collection.append(raster)
    tools = profile(app, raster, unit)
    fitter = GaussianConstantFitter(components=[_component(models.Const1D()), _component(line)])
    monkeypatch.setattr(GaussianConstantFitter, "__init__", lambda self, **kw: vars(self).update(vars(fitter)))
    x_range = (np.array([1400.5, 1405.5]) * u.AA).to_value(unit, u.doppler_optical(REST * u.AA))
    fit(qtbot, tools, x_range)
    report = dict(row.split(" = ") for row in tools.ui.text_log.toPlainText().splitlines() if " = " in row)
    maps = run(app, qtbot, tools)
    report = {name.strip(): value.split(" ") for name, value in report.items()}
    assert report["integrated_intensity_1"][3:] == ["Å", "×", "DN_IRIS_FUV"]
    for name, places in (("velocity_1", 2), ("fwhm_velocity_1", 2), ("integrated_intensity_1", 3), ("amplitude_0", 3)):
        value, _, error, *_ = report[name]
        assert float(value) == pytest.approx(maps[name][one], abs=2 * 10.0**-places), name
        assert float(error) == pytest.approx(maps[f"{name} error"][one], rel=0.06), name


def test_each_viewer_fits_the_window_with_its_own_fit(app, qtbot, scan_path, calls, once):
    """Of two Profile viewers of a window, each button takes its own viewer's fit, the second's the newer."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    first, second = profile(app, raster), profile(app, raster)
    narrow = (1402.1, 1403.5)
    fitted = fit(qtbot, first), fit(qtbot, second, narrow)
    for tools in (first, second):
        run(app, qtbot, tools)
    wavelengths = describe.wavelengths(raster)[0]
    for call, model, (low, high) in zip(calls, fitted, (LINE, narrow), strict=True):
        np.testing.assert_array_equal(call["world"][0].value, wavelengths[(wavelengths >= low) & (wavelengths <= high)])
        np.testing.assert_array_equal(call["model"].stddev_1.value, model.stddev_1.value)  # the width kept


def test_a_fit_s_curve_goes_and_its_report_says_so_once_the_spectrum_changes(app, qtbot, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    tools.viewer.state.layers[0].visible = False
    pixel = raster.pixel_component_ids
    point = app.data_collection.new_subset_group("Point", pixel[0] == 2)
    log, note = tools.ui.text_log, "The spectrum has changed since this fit:"

    def click_fit():
        tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = LINE
        tools.ui.button_fit.click()
        tools.wait_for_fit()

    click_fit()
    qtbot.waitUntil(tools.ui.button_fit.isEnabled)
    report = log.toPlainText()
    assert report.startswith("Point\nConverged")
    tools.viewer.layers[1].update()  # as glue does as a layer is added: the same spectrum computed again
    assert (len(tools._fit_artists), log.toPlainText()) == (2, report)
    for step in (3, 4):
        point.subset_state = pixel[0] == step
        assert (tools._fit_artists, log.toPlainText()) == ([], f"{note}\n{report}")  # to be read and copied
    tools.ui.button_clear.click()
    point.subset_state = pixel[0] == 2
    assert log.toPlainText() == ""
    click_fit()
    point.subset_state = pixel[0] == 3  # before the fit's end is handled
    qtbot.waitUntil(lambda: log.toPlainText() == f"{note}\n{report}")
    assert tools._fit_artists == []
    click_fit()
    qtbot.waitUntil(tools.ui.button_fit.isEnabled)
    assert (len(tools._fit_artists), log.toPlainText().startswith("Point\nConverged")) == (2, True)


def at(raster, *pixel):
    """The quicklook's point at ``pixel`` of ``raster``."""
    return PixelSubsetState(raster, [*(slice(i, i + 1) for i in pixel), slice(None)])


def drawn(tools):
    """The x and y of the fit's curve on ``tools`` and of its one line's, dashed, or None for neither."""
    if not tools._fit_artists:
        return None
    whole, line = tools._fit_artists
    assert {whole, line} <= set(tools.axes.lines)
    assert (whole.get_linestyle(), line.get_linestyle()) == ("-", "--")
    np.testing.assert_allclose(line.get_ydata(), whole.get_ydata())  # a line's is on the background
    return whole.get_data()


def fitted_at(maps, wavelengths, *pixel):
    """The Gaussian on a constant, or on a polynomial, that ``maps`` have at ``pixel``."""
    level, *terms = (maps[cid][pixel] for cid in maps.main_components if re.fullmatch(r"amplitude_0|c\d_0", cid.label))
    height, center, width = (maps[name][pixel] for name in ("amplitude_1", "mean_1", "stddev_1"))
    background = level + sum(term * wavelengths**power for power, term in enumerate(terms, 1))
    return background + height * np.exp(-0.5 * ((wavelengths - center) / width) ** 2)


@pytest.mark.parametrize("per_second", [False, True])
def test_the_maps_fit_at_the_point_is_drawn_over_its_spectrum(app, qtbot, scan_path, once, per_second):
    """In the panel's own units, whatever those of the fit, from the maps alone, with their values and errors there."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    state, log = tools.viewer.state, tools.ui.text_log
    state.layers[0].visible = False  # as on a quicklook's spectrum panel
    point = app.data_collection.new_subset_group("Point", at(raster, 2, 60))
    wavelengths, layer = describe.wavelengths(raster)[0], tools.viewer.layers[1].state
    if per_second:  # and on a background of three terms
        layer.attribute = raster.id["Si IV 1403 DN / s"]
        _get_fitter(tools, GaussianConstantFitter).components[0] = _component(models.Polynomial1D(2))
    fit(qtbot, tools)
    maps = run(app, qtbot, tools)
    layer.attribute = raster.main_components[0]
    for pixel in ((2, 60), (3, 40)):  # where the run ended, and then a click
        point.subset_state = at(raster, *pixel)
        x, y = drawn(tools)
        np.testing.assert_array_equal(x, wavelengths)
        expected = fitted_at(maps, wavelengths, *pixel) * (raster["Exposure time"][(*pixel, 0)] if per_second else 1)
        np.testing.assert_allclose(y, expected, rtol=1e-6)
        head, speed, *_ = log.toPlainText().splitlines()
        assert head == f"Point in {maps.label}"
        velocity, error = maps["velocity_1"][pixel], maps["velocity_1 error"][pixel]
        assert speed == f"velocity_1 = {velocity:.8g} ± {error:.2g} km / s from {REST} Å"
        assert re.search(r"^quality = \d: ", log.toPlainText(), re.MULTILINE)
    state.x_display_unit = "km / s"
    x, y = drawn(tools)
    np.testing.assert_allclose(x, (wavelengths / REST - 1) * constants.c.to_value("km / s"), atol=1e-6)
    np.testing.assert_allclose(y, expected)
    layer.attribute = raster.id["Si IV 1403 DN / s"]
    rate = expected / raster["Exposure time"][3, 40, 0]
    np.testing.assert_allclose(drawn(tools)[1], rate, rtol=1e-6)
    state.normalize = True  # to the spectrum's own range
    low, high = np.nanmin(layer.profile[1]), np.nanmax(layer.profile[1])
    np.testing.assert_allclose(drawn(tools)[1], (rate - low) / (high - low), rtol=1e-6)
    layer.attribute = raster.id["Exposure time"]  # not what was fitted
    assert drawn(tools) is None


def test_a_later_fit_clear_and_a_removed_dataset_take_the_maps_fit_away(app, qtbot, scan_path, once):
    raster, other = (raster_data([scan_path], ["Si IV 1403"])[0] for _ in range(2))
    other.meta["DATE_OBS"] = "another file's"
    collection = app.data_collection
    collection.extend([raster, other])
    tools = profile(app, raster)
    log = tools.ui.text_log
    tools.viewer.state.layers[0].visible = False
    pixels = [(2, 60), (3, 40), (5, 70)]
    empty = np.argwhere(np.isnan(np.asarray(raster[raster.main_components[0]])).all(-1))[0]  # the window's fill
    point = collection.new_subset_group("Point", at(raster, *pixels[0]))
    fit(qtbot, tools)
    maps, wavelengths = run(app, qtbot, tools), describe.wavelengths(raster)[0]

    def shows(maps, pixel):
        np.testing.assert_allclose(drawn(tools)[1], fitted_at(maps, wavelengths, *pixel))
        return log.toPlainText().startswith(f"Point in {maps.label}\n")

    # a fit made at the point stays, with its report, until the point moves
    model = fit(qtbot, tools)
    qtbot.wait(20)
    np.testing.assert_allclose(drawn(tools)[1], model(wavelengths))
    assert log.toPlainText().startswith("Point\nConverged")
    point.subset_state = at(raster, *pixels[1])
    assert shows(maps, pixels[1])
    point.subset_state = at(raster, *empty)
    assert drawn(tools) is None
    # nor does the mean of a region have a fit in the maps, a click yet to be given its slit pixel or another file's
    region, half = raster.pixel_component_ids[0] == 2, PixelSubsetState(raster, [slice(2, 3), slice(None), slice(None)])
    for state in (region, half, at(other, *pixels[0])):
        point.subset_state = state
        assert (drawn(tools), log.toPlainText()) == (None, "")
    point.subset_state = at(raster, *pixels[0])
    fit(qtbot, tools, (1402.1, 1403.5))
    later = run(app, qtbot, tools)
    assert shows(later, pixels[0])  # over that fit's, and the earlier maps'
    collection.remove(later)
    assert shows(maps, pixels[0])
    tools.ui.button_clear.click()
    point.subset_state = at(raster, *pixels[2])
    assert (drawn(tools), log.toPlainText()) == (None, "")
    last = run(app, qtbot, tools)
    assert shows(last, pixels[2])
    collection.set_links([])  # else their going draws the spectrum again
    collection.remove(last)
    assert (drawn(tools), log.toPlainText()) == (None, "")


def test_the_maps_fit_stays_with_a_spectrum_drawn_and_goes_with_its_layer(app, qtbot, scan_path, once):
    """glue forgets every spectrum it leaves drawn as another comes, goes or moves, and tells of no layer removed."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection = app.data_collection
    collection.append(raster)
    tools = profile(app, raster)
    log = tools.ui.text_log
    tools.viewer.state.layers[0].visible = False
    first, second = (collection.new_subset_group(name, at(raster, 2, slit)) for name, slit in (("A", 60), ("B", 45)))
    fit(qtbot, tools)
    run(app, qtbot, tools)

    def shown():
        assert len(tools._fit_artists) == 2 * log.toPlainText().count(" in ")
        return [name for name in "AB" if f"{name} in " in log.toPlainText()]

    assert shown() == ["A", "B"]
    region = collection.new_subset_group("Region", raster.pixel_component_ids[0] == 2)
    assert shown() == ["A", "B"]
    region.subset_state = raster.pixel_component_ids[0] == 3
    assert shown() == ["A", "B"]
    second.subset_state = at(raster, 3, 40)
    assert shown() == ["A", "B"]
    collection.remove_subset_group(region)
    assert shown() == ["A", "B"]
    second.style.color = "#00ff00"
    assert to_hex(tools._fit_artists[2].get_color()) == "#008c00"  # its shade
    tools.viewer.remove_subset(second.subsets[0])  # as a quicklook does with another's point
    assert shown() == ["A"]
    collection.remove_subset_group(first)
    assert (shown(), log.toPlainText()) == ([], "")


def test_the_viewer_keeps_the_last_fit_of_each_dataset(app, qtbot, scan_path):
    first, second = (raster_data([scan_path], ["Si IV 1403"])[0] for _ in range(2))
    app.data_collection.extend([first, second])
    tools = profile(app, first)
    kept = fit(qtbot, tools)
    state = tools.viewer.state
    # no style editor: glue-qt keeps a removed layer's, and through it the data, for the viewer's life (report candidate)
    tools.viewer._view.layer_style_widget_cls = None
    tools.viewer.add_data(second)
    state.reference_data, state.x_att = second, second.world_component_ids[-1]  # the first's layer not fitted
    state.x_display_unit = "Angstrom"
    fit(qtbot, tools)
    assert set(tools._iris_fits) == {first, second}
    assert tools._iris_fits[first] is kept
    assert fit_maps._viewer_fit(tools)[0] is second  # the newest
    # a dataset removed is not kept alive by its fit
    tools.viewer.remove_data(second)
    app.data_collection.remove(second)
    assert fit_maps._viewer_fit(tools)[0] is first  # its fit, still kept, skipped
    state.x_att, state.x_display_unit = first.world_component_ids[-1], "Angstrom"
    fit(qtbot, tools)  # glue-qt holds its last fit's layers until the next
    removed = weakref.ref(second)
    del second
    gc.collect()
    assert removed() is None
    assert list(tools._iris_fits) == [first]


@pytest.mark.parametrize("background", [models.Linear1D(), models.Polynomial1D(2)])
def test_a_fit_in_km_s_converts_to_the_same_fit_in_angstrom(background):
    """
    Two lines on a linear or a quadratic background, a center bounded, fitted against km / s from the rest wavelength
    and against Angstrom: both in Angstrom are the same model, to rounding.
    """
    wavelengths = 1402 + 0.025 * np.arange(64)
    doppler = u.doppler_optical(REST * u.AA)
    spectrum = background.copy()
    spectrum.parameters = [12, 0.5, 3][: len(spectrum.parameters)]  # about 0 Å, 10 DN at the line
    lines = [models.Gaussian1D(100, REST, 0.05), models.Gaussian1D(30, 1403.07, 0.06)]
    spectrum = spectrum(wavelengths - REST) + sum(line(wavelengths) for line in lines)
    converted = []
    for unit in ("Angstrom", "km / s"):
        leaves = background.copy(), models.Gaussian1D(), models.Gaussian1D()
        fitter = GaussianConstantFitter(components=[_component(leaf) for leaf in leaves])
        limits = (np.array([1402.7, 1402.85]) * u.AA).to_value(unit, doppler)
        fitter.components[1][1]["mean"]["limits"] = tuple(limits)
        model, _ = fitter.build_and_fit((wavelengths * u.AA).to_value(unit, doppler), spectrum)
        converted.append(fit_maps._in_angstrom(model, *fit_maps._to_angstrom(unit, REST)))
    angstrom, km_s = converted
    assert angstrom.mean_1.value == pytest.approx(REST)
    for name in angstrom.param_names:
        assert getattr(km_s, name).value == pytest.approx(getattr(angstrom, name).value, rel=1e-8)
        # a width's lower bound is astropy's least positive float32, which converts as a width
        for got, want in zip(km_s.bounds[name], angstrom.bounds[name]):  # pytest 9.2's approx takes no None
            assert got is want is None or got == pytest.approx(want, rel=1e-12, abs=1e-30)


@pytest.mark.parametrize(
    ("line", "converted"),
    [
        (models.Moffat1D(40, -30, 12, 2.5), [40, 1402.6296, 0.05615, 2.5]),
        (models.Voigt1D(-30, 40, 12, 24), [1402.6296, 40, 0.05615, 0.1123]),
    ],
)
def test_the_widths_of_a_line_convert_from_km_s_and_its_shape_does_not(line, converted):
    """From -30 and 12 km / s, by 1402.77 Å / 299792.458 km / s, 0.0046791 Å each, from 1402.77 Å."""
    fitted = fit_maps._in_angstrom(line, *fit_maps._to_angstrom("km / s", REST))
    assert fitted.parameters == pytest.approx(converted, rel=1e-4)


def test_a_line_stopped_at_an_end_of_the_range_is_within_it_in_angstrom(app, qtbot, scan_path):
    """As one of Two Gaussians on a line of one: km / s and back round it out of the window's samples."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster, "km / s")
    model = fit(qtbot, tools, (-180, 180))
    speeds, wavelengths = tools.viewer.layers[0].state.profile[0], describe.wavelengths(raster)[0]
    inside = np.abs(speeds) <= 180
    for end in (0, -1):
        model.mean_1 = speeds[inside][end] * (1 + 1e-12)
        assert fit_maps._last_fit(raster, model)[0].mean_1.value == wavelengths[inside][end]


def test_a_tied_separation_reaches_the_window_in_angstrom():
    fitter = GaussianConstantFitter(components=[_component(models.Gaussian1D()), _component(models.Gaussian1D())])
    fitter.components[1][1]["mean"]["tie"] = (0, 0.1)  # in nm, the x unit of the fit
    fitter.components[1][1]["amplitude"]["tie"] = (0, 0.5)
    model = fitter.model_cls(amplitude_0=4, mean_0=140.2, stddev_0=0.01, stddev_1=0.01)
    assert model.tied["mean_1"](model) == pytest.approx(140.3)
    converted = fit_maps._in_angstrom(model, *fit_maps._to_angstrom("nm", None))
    assert converted.tied["mean_1"](converted) == pytest.approx(1403)
    assert converted.tied["amplitude_1"](converted) == 2  # a ratio, of no unit
    background = models.Linear1D(bounds={"slope": (0, 5)}) + models.Gaussian1D()  # per nm, then per Å
    converted = fit_maps._in_angstrom(background, *fit_maps._to_angstrom("nm", None))
    assert converted.bounds["slope_0"] == pytest.approx((0, 0.5))
    # in km / s from the rest wavelength: 64 km / s is 0.2995 Å from it
    fitter.components[1][1]["mean"]["tie"] = (0, 64)
    model = fitter.model_cls(amplitude_0=4, mean_0=0, stddev_0=10, stddev_1=10)
    converted = fit_maps._in_angstrom(model, *fit_maps._to_angstrom("km / s", REST))
    assert converted.mean_0.value == REST
    separation = converted.tied["mean_1"](converted) - REST
    assert separation == pytest.approx(64 * REST / constants.c.to_value("km / s"), rel=1e-9)
    assert converted.tied["amplitude_1"](converted) == 2
    # a bound or a fixed term of a background, which km / s mixes, refused
    for background in (models.Linear1D(bounds={"slope": (0, None)}), models.Polynomial1D(2, fixed={"c2": True})):
        with pytest.raises(ValueError, match="with a bound or a fixed term takes a fit against a length"):
            fit_maps._in_angstrom(background + models.Gaussian1D(), *fit_maps._to_angstrom("km / s", REST))


@pytest.mark.parametrize(
    ("rest", "centers", "rests"),
    [
        # C II's two, 18 km / s blue as on 3630104144, the second then nearer 1335.66 Å, its blend's weaker line
        (1335.7079, [1334.453, 1335.622], [1334.5326, 1335.7079]),
        (1334.5326, [1334.54, 1335.68], [1334.5326, 1335.7079]),
        (1335.7079, [1334.54], [1334.5326]),  # alone too
        (1335.7079, [1335.022, 1336.198], [1334.5326, 1335.7079]),  # both 110 km / s to the red, as in a flare
        # Mg II k's two peaks, its triplet's blend and h with a component 75 km / s red
        (2796.352, [2796.2, 2796.5, 2798.79, 2803.5, 2804.23], [2796.352, 2796.352, 2798.823, 2803.53, 2803.53]),
        (2796.352, [2796.3, 2800.0], [2796.352, 2798.823]),  # the triplet's, though Ni I 2799.47 Å is nearer
        # Si IV and components of it up to 235 km / s off, on Ni II 1393.33 and Fe II 1392.82 Å, and 145 from O IV 1401.16
        (1393.76, [1393.76, 1393.33, 1392.82, 1392.67], [1393.76] * 4),
        (1402.77, [1402.77, 1401.84, 1403.7], [1402.77] * 3),
        (1402.77, [1401.18, 1400.95, 1402.8], [1401.157, 1401.157, 1402.77]),
        (1402.77, [1401.515, 1402.8], [1402.77] * 2),  # S I 1401.51 Å, no main line
        # O I, which has no component on C I 1355.85 Å, 55 km / s off, and Mn XVIII 1355.01 Å
        (1355.59767, [1355.6, 1355.76, 1355.853, 1355.03], [1355.59767, 1355.59767, 1355.84826, 1355.014]),
        # a rest wavelength set: its line's on the file's wavelengths, the others as far off, or of no main line
        (1335.7279, [1334.545, 1335.708], [1334.5526, 1335.7279]),
        (1335.842, [1334.66, 1335.85], [1334.6667, 1335.842]),  # 30 km / s off
        (1401.515, [1401.5, 1402.8], [1401.515, 1402.77]),
    ],
)
def test_each_line_s_velocity_is_from_its_own_rest_wavelength(rest, centers, rests):
    speeds = [(center / rest - 1) * constants.c.to_value("km / s") for center in centers]
    for unit, x in (("Angstrom", centers), ("km / s", speeds)):
        model = functools.reduce(operator.add, [models.Const1D(), *(models.Gaussian1D(1, at, 1) for at in x)])
        assert line_rests(model, rest, main_lines(), *fit_maps._to_angstrom(unit, rest)) == [None, *rests]


def test_a_shifted_he_i_line_is_not_its_triplet_s_weak_one():
    lines = [(name, air) for name, air, _ in GROUND_LINES]
    weak, main = 10829.09115, 10830.25011
    for speed in (-35, -20, 0, 20):  # 10829.09 Å is 32 km / s off: the main line, 20 to the blue, read 12 to the red
        one, two = (
            models.Gaussian1D(1, wave * (1 + speed / constants.c.to_value("km / s")), 1) for wave in (weak, main)
        )
        assert line_rests(two, main, lines) == [main]
        if speed in (-20, 0):  # else the weak line is nearer another, unless tied
            assert line_rests(one + two, main, lines) == [weak, main]
            assert line_rests(two + models.Const1D(1) + one, main, lines) == [main, None, weak]
    # Fe I's two are 47 km / s apart, over the 40 a neutral atom's component is shifted
    assert line_rests(models.Gaussian1D(1, 6301.5, 1), 6302.4932, lines) == [6301.5008]


def test_a_line_fixed_at_a_blend_s_weaker_line_is_that_one():
    for center in (1335.6626, np.nextafter(1335.6626, 0)):  # as typed, and as km / s and back rounds it
        assert line_rests(models.Gaussian1D(1, center, 1), 1334.5326, main_lines()) == [1335.6626]


@pytest.mark.parametrize(("separation", "rest"), [(None, 1393.76), (0, 1393.76), (-0.43, 1393.33)])
def test_a_line_tied_by_the_separation_of_two_main_lines_is_the_second(separation, rest):
    """Ni II 1393.33 Å is 92 km / s from Si IV, its window's line, as a second component of Si IV may be."""
    fitter = GaussianConstantFitter(components=[_component(models.Gaussian1D()), _component(models.Gaussian1D())])
    fitter.components[1][1]["mean"]["tie"] = None if separation is None else (0, separation)
    model = fitter.model_cls(mean_0=1393.8, mean_1=1393.37 if separation is None else 1393.8 + separation)
    assert line_rests(model, 1393.76, main_lines()) == [1393.76, rest]
    if separation:  # and with the two in the other order
        fitter.components[1][1]["mean"]["tie"] = (0, -separation)
        model = fitter.model_cls(mean_0=1393.8 + separation, mean_1=1393.8)
        assert line_rests(model, 1393.76, main_lines()) == [rest, 1393.76]


HE_I, C_II = 10830.25011, 1335.7079  # the rest wavelengths of their windows


@pytest.mark.parametrize(
    ("rest", "centers", "tie", "chosen", "rests"),
    [
        (HE_I, [HE_I, 10829.6], None, [None, HE_I], [HE_I, HE_I]),  # its second component, 18 km / s blue
        (HE_I, [10829.09, 10829.6], None, [None, HE_I], [10829.09115, HE_I]),  # beside the weak line, which keeps its own
        (HE_I, [10829.09, 10830.3], None, [None, 10830.3], [10829.09115, 10830.3]),
        (C_II, [1335.2], None, [1334.5326], [1334.5326]),  # 150 km / s red, as in a flare
        (1393.76, [1393.76, 1393.33], None, [None, 1393.33], [1393.76, 1393.33]),  # Ni II in absorption beside Si IV
        # He I 60 km / s blue, nearer Si I 10827.09 Å: the line tied to the one chosen by the two's separation, either way
        (HE_I, [10828.08, 10828.08 - 1.15896], 0, [HE_I, None], [HE_I, 10829.09115]),
        (HE_I, [10828.08 - 1.15896, 10828.08], 0, [None, HE_I], [10829.09115, HE_I]),
        # the center of one chosen that is no main line, and Ni II by its separation from Si IV as with none chosen
        (1393.76, [1393.7, 1393.7], 0, [1393.8, None], [1393.8, 1393.8]),
        (1393.76, [1393.76, 1393.33], 0, [1393.8, None], [1393.8, 1393.33]),
        # three lines at one center: the one chosen for the last is that of all; and one typed for a line is not that of
        # a line tied to another, 0.01 Å from where its tie places it
        (1393.76, [1393.7, 1393.7, 1393.7], 0, [None, None, 1393.8], [1393.8, 1393.8, 1393.8]),
        (1393.76, [1393.2, 1393.76, 1393.66], 1, [1393.65, None, None], [1393.65, 1393.76, 1393.76]),
        # a rest wavelength set 0.02 Å off moves a main line chosen as the others, and no other wavelength
        (C_II + 0.02, [1334.55, 1335.73], None, [1334.5326, None], [1334.5526, C_II + 0.02]),
        (C_II + 0.02, [1334.55, 1335.73], None, [None, C_II + 0.02], [1334.5526, C_II + 0.02]),
        (C_II + 0.02, [1334.55, 1335.73], None, [None, 1335.2], [1334.5526, 1335.2]),
    ],
)
def test_a_rest_wavelength_chosen_is_the_line_s_and_leaves_the_others_theirs(rest, centers, tie, chosen, rests):
    lines = [(name, air) for name, air, _ in GROUND_LINES] if rest == HE_I else main_lines()
    speeds = [(center / rest - 1) * constants.c.to_value("km / s") for center in centers]
    for unit, x in (("Angstrom", centers), ("km / s", speeds)):
        fitter = GaussianConstantFitter(components=[_component(models.Gaussian1D()) for _ in centers])
        for (leaf, _), wave in zip(fitter.components, chosen, strict=True):
            leaf.meta["chosen_rest"] = wave
        for line in range(len(x) if tie is None else tie + 1, len(x)):  # each line after it is tied to it
            fitter.components[line][1]["mean"]["tie"] = (tie, x[line] - x[tie])
        model = fitter.model_cls(**{f"mean_{line}" if len(x) > 1 else "mean": start for line, start in enumerate(x)})
        assert line_rests(model, rest, lines, *fit_maps._to_angstrom(unit, rest)) == rests


def test_the_profile_fit_of_a_window_maps_every_spectrum_into_one_linked_dataset(app, qtbot, scan_path, calls, once):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection = app.data_collection
    collection.append(raster)
    keep_hpc_linked(collection)
    tools = profile(app, raster)
    fitted = fit(qtbot, tools)
    maps = run(app, qtbot, tools)
    # the Profile fit's model, a start per spectrum seeded from it, on dask's processes
    [call] = calls
    start = call["model"]
    assert start.param_names == fitted.param_names
    [wavelengths] = call["world"]
    # the center within the samples fitted, as noise was fitted by lines far outside them, flagged as good fits
    assert start.bounds == {**fitted.bounds, "mean_1": (wavelengths[0].value, wavelengths[-1].value)}
    assert start.mean_1.value.shape == raster.shape[:2]
    np.testing.assert_array_equal(start.stddev_1.value, fitted.stddev_1.value)  # the width kept
    assert (call["fitting_axes"], call["fitter_kwargs"]["filter_non_finite"]) == (2, True)
    assert call["fit_info"] == ("param_cov", "success", "active_mask")  # what irispy reads, not every fit's Jacobian
    assert call["scheduler"].func is dask.local.get_sync  # dask.multiprocessing.get, patched
    assert str(call["data_unit"]) == "DN_IRIS_FUV"
    assert wavelengths.unit == u.AA
    assert LINE[0] <= wavelengths[0].value < wavelengths[-1].value <= LINE[1]
    assert call["data"].shape == (*raster.shape[:2], len(wavelengths))
    missing = np.isnan(call["data"]).all(-1)  # the window's fill, as its mask has it
    assert missing.any()

    assert maps.label == f"{raster.label} Gaussian fit 1402.77"
    assert maps.shape == raster.shape[:2]
    maps_first = ["velocity_1", "fwhm_1", "fwhm_velocity_1", "integrated_intensity_1"]
    labels = [cid.label for cid in maps.main_components]
    assert labels[:9] == [label + end for label in maps_first for end in ("", " error")] + ["quality"]
    assert labels[9:] == [*(label + end for label in fitted.param_names for end in ("", " error")), "Time"]
    units = {cid.label: maps.get_component(cid).units for cid in maps.main_components}
    assert [units[label] for label in (*maps_first, "quality")] == [
        "km / s",
        "Angstrom",
        "km / s",
        str(call["data_unit"] * u.AA),
        "",
    ]
    assert maps.meta == {
        "OBSID": raster.meta["OBSID"],
        "STARTOBS": raster.meta["STARTOBS"],
        "fit_rest_wavelengths": [None, 1402.77],
        "fit_range": (wavelengths[0].value, wavelengths[-1].value),
        "fit_model": fit_maps._model_text(fit_maps._last_fit(raster, fitted)[0]),
        "fit_components": ["Constant", "Gaussian"],
        "fit_per_second": False,
    }
    assert np.isnan(maps["velocity_1"][missing]).all()
    assert (maps["quality"][missing] == 1).all()  # irispy's no fit
    assert LINE[0] <= np.nanmin(maps["mean_1"]) < np.nanmax(maps["mean_1"]) <= LINE[1]
    _, *opened = app.viewers[0]  # the line's intensity, velocity and width side by side, each with its color bar
    names = ["integrated_intensity_1", "velocity_1", "fwhm_velocity_1"]
    assert [viewer.state.layers[0].attribute.label for viewer in opened] == names
    # as fits of noise run away in width, but for a velocity, at 99 % and as far each side of 0
    assert [viewer.state.layers[0].percentile for viewer in opened] == [95, 99, 95]
    first, *others = [viewer.parent().geometry() for viewer in opened]
    assert [(sub.x(), sub.y()) for sub in others] == [(first.width() * n, first.y()) for n in (1, 2)]
    assert all(viewer.toolbar.tools["solar:color_bar"].checked for viewer in opened)
    assert link_hpc(collection) == []
    linked = {cid for link in collection.links for cid in (link.get_to_id(), *link.get_from_ids())}
    assert set(maps.world_component_ids) <= linked


def test_saturated_samples_are_left_out_of_the_fits(app, qtbot, monkeypatch, scan_path, calls, once):
    """
    A sample at the Level 2 ceiling, 16182 DN, a lower bound only, is left out of each spectrum's fit and its start,
    irispy's ``estimate_starting_values`` of the masked cube; the window's mean, whose other pixels are not saturated
    there, keeps it in its Profile fit, which says so.
    """
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    peak = np.argmin(np.abs(describe.wavelengths(raster)[0] - 1402.77))
    with fits.open(scan_path, mode="update", do_not_scale_image_data=True) as hdulist:  # Si IV 1403's raw int16
        hdulist[5].data[:, 10, peak] = 32760
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    assert (raster[raster.main_components[0], :, 10, peak] == 16182).all()
    tools = profile(app, raster)
    fitted = fit(qtbot, tools)
    assert (fitted.meta["saturated"], fitted.meta["partly_saturated"]) == (0, 1)
    handed, starts = [], irispy.fitting.estimate_starting_values
    monkeypatch.setattr(
        irispy.fitting, "estimate_starting_values", lambda *args: handed.append((*args, starts(*args))) or handed[-1][2]
    )
    run(app, qtbot, tools)
    [call] = calls
    [(model, cube, start)] = handed
    np.testing.assert_array_equal(model.parameters, fitted.parameters)  # in Angstrom already
    assert call["model"] is start
    [wavelengths] = call["world"]
    [sample] = np.flatnonzero(wavelengths.value == describe.wavelengths(raster)[0][peak])
    assert cube.mask[:, 10, sample].all()
    np.testing.assert_array_equal(call["data"], np.where(cube.mask, np.nan, cube.data))


def test_a_spectrum_with_fewer_samples_than_free_parameters_is_not_fitted(app, qtbot, scan_path, calls, once):
    """The fewest usable samples 'Fit every spectrum' fits are those the Profile fit does: one per free parameter."""
    with fits.open(scan_path, mode="update", do_not_scale_image_data=True) as hdulist:  # Si IV 1403's raw int16
        hdulist[5].data[:, 10:12] = 0
        [raster] = raster_data([scan_path], ["Si IV 1403"])
        [low, high] = np.searchsorted(describe.wavelengths(raster)[0], LINE)
        for slit, usable in ((10, 3), (11, 4)):  # the others saturated, left out
            hdulist[5].data[:, slit, low + usable : high] = 32760
            hdulist[5].data[:, slit, low + 1 : low + 3] = 100, 60  # a line
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    fitted = fit(qtbot, tools)
    fitter, x = GaussianConstantFitter(), describe.wavelengths(raster)[0][low:high]
    three, four = np.asarray(raster[raster.main_components[0]][0, 10:12, low:high])
    with pytest.raises(ValueError, match="needs at least 4 finite, unsaturated samples in the range, .* and has 3"):
        fitter.fit(x, three, None, fitter.constraints, three >= 16182)
    fitter.fit(x, four, None, fitter.constraints, four >= 16182)
    maps = run(app, qtbot, tools)
    assert (maps["quality"][:, 10] == 1).all()  # irispy's no fit
    assert all(np.isnan(maps[name][:, 10]).all() for name in fitted.param_names)
    assert (maps["quality"][:, 11] != 1).all()
    assert np.isfinite(maps["mean_1"][:, 11]).all()


def test_the_fit_reaches_the_window_in_angstrom_with_its_settings(app, qtbot, monkeypatch, scan_path, calls):
    """
    A fit of DN / s, in nm, with a fixed background, a bound and a rest wavelength set in Settings, reaches the window in
    Angstrom.
    """
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)

    def settings(dialog):
        start, fixed, *_ = dialog.rows["amplitude_0"]
        start.setText("2")
        fixed.setChecked(True)
        _, _, lower, upper, *_ = dialog.rows["mean_1"]
        lower.setText("140.27")
        upper.setText("140.29")
        dialog.rests[1].setEditText("1402.7")

    tools = profile(app, raster, "nm")
    tools.viewer.state.layers[0].attribute = raster.id[f"{raster.main_components[0].label} DN / s"]
    fit_settings(monkeypatch, tools, settings)
    fitted = fit(qtbot, tools, np.divide(LINE, 10))
    maps = run(app, qtbot, tools)
    [call] = calls
    start = call["model"]
    assert start.fixed["amplitude_0"]
    assert (start.amplitude_0.value == 2).all()
    assert start.bounds["mean_1"] == pytest.approx((1402.7, 1402.9))
    assert ((1402.7 <= start.mean_1.value) & (start.mean_1.value <= 1402.9)).all()
    np.testing.assert_allclose(start.stddev_1.value, 10 * fitted.stddev_1.value)
    [wavelengths] = call["world"]
    assert LINE[0] <= wavelengths[0].value < wavelengths[-1].value <= LINE[1]
    assert str(call["data_unit"]) == "DN_IRIS_FUV / s"
    assert maps.get_component("integrated_intensity_1").units == str(call["data_unit"] * u.AA)
    assert " km / s from 1402.7 Å" in tools.ui.text_log.toPlainText()
    assert maps.label == f"{raster.label} Gaussian fit 1402.7"
    assert maps.meta["fit_rest_wavelengths"] == [None, 1402.7]
    velocity = (maps["mean_1"] / 1402.7 - 1) * constants.c.to_value("km / s")
    np.testing.assert_allclose(maps["velocity_1"], velocity, atol=1e-6)


def test_a_parameter_fitted_at_a_bound_of_0_has_quality_3(app, qtbot, monkeypatch, scan_path):
    """
    A background at most 0, below the window's: where the fitter stops at that bound, strictly within it, irispy flags
    the spectrum from the fitter's active mask, as its relative tolerance flags none at 0.
    """
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    fit_settings(monkeypatch, tools, lambda dialog: dialog.rows["amplitude_0"][3].setText("0"))  # its upper bound
    fit(qtbot, tools)
    maps = run(app, qtbot, tools)
    # within scipy's tolerance of an active bound, and converged: irispy's 2 overrides its 3
    at_bound = (maps["amplitude_0"] > -1e-9) & (maps["quality"] != 2)
    assert at_bound.sum() > 100
    assert (maps["quality"][at_bound] == 3).all()


def test_a_fit_in_km_s_maps_as_the_same_fit_in_angstrom(app, qtbot, scan_path, calls, once):
    """The window fit of a Profile fit made against km / s from the rest wavelength, as that of one against Angstrom."""
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    velocities = (LINE * u.AA).to_value(u.km / u.s, u.doppler_optical(REST * u.AA))
    maps = [
        run(app, qtbot, (fit(qtbot, tools, x_range), tools)[1])
        for tools, x_range in ((profile(app, raster), LINE), (profile(app, raster, "km / s"), velocities))
    ]
    angstrom, km_s = calls
    np.testing.assert_array_equal(km_s["world"][0], angstrom["world"][0])  # the same wavelengths
    for name in angstrom["model"].param_names:
        np.testing.assert_allclose(getattr(km_s["model"], name).value, getattr(angstrom["model"], name).value, 1e-6)
    assert [cid.label for cid in maps[1].main_components] == [cid.label for cid in maps[0].main_components]
    for cid in maps[0].main_components[:-1]:  # all but Time
        np.testing.assert_allclose(maps[1][cid.label], maps[0][cid], rtol=1e-6, atol=1e-9, err_msg=cid.label)


@pytest.mark.filterwarnings("ignore:The fit may be unsuccessful")  # a blend 0.05 Å apart, sampled every 0.26 Å
def test_c_ii_built_in_settings_fits_one_spectrum_then_the_window(app, qtbot, monkeypatch, scan_path, calls):
    """
    C II's three lines built in Settings, 1334.53, 1335.66 and 1335.71 Å, the last two a blend: Gaussians on a
    quadratic, the second's and third's centers tied to the first's by their separations and each amplitude at least 0,
    fitted to the mean spectrum of the scan's C II window, then to the window with 'Fit every spectrum' from irispy's
    starts; the report's and the maps' velocities each from their own line, so that the three agree.
    """
    [raster] = raster_data([scan_path], ["C II 1336"])
    app.data_collection.append(raster)
    tools = profile(app, raster)

    def build(dialog):
        click(dialog.table, "Remove")  # the constant
        add_component(dialog, "Gaussian")
        add_component(dialog, "Gaussian")
        add_component(dialog, "Polynomial", 2)
        dialog.rows["mean_0"][0].setText("1334.53")
        for line, separation in ((1, "1.1305"), (2, "1.1756")):
            *_, tie, by = dialog.rows[f"mean_{line}"]
            tie.setCurrentText("mean_0")
            by.setText(separation)
        for line in (0, 1, 2):
            dialog.rows[f"amplitude_{line}"][2].setText("0")

    fit_settings(monkeypatch, tools, build)
    fitted = fit(qtbot, tools, (1333.5, 1336.5))
    assert fitted.mean_1.value - fitted.mean_0.value == pytest.approx(1.1305)
    assert fitted.mean_2.value - fitted.mean_0.value == pytest.approx(1.1756)
    assert [fitted.bounds[f"amplitude_{line}"] for line in (0, 1, 2)] == [(0, None)] * 3
    rests = (1334.5326, 1335.6626, 1335.7079)
    report = re.findall(r"\nvelocity_(\d) = .* km / s from (.*) Å", tools.text_log.toPlainText())
    assert report == [(str(line), str(rest)) for line, rest in enumerate(rests)]
    recorded = astropy.modeling.fitting.parallel_fit_dask  # one iteration each: this checks the model, not the fits
    monkeypatch.setattr(
        astropy.modeling.fitting,
        "parallel_fit_dask",
        lambda **kw: recorded(**{**kw, "fitter_kwargs": {**kw["fitter_kwargs"], "maxiter": 1}}),
    )
    maps = run(app, qtbot, tools)
    [call] = calls
    terms, *limits = maps.meta["fit_model"].split("; ")  # a record of it
    assert [term.split("(")[0] for term in terms.split(" + ")] == ["<Gaussian1D"] * 3 + ["<Polynomial1D"]
    assert "mean=1334." in terms
    assert {"mean_1 = mean_0 * 1 + 1.1305", "mean_2 = mean_0 * 1 + 1.1756", "amplitude_1 >= 0"} <= {*limits}
    assert {name for name, tie in call["model"].tied.items() if tie} == {"mean_1", "mean_2"}
    assert {f"velocity_{line}" for line in (0, 1, 2)} <= {cid.label for cid in maps.main_components}
    fits = np.isfinite(maps["mean_0"])
    assert fits.any()
    np.testing.assert_allclose((maps["mean_2"] - maps["mean_0"])[fits], 1.1756)
    assert maps.label == f"{raster.label} Gaussian + Gaussian + Gaussian fit 1334.5326 + 1335.6626 + 1335.7079"
    assert maps.meta["fit_rest_wavelengths"] == [*rests, None]
    for line, rest in enumerate(rests):
        velocity = (maps[f"mean_{line}"] / rest - 1) * constants.c.to_value("km / s")
        np.testing.assert_allclose(maps[f"velocity_{line}"], velocity, atol=1e-6)
        shift = maps["velocity_0"] * rests[0] / rest  # in Angstrom the same
        np.testing.assert_allclose(maps[f"velocity_{line}"], shift, atol=0.15)  # the separations typed, to 0.5 mÅ


def test_a_stack_s_scans_are_fitted_together_a_chunk_a_task(app, qtbot, monkeypatch, stack_paths, calls):
    [stack] = raster_data(stack_paths, ["Si IV 1403"], stack=True)
    collection = app.data_collection
    collection.append(stack)
    keep_hpc_linked(collection)
    tools = profile(app, stack)
    fit(qtbot, tools)
    # irispy's make_fit_maps runs without WCS_LOCK, as test_linking's analyses (#311)
    entered, fit_maps_ = [], fit_maps._fit_maps

    def trace(frame, event, arg):
        if event == "call" and frame.f_code.co_name == "make_fit_maps":
            entered.append(WCS_LOCK._is_owned())

    def traced(*args):  # on glue-qt's Worker, a QThread, which threading.setprofile_all_threads does not reach
        sys.setprofile(trace)
        try:
            return fit_maps_(*args)
        finally:
            sys.setprofile(None)

    fit_ = astropy.modeling.fitting.parallel_fit_dask

    def untraced(**kw):  # the fits take no WCS, and traced take minutes on a slow runner
        # one iteration each: this checks the scans, not the fits, whose three scans took CI's coverage run past 60 s
        kw["fitter_kwargs"] = {**kw["fitter_kwargs"], "maxiter": 1}
        sys.setprofile(None)
        try:
            return fit_(**kw)
        finally:
            sys.setprofile(trace)

    monkeypatch.setattr(fit_maps, "_fit_maps", traced)
    monkeypatch.setattr(astropy.modeling.fitting, "parallel_fit_dask", untraced)
    maps = run(app, qtbot, tools)
    assert entered == [False]
    assert maps.shape == stack.shape[:-1]
    # the three scans in one call, which has the chunks to keep the processes busy that a small scan's has not, and
    # dask given a chunk a task, where its six a task leave most of them idle
    [call] = calls
    assert (call["data"].shape[:3], call["fitting_axes"]) == (stack.shape[:3], 3)
    assert call["scheduler"].keywords["chunksize"] == 1
    crop = slice(0, call["data"].shape[3])
    assert analysis.slab_rows(stack, crop, scans=True) == [(slice(0, 3), slice(None), slice(None))]
    steps = stack.shape[1]
    monkeypatch.setattr(analysis, "SLAB", steps * stack.shape[2] * crop.stop)  # a scan a slab: each alone again
    alone = [(scan, slice(0, steps), slice(None)) for scan in range(3)]
    assert analysis.slab_rows(stack, crop, scans=True) == analysis.slab_rows(stack, crop) == alone
    [pool] = {call["scheduler"].keywords["pool"] for call in calls}  # one for the run
    with pytest.raises(RuntimeError, match="after shutdown"):
        pool.submit(int)
    assert link_hpc(collection) == []


def test_a_window_is_fitted_slab_by_slab(app, qtbot, monkeypatch, scan_path, calls, once):
    """
    A window of more steps than a slab takes is fitted a slab at a time on one pool, its progress over every slab's
    tasks, into the maps of one fit of the whole window; a slab of missing spectra only, which irispy gives no errors,
    has NaN errors.
    """
    with fits.open(scan_path, mode="update", do_not_scale_image_data=True) as hdulist:  # Si IV 1403's raw int16
        hdulist[5].data[:3] = -32768  # -200 DN, missing
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    fit(qtbot, tools)
    whole = run(app, qtbot, tools)
    progresses, fit_maps_ = [], fit_maps._fit_maps
    monkeypatch.setattr(fit_maps, "_fit_maps", lambda *args: progresses.append(args[-1]) or fit_maps_(*args))
    _, slit, samples = calls[0]["data"].shape
    monkeypatch.setattr(analysis, "SLAB", 3 * slit * samples)  # steps 0-2, 3-5 and 6-7
    slabs = run(app, qtbot, tools)
    assert [call["data"].shape[0] for call in calls[1:]] == [3, 3, 2]
    assert len({call["scheduler"].keywords["pool"] for call in calls[1:]}) == 1  # one for the run
    [progress] = progresses
    assert progress.done == progress.total > 0  # the dialog at 100% as it ends
    assert [cid.label for cid in slabs.main_components] == [cid.label for cid in whole.main_components]
    for cid in whole.main_components:
        np.testing.assert_array_equal(slabs[cid.label], whole[cid], err_msg=cid.label)
    assert np.isnan(slabs["mean_1 error"][:3]).all()


def test_cancel_adds_nothing(app, qtbot, monkeypatch, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection = app.data_collection
    collection.append(raster)
    tools = profile(app, raster)
    fit(qtbot, tools)
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    pressed, posttask = threading.Event(), fit_maps._Progress._posttask  # a fast computer fits all of it before Cancel
    monkeypatch.setattr(fit_maps._Progress, "_posttask", lambda *args: pressed.wait(60) and posttask(*args))
    tools.button_fit_every.click()
    tools.button_fit_every.click()  # while it runs: one run a dataset
    [dialog] = app.findChildren(QtWidgets.QProgressDialog)
    assert dialog.isVisible()
    qtbot.waitUntil(lambda: dialog.maximum() > 0, timeout=60000)  # the tasks counted
    [cancel] = dialog.findChildren(QtWidgets.QPushButton)
    cancel.click()
    pressed.set()
    # after the chunk being fitted, which a slow runner takes seconds over
    qtbot.waitUntil(lambda: not analysis.RUNNING and not app.findChildren(QtWidgets.QProgressDialog), timeout=60000)
    assert len(collection) == 1
    assert shown == [f"Could not fit the line maps\nThe line fit maps of {raster.label} are being computed."]
    assert app.statusBar().currentMessage() == ""


def test_the_fit_of_every_spectrum_ends_with_its_window(qtbot, monkeypatch, scan_path, calls):
    glue_solar.setup()
    app = GlueApplication()  # not given to qtbot, which cannot close a window glue-qt deletes as it closes
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    app.data_collection.append(raster)
    tools = profile(app, raster)
    fit(qtbot, tools)
    gone, starts = threading.Event(), irispy.fitting.estimate_starting_values
    monkeypatch.setattr(irispy.fitting, "estimate_starting_values", lambda *args: gone.wait(60) and starts(*args))
    tools.button_fit_every.click()
    [worker] = analysis.RUNNING
    results = []
    worker.result.connect(results.append)
    app.destroyed.connect(lambda: gone.set())
    qtbot.addWidget(app._reset_session())  # as Open Session and 'Restore last session' replace it
    qtbot.waitUntil(lambda: not analysis.RUNNING, timeout=60000)
    assert results == [None]  # canceled, not fitted to the end


def test_refusals_show_why(app, qtbot, monkeypatch, scan_path):
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection = app.data_collection
    collection.append(raster)
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tools = profile(app, raster, function="sum")
    fit(qtbot, tools)
    tools.button_fit_every.click()
    tools = profile(app, raster)
    tools.viewer.state.x_att = raster.pixel_component_ids[-1]
    fit(qtbot, tools, (12, 20))  # about 1402.77 Å
    tools.button_fit_every.click()
    # the fraction missing, which the 24 pixels missing make a line
    mask = raster.id[f"{raster.main_components[0].label} mask"]
    tools.viewer.state.x_att = raster.world_component_ids[-1]
    tools.viewer.state.layers[0].attribute = mask
    fit(qtbot, tools)
    tools.button_fit_every.click()
    tools.viewer.state.layers[0].attribute = raster.main_components[0]
    fitted = fit(qtbot, tools)
    fitted.mean_1 = 1404.2  # by its wing, which irispy refuses once the run began
    tools.button_fit_every.click()
    monkeypatch.setattr(fit_maps, "rest_wavelength", lambda data: None)
    tools.button_fit_every.click()
    title = "Could not fit the line maps\n"
    assert all(text.startswith(title) for text in shown)
    last = f"The last IRIS fit of {raster.label}"
    assert [text.removeprefix(title) for text in shown] == [
        f"{last} is of the sum of its spectra, which scales its amplitudes: fit their Mean or Median.",
        f"{last} is against pixels: fit against its wavelength, in a length such as Angstrom or in km / s.",
        f"{last} is of {mask.label}: fit its values, in DN or DN / s.",
        f"{last} has a line at 1404.200 Å, outside the wavelengths fitted, 1401.938 to 1403.465 Å: fit again over a "
        "range with the line inside it.",
        f"{raster.label} has no rest wavelength: set one with 'Set rest wavelength…'.",
    ]
    assert len(collection) == 1
    assert not analysis.RUNNING


def test_a_km_s_fit_of_a_layer_not_the_reference_data_is_refused(app, qtbot, monkeypatch, scan_path):
    """glue converts every layer's x to km / s from the reference data's rest wavelength: another layer's has none."""
    first, second = (raster_data([scan_path], ["Si IV 1403"])[0] for _ in range(2))
    app.data_collection.extend([first, second])
    app.data_collection.add_link(LinkSame(first.world_component_ids[-1], second.world_component_ids[-1]))
    tools = profile(app, second, "km / s")
    tools.viewer.add_data(first)  # its layer last, so its fit the newest
    fit(qtbot, tools, (LINE * u.AA).to_value(u.km / u.s, u.doppler_optical(REST * u.AA)))
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tools.button_fit_every.click()
    refusal = (
        f"The last IRIS fit of {first.label} is against km / s from the viewer's reference data: make {first.label} "
        "the reference data and fit again."
    )
    assert shown == [f"Could not fit the line maps\n{refusal}"]
    assert len(app.data_collection) == 2
    assert not analysis.RUNNING
