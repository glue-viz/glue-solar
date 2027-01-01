"""The IRIS fitters in glue's Fit tab: what each fits, its Settings and its report (`glue_solar.fitters`)."""

import json
import re
import warnings

import numpy as np
import pytest
from glue.config import fit_plugin
from glue.core import Data
from glue.core.fitters import PolynomialFitter
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue_qt.app.application import GlueApplication
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.profile.profile_tools import ProfileTools
from matplotlib.colors import to_hex, to_rgb
from qtpy.QtCore import QCoreApplication, QEvent
from qtpy.QtGui import QFocusEvent
from qtpy.QtTest import QTest
from qtpy.QtWidgets import QFileDialog, QPushButton

from astropy.modeling import models
from astropy.modeling.fitting import TRFLSQFitter
from astropy.utils.exceptions import AstropyUserWarning
from astropy.wcs import WCS

import glue_solar
from glue_solar import fitters, glue_patches
from glue_solar.fitters import (
    GaussianConstantFitter,
    LorentzianConstantFitter,
    MoffatConstantFitter,
    TwoGaussiansFitter,
    VoigtConstantFitter,
    _component,
    _label,
    _measures,
    _Settings,
)
from glue_solar.lines import main_lines
from glue_solar.sources.loaders.iris import raster_data
from glue_solar.tests.helpers import add_component, click, fit_settings, restore


def reported(tools):
    """The lines of the report on ``tools``, a Fit tab, without the error of each value."""
    return re.sub(r" ± [^ \n]+", "", tools.text_log.toPlainText()).splitlines()


def iris_fitter(*leaves):
    """The IRIS fitter of the components ``leaves``, astropy models."""
    return GaussianConstantFitter(components=[_component(leaf) for leaf in leaves])


def test_profile_fit_tab_fits_a_gaussian_on_a_constant(app, qtbot, monkeypatch, tmp_path):
    glue_solar.setup()
    assert list(fit_plugin).count(GaussianConstantFitter) == 1
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1355, "CDELT1": 0.025})
    x = 1355 + 0.025 * np.arange(49)
    y = 3 + 40 * np.exp(-0.5 * ((x - 1355.62) / 0.04) ** 2)
    y[0] = np.nan  # fill
    data = Data(label="O I", flux=y, coords=wcs)
    data.meta.update(NWIN=1, TDESC1="O I 1356", TWAVE1=1355.6)  # a window named for its line, beside C I and Mn XVIII
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[0]
    viewer.state.x_display_unit = "Angstrom"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    functions = [tools.combosel_fit_function.itemText(i) for i in range(tools.combosel_fit_function.count())]
    assert functions[-5:] == [  # after glue's own
        f"{line} + constant" for line in ("Gaussian", "Two Gaussians", "Lorentzian", "Moffat", "Voigt")
    ]
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1354, 1356.5

    def fit():
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "km / s" in tools.text_log.toPlainText())
        return reported(tools)

    # the fill left out, its center and its velocity from the rest wavelength, O I 1355.59767, or one set, on a line of
    # its own: the center's ended with it, and a laptop's narrow report cut the rest wavelength
    assert fit()[-4:] == [
        "center_1 = 1355.620000",
        "velocity_1 = +4.94 km / s from 1355.59767 Å",
        f"fwhm_velocity_1 = {0.04 * np.sqrt(8 * np.log(2)) / 1355.59767 * 299792.458:.2f} km / s",
        f"integrated_intensity_1 = {40 * 0.04 * np.sqrt(2 * np.pi):.5g} Å",  # its values have no unit
    ]
    data.meta["rest_wavelength"] = 1355.65
    assert fit()[-3] == "velocity_1 = -6.63 km / s from 1355.65 Å"
    del data.meta["rest_wavelength"]
    viewer.state.layers[0].visible = False  # no layer to fit: nothing reported, not a traceback
    tools.ui.text_log.clear()
    tools.ui.button_fit.click()
    tools.wait_for_fit()
    qtbot.waitUntil(tools.ui.button_fit.isEnabled)
    assert tools.text_log.toPlainText() == ""
    viewer.state.layers[0].visible = True
    model, _ = GaussianConstantFitter().build_and_fit(x, y)
    assert model.parameters == pytest.approx([3, 40, 1355.62, 0.04])
    model, _ = GaussianConstantFitter().build_and_fit(x, 50 - y)
    assert model.parameters == pytest.approx([47, -40, 1355.62, 0.04])  # absorption
    fitter = GaussianConstantFitter()
    for lower in (None, -1):  # an upper bound alone, as Settings sets it, or with a lower one below 0
        fitter.components[1][1]["stddev"]["limits"] = (lower, 0.1)
        assert fitter.build_and_fit(x, y)[0].bounds["stddev_1"] == (0, 0.1)  # positive

    # a Lorentzian on a linear background, composed in Settings, reaches the next fit
    def compose(dialog):
        for _ in range(2):
            click(dialog.table, "Remove")
        add_component(dialog, "Linear")
        add_component(dialog, "Lorentzian")

    fit_settings(monkeypatch, tools, compose)
    lines = fit()
    assert [line.split(" ")[0] for line in lines[3:8]] == ["amplitude_1", "fwhm_1", "intercept_0", "slope_0", "x_0_1"]
    assert float(lines[-4].split()[2]) == pytest.approx(1355.62, abs=1e-3)  # a Lorentzian's
    x = 1355 + 0.025 * np.arange(49)
    y = 3 + 0.5 * (x - 1355) + 40 / (1 + ((x - 1355.62) / 0.03) ** 2)
    fitter = iris_fitter(models.Linear1D(), models.Lorentz1D())
    model, _ = fitter.build_and_fit(x, y)
    assert model.parameters == pytest.approx([0.5, 3 - 0.5 * 1355, 40, 1355.62, 0.06])  # the intercept at 0 Å
    fitter.components[0][1]["slope"].update(value=0.25, fixed=True)  # it starts flat
    assert fitter.build_and_fit(x, y)[0].slope_0.value == 0.25
    # a Lorentzian starts from the width a Gaussian's standard deviation is from
    starts = GaussianConstantFitter().parameter_guesses(x, y, None)
    widths = iris_fitter(models.Const1D(), models.Lorentz1D()).parameter_guesses(x, y, None)
    assert widths["fwhm_1"] == pytest.approx(starts["stddev_1"] * np.sqrt(8 * np.log(2)))
    # a session keeps the Profile viewer with the fitter chosen
    app.save_session(str(tmp_path / "fit.glu"))
    restored = restore(qtbot, monkeypatch, tmp_path / "fit.glu", show=True)
    assert [type(viewer) for viewer in restored.viewers[0]] == [ProfileViewer]


@pytest.mark.parametrize(
    ("function", "line", "fwhm", "integral"),
    [
        (LorentzianConstantFitter, models.Lorentz1D(40, 1402.8, 0.1), 0.1, 6.2832),  # pi / 2 x 40 x 0.1
        # 0.16 (sqrt(2) - 1)^0.5, and pi / 2 x 40 x 0.08
        (MoffatConstantFitter, models.Moffat1D(40, 1402.8, 0.08, 2), 0.10298, 5.0265),
        (MoffatConstantFitter, models.Moffat1D(-40, 1402.8, 0.08, 2), 0.10298, -5.0265),
        # 0.5346 x 0.05 + (0.2166 x 0.05^2 + 0.1^2)^0.5, and its Lorentzian's pi / 2 x 60 x 0.05
        (VoigtConstantFitter, models.Voigt1D(1402.8, 60, 0.05, 0.1), 0.1294, 4.7124),
    ],
)
def test_each_function_fits_its_line_without_settings(function, line, fwhm, integral):
    x = 1401.5 + 0.025 * np.arange(105)
    fitted = model, _ = function().build_and_fit(x, 50 + line(x))
    assert model.parameters == pytest.approx([50, *line.parameters], rel=1e-3)
    # the width and integral of the profile itself, on a fine grid
    fine = np.linspace(-50, 50, 1_000_001)
    profile = line(1402.8 + fine) / line(1402.8)
    assert np.ptp(fine[profile >= 0.5]) == pytest.approx(fwhm, rel=2e-3)
    assert np.trapezoid(line(1402.8 + fine), fine) == pytest.approx(integral, rel=2e-3)
    model.meta.update(rest_wavelength=1402.77, lines=main_lines(), x_unit="Angstrom", y_unit="DN")
    *_, center, velocity, width, area = function().summarize(fitted, x, x).splitlines()
    assert re.fullmatch(r"center_1 = 1402\.80000. ± [^ ]+", center)
    assert re.fullmatch(r"velocity_1 = \+6\.41 ± [^ ]+ km / s from 1402\.77 Å", velocity)  # 0.03 Å
    assert float(width.split(" ")[2]) == pytest.approx(fwhm / 1402.77 * 299792.458, abs=0.01)
    assert float(area.split(" ")[2]) == pytest.approx(integral, rel=1e-4)
    # their slopes, which their errors come from: each measure's change with each parameter's
    for number, (value, slopes) in enumerate(_measures(line)):
        for name in line.param_names:
            moved, step = line.copy(), 1e-6 * getattr(line, name).value
            setattr(moved, name, getattr(line, name).value + step)
            slope = (_measures(moved)[number][0] - value) / step
            assert slopes.get(name, 0) == pytest.approx(slope, rel=1e-4, abs=1e-8), name


def test_a_line_between_two_samples_has_no_errors():
    """Its parameters change the model at no sample: astropy gives them a variance of 0, and irispy's maps NaN."""
    x = 1401.5 + 0.025 * np.arange(105)
    fitter = iris_fitter(models.Const1D(), models.Gaussian1D())
    for name, start in (("amplitude", 5), ("mean", x[50] + 0.01), ("stddev", 1e-4)):
        fitter.components[1][1][name]["value"] = start
    fitted = fitter.build_and_fit(x, 50 + np.random.default_rng(0).normal(0, 1, x.size))
    fitted[0].meta.update(rest_wavelength=1402.77, lines=main_lines(), x_unit="Angstrom", y_unit="DN")
    assert (np.diag(fitted[1].fit_info["param_cov"])[1:] == 0).all()
    report = fitter.summarize(fitted, x, x).splitlines()
    assert [line.split(" ")[0] for line in report if "±" in line] == ["amplitude_0"]


@pytest.mark.parametrize(
    "function",
    [
        GaussianConstantFitter,
        TwoGaussiansFitter,
        LorentzianConstantFitter,
        MoffatConstantFitter,
        VoigtConstantFitter,
    ],
)
def test_a_fit_is_the_same_whatever_the_size_of_the_values(function):
    """An SST cube's, of 1e-8, ended where it started, a third off a line's integral, and 'Converged'."""
    x = 6302.2 + 0.02 * np.arange(36)
    y = 4 - (models.Lorentz1D(1.5, 6302.5, 0.12) + models.Gaussian1D(0.4, 6302.62, 0.05))(x)
    y += np.random.default_rng(0).normal(0, 0.02, len(x))
    (model, fitter), (small, small_fitter) = [function().build_and_fit(x, y * scale) for scale in (1, 1e-8)]
    scales = [1e-8 if name.startswith("amplitude") else 1 for name in model.param_names]
    np.testing.assert_allclose(small.parameters, model.parameters * scales, rtol=1e-6)
    errors, small_errors = (np.sqrt(np.diag(f.fit_info["param_cov"])) for f in (fitter, small_fitter))
    np.testing.assert_allclose(small_errors, errors * scales, rtol=1e-6)


@pytest.mark.parametrize(
    "function",
    [
        GaussianConstantFitter,
        TwoGaussiansFitter,
        LorentzianConstantFitter,
        MoffatConstantFitter,
        VoigtConstantFitter,
    ],
)
def test_a_fit_is_the_same_whatever_the_unit_of_the_wavelengths(function):
    """In metres, as an NDCube's, scipy started every width at 1e-10, an Angstrom: 'Converged', far too wide."""
    x = 6302.2 + 0.02 * np.arange(36)
    y = 4 - (models.Lorentz1D(1.5, 6302.5, 0.12) + models.Gaussian1D(0.4, 6302.62, 0.05))(x)
    y += np.random.default_rng(0).normal(0, 0.02, len(x))
    (model, fitter), (small, small_fitter) = [function().build_and_fit(x * unit, y) for unit in (1, 1e-10)]
    scales = [1 if name.startswith(("amplitude", "alpha")) else 1e-10 for name in model.param_names]
    # to scipy's tolerance, as the fit in Angstrom is not scaled
    np.testing.assert_allclose(small.parameters, model.parameters * scales, rtol=5e-3)
    errors, small_errors = (np.sqrt(np.diag(f.fit_info["param_cov"])) for f in (fitter, small_fitter))
    np.testing.assert_allclose(small_errors, errors * scales, rtol=2e-2)


def test_bounds_ties_and_a_sloped_background_fit_the_same_in_metres():
    x = 1402.0 + 0.0254 * np.arange(60)
    y = 10 + 3 * (x - 1402.7) + 80 * np.exp(-0.5 * ((x - 1402.62) / 0.07) ** 2)
    y += 40 * np.exp(-0.5 * ((x - 1402.97) / 0.07) ** 2) + np.random.default_rng(1).normal(0, 1, len(x))
    fits = []
    for unit in (1, 1e-10):
        fitter = iris_fitter(models.Linear1D(), models.Gaussian1D(), models.Gaussian1D())
        fitter.components[1][1]["mean"].update(value=1402.6 * unit, limits=(1402.5 * unit, 1402.7 * unit))
        fitter.components[2][1]["mean"]["tie"] = (1, 0.35 * unit)
        fitter.components[2][1]["stddev"]["limits"] = (None, 0.2 * unit)
        fits.append(fitter.build_and_fit(x * unit, y))
    (model, fitter), (small, small_fitter) = fits
    scales = {"slope": 1e10, "intercept": 1, "amplitude": 1, "mean": 1e-10, "stddev": 1e-10}
    scales = np.array([scales[name.rpartition("_")[0]] for name in model.param_names])
    np.testing.assert_allclose(small.parameters, model.parameters * scales, rtol=1e-3)
    assert small.mean_1.bounds == (1402.5e-10, 1402.7e-10)  # as set, and the tie
    assert small.tied["mean_2"].args == ("mean_1", 1, 0.35e-10)
    free = [not (model.fixed[name] or model.tied[name]) for name in model.param_names]
    errors, small_errors = (np.sqrt(np.diag(f.fit_info["param_cov"])) for f in (fitter, small_fitter))
    np.testing.assert_allclose(small_errors, errors * scales[free], rtol=1e-2)
    assert "center_1 = 1.4026" in GaussianConstantFitter().summarize(fits[1], x * 1e-10, y)  # not 0.000000


@pytest.mark.parametrize("velocity", [-38, -12, 22, 50])
def test_a_shifted_blend_tied_by_its_centers_is_fitted_where_it_is(velocity):
    """
    The guide's C II recipe. 22 km / s to the red of the start, the blend's weak line had two samples of the strong
    one's wing to start from and ended a tenth of a sample wide: 'Converged', the velocity 12 of its errors off. At -38
    the first fit does not converge, and its warning is not the kept one's.
    """
    x = 1334.1 + 0.02596 * np.arange(81)
    rests, shift = (1334.5326, 1335.6626, 1335.7079), 1334.5326 * velocity / 299792.458
    y = 5 + sum(a * np.exp(-0.5 * ((x - c - shift) / 0.119) ** 2) for a, c in zip((283, 46, 390), rests, strict=True))
    y += np.random.default_rng(2).normal(0, 0.5, len(x))
    fitter = iris_fitter(models.Const1D(), *(models.Gaussian1D() for _ in rests))
    fitter.components[1][1]["mean"]["value"] = 1334.53
    fitter.components[2][1]["mean"]["tie"], fitter.components[3][1]["mean"]["tie"] = (1, 1.13), (1, 1.1753)
    for _, settings in fitter.components[1:]:
        settings["amplitude"]["limits"] = (0, None)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        model, astropy_fitter = fitter.build_and_fit(x, y)
    assert astropy_fitter.fit_info["success"]
    assert model.mean_1.value == pytest.approx(rests[0] + shift, abs=1e-3)
    assert model.stddev_2.value == pytest.approx(0.119, rel=0.2)
    assert fitter.components[1][1]["mean"]["value"] == 1334.53  # Settings' start stays


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("function", [GaussianConstantFitter, LorentzianConstantFitter])
def test_a_line_that_fills_the_range_is_not_fitted_upside_down(function, sign):
    x = 1402.45 + 0.025 * np.arange(29)  # 1.5 times the line's full width at half maximum
    model, _ = function().build_and_fit(x, 100 + sign * models.Gaussian1D(60, 1402.8, 0.2)(x))
    _, height, center, _ = model.parameters
    assert (np.sign(height), center) == (sign, pytest.approx(1402.8, abs=0.02))


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("function", [GaussianConstantFitter, LorentzianConstantFitter])
def test_a_line_at_an_end_of_the_range_is_not_fitted_upside_down(function, sign):
    """An IRIS spectrum's Si IV 1402.77, its peak the last but two of the samples."""
    x = 1402.3706 + 0.02545 * np.arange(20)
    y = np.array([-15, -3, 6, 16, 10, 1, -3, 3, 6, 15, 16, 27, 35, 77, 134, 179, 221, 224, 211, 206]) / 4
    model, _ = function().build_and_fit(x, 10 + sign * y)
    _, height, center, _ = model.parameters
    assert (np.sign(height), center) == (sign, pytest.approx(1402.81, abs=0.02))


def test_two_lines_at_the_ends_of_the_range_are_not_fitted_upside_down():
    x = np.linspace(1334.3, 1335.95, 64)
    fitter = GaussianConstantFitter()
    fitter.components.append(_component(models.Gaussian1D()))
    y = 10 + models.Gaussian1D(60, 1334.53, 0.1)(x) + models.Gaussian1D(80, 1335.71, 0.1)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.parameters == pytest.approx([10, 60, 1334.53, 0.1, 80, 1335.71, 0.1], rel=1e-3)


def test_two_gaussians_are_both_up_or_both_down():
    """An SST spectrum's H-beta core, in 1e-9 W / (Hz sr m²), whose range ends in a rise on one side alone."""
    x = np.r_[4859.506:4860.806:6j, 4860.871:4861.846:16j, 4862.105:4863.145:5j]
    y = [28.7, 19.7, 29.5, 28.3, 26.1, 21.0, 19.1, 16.7, 13.8, 11.7, 10.0, 9.0, 8.2, 8.7, 9.5, 11.3, 12.9, 15.8]
    y += [18.3, 19.6, 20.5, 21.7, 27.6, 29.2, 30.2, 32.8, 33.5]
    model, _ = TwoGaussiansFitter().build_and_fit(x, np.array(y))
    assert model.amplitude_1 * model.amplitude_2 > 0


def test_a_line_with_two_equal_top_samples_starts_one_line():
    x = 1333.8 + 0.0255 * np.arange(103)
    y = 10 + models.Gaussian1D(60, 1334.53, 0.1)(x) + models.Gaussian1D(80, 1335.71, 0.1)(x)
    top = np.argmax(y)
    y[top - 1 : top + 2] = 90, 88, 90
    fitter = GaussianConstantFitter()
    fitter.components.append(_component(models.Gaussian1D()))
    model, _ = fitter.build_and_fit(x, y)
    assert [model.mean_1, model.mean_2] == pytest.approx([1334.53, 1335.71], abs=0.01)


def test_a_script_constrains_a_fit_as_glue_s_own():
    x = 1402.2 + 0.0255 * np.arange(48)
    fitter = GaussianConstantFitter(mean_1=1402.85)
    fitter.set_constraint("mean_1", fixed=True)
    fitter.set_constraint("amplitude_1", limits=(0, 40))
    assert fitter.constraints["mean_1"] == {"value": 1402.85, "fixed": True, "limits": None}
    model, _ = fitter.build_and_fit(x, 3 + models.Gaussian1D(50, 1402.8, 0.1)(x))
    assert model.mean_1 == 1402.85
    assert model.amplitude_1 <= 40
    with pytest.raises(KeyError, match="mean"):  # the name of a line alone, not of one of a sum
        fitter.set_constraint("mean", fixed=True)


def test_a_fit_of_float32_values_stays_within_its_bounds():
    x = 1402.2 + 0.0255 * np.arange(48)
    fitter = GaussianConstantFitter()
    for limit in np.arange(40.1, 45, 0.1):
        fitter.components[1][1]["amplitude"]["limits"] = (0, limit)
        model, _ = fitter.build_and_fit(x, (3 + models.Gaussian1D(50, 1402.8, 0.1)(x)).astype("float32"))
        assert model.amplitude_1 <= limit


def test_a_line_placed_among_others_is_not_fitted_as_the_gap_between_them():
    x = np.linspace(1334.3, 1335.95, 64)
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"]["value"] = 1334.53
    y = 10 + models.Gaussian1D(60, 1334.53, 0.1)(x) + models.Gaussian1D(80, 1335.71, 0.1)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.amplitude_1 > 0
    assert model.mean_1 == pytest.approx(1334.53, abs=0.02)


@pytest.mark.parametrize("center", [{"value": 1402.8}, {"value": 1402.8, "fixed": True}, {"limits": (1402.7, 1402.9)}])
def test_a_line_that_fills_the_range_is_not_fitted_upside_down_where_its_center_is_set(center):
    x = 1402.45 + 0.025 * np.arange(29)
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"].update(center)
    model, _ = fitter.build_and_fit(x, 100 + models.Gaussian1D(60, 1402.8, 0.2)(x))
    assert model.parameters == pytest.approx([100, 60, 1402.8, 0.2], rel=1e-3)


def test_a_center_s_start_off_the_peak_does_not_turn_a_clear_line_upside_down():
    # Si IV 1402.77 of IRIS on 2015-06-22, its peak 6 samples from the start
    y = [4, 3, -2, 2, -5, 11, 7, 0, 14, 74, 216, 412, 542, 560, 531, 480, 464, 426, 311, 206, 137, 75, 43, 24]
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"]["value"] = 1402.65
    model, _ = fitter.build_and_fit(1402.473 + 0.02544 * np.arange(24), np.array(y, float))
    assert model.amplitude_1 == pytest.approx(579, rel=0.02)
    assert model.mean_1 == pytest.approx(1402.835, abs=0.01)


def test_bounds_on_a_line_s_center_pick_it_among_stronger_ones():
    x = np.linspace(1334, 1336.2, 86)
    fitter = GaussianConstantFitter()
    fitter.components[1][1]["mean"]["limits"] = (1334.3, 1334.8)
    y = 10 + models.Gaussian1D(40, 1334.53, 0.05)(x) + models.Gaussian1D(120, 1335.71, 0.05)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.mean_1 == pytest.approx(1334.53, abs=0.01)
    assert model.amplitude_1 == pytest.approx(40, rel=0.2)


@pytest.mark.parametrize(
    ("first", "second", "centers"),
    [
        ((1335.4, 1336), (1334.3, 1334.8), [1335.71, 1334.53]),
        (None, (1334.3, 1334.8), [1335.71, 1334.53]),
        ((1334.3, 1335.8), (1334.4, 1336), [1334.53, 1335.71]),  # in the order of wavelength where both hold either
    ],
)
def test_each_of_two_lines_starts_at_a_peak_within_its_center_s_bounds(first, second, centers):
    x = np.linspace(1334, 1336.2, 86)
    fitter = GaussianConstantFitter()
    fitter.components.append(_component(models.Gaussian1D()))
    for (_, settings), limits in zip(fitter.components[1:], (first, second)):
        settings["mean"]["limits"] = limits
    y = 10 + models.Gaussian1D(40, 1334.53, 0.05)(x) + models.Gaussian1D(120, 1335.71, 0.05)(x)
    model, _ = fitter.build_and_fit(x, y)
    assert [model.mean_1, model.mean_2] == pytest.approx(centers, abs=0.01)


def test_a_voigt_converges_on_a_gaussian_in_noise():
    """Its Lorentzian width then goes as low as it may, in more iterations than astropy's 100."""
    x = 1401.5 + 0.025 * np.arange(105)
    line = models.Gaussian1D(300, 1402.8, 0.09)(x)
    for noise in np.random.default_rng(0).normal(0, 4, (10, len(x))):
        model, fitter = VoigtConstantFitter().build_and_fit(x, 300 + line + noise)
        assert fitter.fit_info["success"]
        assert min(model.fwhm_L_1.value, model.fwhm_G_1.value) >= 0.00249  # a tenth of a sample


def test_a_moffat_starts_as_wide_as_its_line_whatever_the_shape_set():
    x = 1401.5 + 0.025 * np.arange(105)
    fitter, widths = MoffatConstantFitter(), []
    for alpha in (None, 4):
        fitter.components[1][1]["alpha"]["value"] = alpha
        gamma = fitter.parameter_guesses(x, models.Gaussian1D(40, 1402.8, 0.1)(x), None)["gamma_1"]
        widths.append(2 * gamma * (2 ** (1 / (alpha or 1)) - 1) ** 0.5)
    assert widths == [pytest.approx(0.225), pytest.approx(0.225)]  # the nine samples above half the peak


def test_a_voigt_s_width_bounded_below_what_it_is_fitted_from_says_so():
    x = 1401.5 + 0.025 * np.arange(105)
    fitter = VoigtConstantFitter()
    fitter.components[1][1]["fwhm_G"]["limits"] = (None, 0.002)
    with pytest.raises(ValueError, match="fwhm_G_1 is bounded to 0.002 at most and fitted from a tenth of a sample, 0.0025"):
        fitter.build_and_fit(x, 50 + models.Lorentz1D(40, 1402.8, 0.1)(x))


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize(
    "lines",  # by their centers
    [
        [(60, 1402.77, 0.05), (20, 1402.8, 0.15)],  # a narrow core on a broad wing, one peak
        [(60, 1402.6, 0.06), (40, 1402.95, 0.08)],  # two peaks, the median above their reversal
        [(39, 1402.6, 0.12), (60, 1402.73, 0.06)],  # found from the two most prominent peaks alone
        [(23, 1402.34, 0.03), (60, 1402.61, 0.1)],  # and from one Gaussian and what it leaves
    ],
)
def test_two_gaussians_fit_a_core_and_its_wing_and_two_peaks(sign, lines):
    x = 1402.2 + 0.025 * np.arange(49)
    blend = models.Gaussian1D(*lines[0]) + models.Gaussian1D(*lines[1])
    model, _ = TwoGaussiansFitter().build_and_fit(x, 100 + sign * blend(x))
    found = sorted(np.reshape(model.parameters[1:], (2, 3)).tolist(), key=lambda line: line[1])
    assert found == [pytest.approx([sign * height, *line], rel=1e-3) for height, *line in lines]


@pytest.mark.parametrize("sign", [1, -1])
def test_two_gaussians_on_one_line_keep_the_second_within_the_range(sign):
    """Not of any height in between two samples, thousands of times the line's intensity, or centered far outside."""
    x = 1402.2 + 0.025 * np.arange(49)
    line = models.Gaussian1D(60, 1402.77, 0.05)(x)
    model, fitter = TwoGaussiansFitter().build_and_fit(x, 100 + sign * (line + np.where(np.arange(49) == 30, 30, 0)))
    assert fitter.fit_info["success"]
    assert min(model.stddev_1.value, model.stddev_2.value) == pytest.approx(0.025 / 2.3548, rel=1e-4)
    for number in (1, 2):
        assert model.bounds[f"stddev_{number}"] == pytest.approx((0.025 / 2.3548, 1.2 / 2.3548), rel=1e-4)
        assert model.bounds[f"mean_{number}"] == pytest.approx((1402.2, 1403.4), abs=1e-6)


@pytest.mark.parametrize("step", [1, -1])
def test_two_gaussians_put_the_bluer_of_two_peaks_first(step):  # and on wavelengths that descend
    x = 1402.2 + 0.025 * np.arange(49)
    blend = models.Gaussian1D(60, 1402.6, 0.09) + models.Gaussian1D(60, 1402.95, 0.06)
    for noise in np.random.default_rng(0).normal(0, 1, (5, len(x))):  # several starts reach the same fit
        model, _ = TwoGaussiansFitter().build_and_fit(x[::step], (100 + blend(x) + noise)[::step])
        assert (model.mean_1.value, model.mean_2.value) == pytest.approx((1402.6, 1402.95), abs=0.01)


def test_two_gaussians_started_or_bounded_apart_in_settings_fit_as_any_two_lines():
    x = 1402.2 + 0.025 * np.arange(49)
    y = 100 + (models.Gaussian1D(60, 1402.77, 0.05) + models.Gaussian1D(20, 1402.8, 0.15))(x)
    fitter = TwoGaussiansFitter()
    fitter.components[2][1]["mean"]["value"] = 1403.2  # where no line is, so the fit from there is not the closest
    model, _ = fitter.build_and_fit(x, y)
    plain, _ = GaussianConstantFitter(components=fitter.components).build_and_fit(x, y)
    np.testing.assert_array_equal(model.parameters, plain.parameters)
    fitter = TwoGaussiansFitter()  # one line in emission, one in absorption
    fitter.components[1][1]["amplitude"]["limits"], fitter.components[2][1]["amplitude"]["limits"] = (0, None), (None, 0)
    y = 300 + (models.Gaussian1D(200, 1402.6, 0.12) + models.Gaussian1D(-100, 1403, 0.05))(x)
    model, _ = fitter.build_and_fit(x, y)
    assert model.parameters == pytest.approx([300, 200, 1402.6, 0.12, -100, 1403, 0.05], rel=1e-4)


def test_a_fit_that_does_not_converge_says_so_and_why():
    x = 1355 + 0.025 * np.arange(49)
    y = 3 + 40 * np.exp(-0.5 * ((x - 1355.62) / 0.04) ** 2)
    start = models.Const1D(3) + models.Gaussian1D(30, 1355.6, 0.05)
    for iterations, said in (
        (100, r"Converged in \d+ iterations"),
        (1, "Not converged: The maximum number of function evaluations is exceeded."),
    ):
        fitter = TRFLSQFitter()
        with warnings.catch_warnings():  # astropy's own, which no one sees in glue
            warnings.simplefilter("ignore", AstropyUserWarning)
            model = fitter(start, x, y, maxiter=iterations)
        [line, blank, amplitude, *_] = GaussianConstantFitter().summarize((model, fitter), x, y).splitlines()
        assert re.fullmatch(said, line)
        assert (blank, amplitude.split()[0]) == ("", "amplitude_0")


def test_profile_viewers_keep_their_own_fitter_settings(app, qtbot, monkeypatch):
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1355, "CDELT1": 0.025})
    x = 1355 + 0.025 * np.arange(49)
    data = Data(label="O I", flux=3 + 40 * np.exp(-0.5 * ((x - 1355.62) / 0.04) ** 2), coords=wcs)
    data.meta.update(NWIN=1, TDESC1="O I 1356", TWAVE1=1355.6)
    app.data_collection.append(data)
    viewers = [app.new_data_viewer(ProfileViewer, data=data) for _ in range(2)]
    for viewer in viewers:
        viewer.state.x_att = data.world_component_ids[0]
        viewer.state.x_display_unit = "Angstrom"
        viewer.toolbar.active_tool = "profile-analysis"
    first, second = [viewer.toolbar.tools["profile-analysis"]._profile_tools for viewer in viewers]

    def fit(tools):
        tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1354, 1356.5
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: bool(tools.text_log.toPlainText()))
        return reported(tools)

    def bound(dialog):
        _, _, lower, upper, *_ = dialog.rows["mean_1"]
        lower.setText("1355.63")  # above the line's center and its start, the sample at 1355.625, clipped to it
        upper.setText("1355.7")

    first.fit_function = GaussianConstantFitter
    fit_settings(monkeypatch, first, bound)
    assert float(fit(first)[-4].split()[2]) == pytest.approx(1355.63, abs=1e-5)
    second.fit_function = GaussianConstantFitter
    assert fit(second)[-4] == "center_1 = 1355.620000"  # the other viewer's bound left out
    second.fit_function = PolynomialFitter
    fit_settings(monkeypatch, second, lambda dialog: dialog.widgets["degree"].setValue(1))
    assert len(fit(second)[2:]) == 2  # a line's coefficients, not those of glue's default degree, 3


def test_the_iris_fit_leaves_saturated_samples_out(app, qtbot, monkeypatch):
    """
    A Point's spectrum of a raster window whose line peaks 4x over the Level 2 ceiling, its core stored at 16182 DN, a
    lower bound only: the IRIS fit leaves those samples out, says how many and fits the line above the ceiling, as for
    the Mean of a region where every pixel is so; a Point's spectrum with none says nothing more; the Mean of the
    window, where some pixels are not saturated, keeps them, biased low, and says how many.
    """
    x = 1355 + 0.025 * np.arange(49)
    line = 100 + 4 * 16182 * np.exp(-0.5 * ((x - 1355.6) / 0.04) ** 2)
    values = np.stack([np.minimum(line, 16182)] * 2 + [line / 100])[:, None]  # (step, slit, wavelength)
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1355, "CDELT1": 0.025, "CTYPE3": ""})
    data = Data(label="O I", flux=values, coords=wcs)
    data.meta["INSTRUME"] = "SPEC"
    app.data_collection.append(data)
    pixel = PixelSubsetState(data, [slice(0, 1), slice(0, 1), slice(None)])  # as the quicklook's Point
    point = app.data_collection.new_subset_group("Point", pixel)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[-1]
    viewer.state.x_display_unit = "Angstrom"
    viewer.state.function = "mean"
    viewer.state.layers[0].visible = False  # the Point's alone
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1354, 1356.5
    seen, call = [], TRFLSQFitter.__call__

    def recorded(self, model, x, *args, **kwargs):  # what astropy's fitter is given
        seen.append(x)
        return call(self, model, x, *args, **kwargs)

    def report():
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "center_" in tools.text_log.toPlainText())
        return reported(tools)

    monkeypatch.setattr(TRFLSQFitter, "__call__", recorded)
    saturated = line >= 16182
    assert report()[-1] == f"{saturated.sum()} saturated samples left out"
    np.testing.assert_allclose(seen[-1], x[~saturated])
    model = tools._iris_fits[data]
    assert model.meta["saturated"] == saturated.sum() > 1
    assert model.amplitude_1.value == pytest.approx(4 * 16182, rel=1e-6)
    point.subset_state = data.pixel_component_ids[0] <= 1  # a region of the saturated steps
    assert report()[-1] == f"{saturated.sum()} saturated samples left out"
    assert tools._iris_fits[data].amplitude_1.value == pytest.approx(4 * 16182, rel=1e-6)
    point.subset_state = PixelSubsetState(data, [slice(2, 3), slice(0, 1), slice(None)])
    assert report()[-2].startswith("center_1 = 1355.600000")
    np.testing.assert_allclose(seen[-1], x)
    viewer.state.layers[0].visible, viewer.state.layers[1].visible = True, False  # the window's
    *_, center, _, note = report()
    assert center.startswith("center_1 = 1355.600000")
    assert note == f"{saturated.sum()} wavelengths include saturated pixels"
    np.testing.assert_allclose(seen[-1], x)
    assert tools._iris_fits[data].meta["saturated"] == 0


def _fit_two_lines(qtbot, monkeypatch, data, x_range):
    """
    The mean profile of ``data`` over ``x_range`` fitted in a Profile viewer with a second Gaussian added in Settings,
    then with its width tied to the first's, the reports' values by name, the parameters each Settings opened with and
    the Fit tab.
    """
    glue_solar.setup()
    app = GlueApplication()
    qtbot.addWidget(app)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[data.ndim - 1]  # wavelength
    viewer.state.x_display_unit = "Angstrom"
    viewer.state.function = "mean"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = x_range
    opened, reports = [], []

    def two(dialog):
        opened.append(list(dialog.rows))
        add_component(dialog, "Gaussian")

    def same_width(dialog):
        opened.append(list(dialog.rows))
        dialog.rows["stddev_2"][4].setCurrentText("stddev_1")

    for change in (two, same_width):
        fit_settings(monkeypatch, tools, change)
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "center_" in tools.text_log.toPlainText())
        lines = [line.split(" = ") for line in reported(tools) if " = " in line]
        reports.append({name.strip(): value for name, value in lines})  # glue pads the names
    fit_settings(monkeypatch, tools, lambda dialog: opened.append(dialog.rows["stddev_2"][4].currentText()))
    return *reports, opened, tools


def test_the_mg_ii_preset_fits_both_emission_peaks(qtbot, monkeypatch):
    # 'Mg II two peaks' sets two Gaussians on a constant, which start at the blue and red emission peaks of a
    # Mg II k core, either side of its central reversal, and not at that reversal or at the range's blue edge, both
    # below the median, the edge further than the red peak is above it
    glue_solar.setup()
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 2795.8, "CDELT1": 0.025})
    x = 2795.8 + 0.025 * np.arange(41)
    y = 20 + 300 * np.exp(-0.5 * ((x - 2796.4) / 0.25) ** 2) * (1 - 0.5 * np.exp(-0.5 * ((x - 2796.43) / 0.08) ** 2))
    app = GlueApplication()
    qtbot.addWidget(app)
    data = Data(label="Mg II k", flux=y, coords=wcs)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att, viewer.state.x_display_unit = data.world_component_ids[0], "Angstrom"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 2795.8, 2796.8
    fit_settings(monkeypatch, tools, lambda dialog: click(dialog, "Mg II two peaks"))
    tools.ui.button_fit.click()
    tools.wait_for_fit()
    qtbot.waitUntil(lambda: "center_2" in tools.text_log.toPlainText())
    lines = [line.split(" = ") for line in reported(tools) if " = " in line]
    report = {name.strip(): value for name, value in lines}
    assert [float(report[name]) for name in ("center_1", "center_2")] == pytest.approx([2796.275, 2796.575], abs=0.05)


def test_a_model_saved_and_opened_again_gives_the_same_settings(qtbot, monkeypatch, tmp_path):
    # Save… writes the components and each parameter's settings, Open… reads them into another fitter's Settings
    path = str(tmp_path / "model.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (path, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (path, ""))
    saved = _Settings(GaussianConstantFitter())
    qtbot.addWidget(saved)
    for kind in ("Gaussian", "Gaussian", "Moffat", "Voigt", "Polynomial"):
        add_component(saved, kind, 3)
    start, fixed, lower, upper, tie, by = saved.rows["amplitude_2"]
    start.setText("-5")  # an absorption line
    upper.setText("0")
    saved.rows["mean_1"][1].setChecked(True)
    saved.rows["stddev_3"][4].setCurrentText("stddev_1")
    saved.rows["stddev_3"][5].setText("2")
    # a line of another kind ties to what is alike, by its role, not its place: a Voigt's center is its first parameter
    assert [saved.rows[name][4].itemText(4) for name in ("x_0_5", "amplitude_L_5", "fwhm_G_5", "alpha_4")] == [
        "x_0_4",
        "amplitude_4",
        "gamma_4",
        "",
    ]
    saved.rows["x_0_5"][4].setCurrentText("mean_1")
    saved.rows["x_0_5"][5].setText("0.5")
    assert [float(saved.rows["alpha_4"][column].text()) for column in (2, 3)] == [1, 100]
    click(saved, "Save…")
    opened = _Settings(GaussianConstantFitter())
    qtbot.addWidget(opened)
    click(opened, "Open…")
    assert [(_label(leaf), settings) for leaf, settings in opened.components] == [
        (_label(leaf), settings) for leaf, settings in saved.components
    ]
    assert _label(opened.components[-1][0]) == "Polynomial, degree 3"
    assert opened.components[2][1]["amplitude"] == {"value": -5, "fixed": False, "limits": (None, 0), "tie": None}
    model = GaussianConstantFitter(components=opened.components).model_cls(mean_1=1402)
    assert model.tied["x_0_5"](model) == 1402.5
    opened.rows["alpha_4"][0].setText("0")
    with pytest.raises(ValueError, match="The shape alpha_4, 0, is not above 0"):
        opened.accept()


def test_a_line_s_rest_wavelength_is_picked_or_typed_in_settings(app, qtbot, monkeypatch, tmp_path):
    """
    Settings lists the main lines within the window for each line, 'Automatic' first: a line picked by name, in any case,
    or a wavelength typed is in the report, saved with the model and kept as components come and go; text that is no
    positive number is refused, and the choice is gray where the window has no rest wavelength, so no velocities.
    """
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1334, "CDELT1": 0.026})
    x = 1334 + 0.026 * np.arange(90)
    data = Data(label="C II", flux=5 + 30 * np.exp(-0.5 * ((x - 1335.2) / 0.05) ** 2), coords=wcs)
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att, viewer.state.x_display_unit = data.world_component_ids[0], "Angstrom"
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter
    tools.rng_mode.state.x_min, tools.rng_mode.state.x_max = 1334, 1336.3
    enabled = []
    fit_settings(monkeypatch, tools, lambda dialog: enabled.append(dialog.rests[1].isEnabled()))
    data.meta["rest_wavelength"] = 1335.7079
    fit_settings(monkeypatch, tools, lambda dialog: enabled.append(dialog.rests[1].isEnabled()))
    assert enabled == [False, True]

    def velocity(text):
        fit_settings(monkeypatch, tools, lambda dialog: dialog.rests[1].setEditText(text))
        tools.ui.text_log.clear()
        tools.ui.button_fit.click()
        tools.wait_for_fit()
        qtbot.waitUntil(lambda: "center_1" in tools.text_log.toPlainText())
        return re.search(r"([+-]\S+)(?: ± \S+)? km / s from (.*) Å", tools.text_log.toPlainText()).groups()

    assert velocity("Automatic") == ("-114.00", "1335.7079")
    assert velocity("c ii 1334.5326") == ("+149.93", "1334.5326")
    assert velocity(" 1335 ") == ("+44.91", "1335.0")
    assert velocity("") == ("-114.00", "1335.7079")

    path = str(tmp_path / "model.json")
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *args: (path, ""))
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *args: (path, ""))
    names = ["Automatic", "C II 1334.5326", "C II 1335.6626", "C II 1335.7079"]

    def shown(dialog):
        return [box.currentText() for box in dialog.rests.values()]

    def change(dialog):
        box = dialog.rests[1]
        assert [box.itemText(index) for index in range(box.count())] == names
        add_component(dialog, "Gaussian")
        add_component(dialog, "Lorentzian")
        for index, text in ((1, names[1]), (2, "1335.2"), (3, names[3])):
            dialog.rests[index].setCurrentText(text)
        click(dialog.table, "Remove", 1)  # the first line, those after it renumbered
        assert shown(dialog) == ["1335.2", names[3]]
        click(dialog, "Save…")
        click(dialog, "Mg II two peaks")  # another model
        assert shown(dialog) == ["Automatic"] * 2
        click(dialog, "Open…")
        assert shown(dialog) == ["1335.2", names[3]]
        edit = dialog.rests[1].lineEdit()
        QCoreApplication.sendEvent(edit, QFocusEvent(QEvent.FocusIn))  # with the focus, the box completes what is typed
        for typed, completed in (("1335", "1335"), ("c ii 1334", "c ii 1334.5326")):  # to a line's name, not to 1335.2
            edit.selectAll()
            QTest.keyClicks(edit, typed)
            assert shown(dialog) == [completed, names[3]]
        for text, said in (("k", "could not convert string to float: 'k'"), ("0", "line 1, 0 Å, is no positive number")):
            dialog.rests[1].setEditText(text)
            with pytest.raises(ValueError, match=said):
                dialog.accept()
        with open(path) as file:
            model = json.load(file)
        for entry in model:
            del entry["rest_wavelength"]  # as a file of an older version
        with open(path, "w") as file:
            json.dump(model, file)
        click(dialog, "Open…")
        assert shown(dialog) == ["Automatic"] * 2

    fit_settings(monkeypatch, tools, change)


def test_the_iris_fitter_fits_the_lines_added_in_settings(qtbot, monkeypatch):
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1334, "CDELT1": 0.026})
    x = 1334 + 0.026 * np.arange(90)
    y = 5 + 30 * np.exp(-0.5 * ((x - 1334.55) / 0.05) ** 2) + 50 * np.exp(-0.5 * ((x - 1335.7) / 0.06) ** 2)
    data = Data(label="C II", flux=y, coords=wcs)
    data.meta["rest_wavelength"] = 1335.7079
    two, same, opened, tools = _fit_two_lines(qtbot, monkeypatch, data, (1334, 1336.3))
    # each at its peak, the bluer first, its velocity from its own rest wavelength
    assert (two["center_1"], two["velocity_1"]) == ("1334.550000", "+3.91 km / s from 1334.5326 Å")
    assert (two["center_2"], two["velocity_2"]) == ("1335.700000", "-1.77 km / s from 1335.7079 Å")
    assert [float(two[width]) for width in ("stddev_1", "stddev_2")] == pytest.approx([0.05, 0.06])
    assert same["stddev_1"] == same["stddev_2"]
    assert 0.05 < float(same["stddev_1"]) < 0.06
    # Settings reopened shows the line added, then its tie
    one = ["amplitude_0", "amplitude_1", "mean_1", "stddev_1"]
    assert opened == [one, [*one, "amplitude_2", "mean_2", "stddev_2"], "stddev_1"]
    model, _ = iris_fitter(models.Const1D(), models.Gaussian1D(), models.Gaussian1D()).build_and_fit(x, y)
    assert [model.bounds[name] for name in ("amplitude_1", "amplitude_2")] == [(0, None), (0, None)]
    # the fit, then each line on the background, dashed, all cleared by Clear (glue_patches._plot_fit)
    _, *lines = artists = tools._fit_artists[:]
    assert [artist.get_linestyle() for artist in artists] == ["-", "--", "--"]
    # in a darker shade of the layer's color, wider and above it
    layer = tools.viewer.state.layers[0]
    shade = np.array(to_rgb(layer.color))
    assert [to_hex(artist.get_color()) for artist in artists] == [to_hex(shade * 0.55)] * 3
    assert [(artist.get_zorder(), artist.get_linewidth()) for artist in artists] == [(100, 1.5 * layer.linewidth)] * 3
    assert all(artist in tools.axes.lines for artist in artists)
    model = tools._iris_fits[data]
    for index, line in enumerate(lines, 1):
        np.testing.assert_allclose(line.get_ydata(), model[0](line.get_xdata()) + model[index](line.get_xdata()))
    tools.ui.button_clear.click()
    assert not any(artist in tools.axes.lines for artist in artists)
    layer.color = "k"  # lighter for a dark color
    tools.ui.button_fit.click()
    qtbot.waitUntil(lambda: bool(tools._fit_artists))
    assert to_hex(tools._fit_artists[0].get_color()) == "#808080"


def test_the_iris_fit_settings_compose_a_model(app, monkeypatch):
    """
    The IRIS fitter's Settings: components added and removed, a start, Fixed, one-sided bounds and ties of a
    line to one above it reach the model and show on reopening; a removed line's ties are dropped, Cancel keeps the
    settings, and a field that is not a number, a lower bound not below the upper one or no component is refused.
    """
    data = Data(label="spectrum", flux=np.ones(5))
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.toolbar.active_tool = "profile-analysis"
    tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    tools.fit_function = GaussianConstantFitter

    def compose(dialog):
        assert not dialog.degree.isEnabled()
        for kind in ("Lorentzian", "Polynomial", "Gaussian", "Linear"):
            add_component(dialog, kind, 3 if kind == "Polynomial" else None)
        rows = dialog.rows
        assert list(rows) == [
            *("amplitude_0", "amplitude_1", "mean_1", "stddev_1", "amplitude_2", "x_0_2", "fwhm_2"),
            *("c0_3", "c1_3", "c2_3", "c3_3", "amplitude_4", "mean_4", "stddev_4", "slope_5", "intercept_5"),
        ]
        # a line's parameter ties to the same of a line above it, a background's to none
        tie = rows["x_0_2"][4]
        assert [tie.itemText(i) for i in range(tie.count())] == ["", "mean_1"]
        assert not rows["mean_1"][4].isEnabled()
        assert not rows["c0_3"][4].isEnabled()
        start, fixed, *_ = rows["amplitude_0"]
        start.setText("3")
        fixed.setChecked(True)
        rows["amplitude_1"][2].setText("0")  # a lower bound alone
        rows["x_0_2"][3].setText("1335.8")  # an upper bound alone
        rows["amplitude_4"][4].setCurrentText("amplitude_2")  # to the Lorentzian, removed below
        *_, tie, by = rows["mean_4"]
        tie.setCurrentText("mean_1")
        by.setText("1.13")  # a separation
        rows["stddev_4"][4].setCurrentText("stddev_1")  # the same width
        click(dialog.table, "Remove", 5)  # the linear background
        click(dialog.table, "Remove", 2)  # the Lorentzian
        removes = [button for button in dialog.findChildren(QPushButton) if button.text() == "Remove"]
        assert len(removes) == 4  # the rows of the components removed gone at once

    fit_settings(monkeypatch, tools, compose)
    fitter = glue_patches._get_fitter(tools, GaussianConstantFitter)  # the viewer's (#287)
    kinds = [models.Const1D, models.Gaussian1D, models.Polynomial1D, models.Gaussian1D]
    assert [type(leaf) for leaf, _ in fitter.components] == kinds
    assert fitter.components[2][0].degree == 3
    constraints = fitter.constraints
    assert constraints["amplitude_0"] == {"value": 3, "fixed": True, "limits": None}
    assert constraints["amplitude_1"]["limits"] == (0, None)
    assert constraints["amplitude_3"]["limits"] is None  # its tie to the Lorentzian dropped
    assert "mean_3" not in constraints  # tied, which glue sets none of
    model = fitter.model_cls(amplitude_1=40, mean_1=1334.53, stddev_1=0.05)
    assert model.tied["mean_3"](model) == pytest.approx(1335.66)
    assert model.tied["stddev_3"](model) == 0.05

    def reopened(dialog):
        rows = dialog.rows
        assert len(rows) == 1 + 3 + 4 + 3
        assert (rows["amplitude_0"][0].text(), rows["amplitude_0"][1].isChecked()) == ("3.0", True)
        assert (rows["amplitude_1"][2].text(), rows["amplitude_1"][3].text()) == ("0.0", "")
        assert (rows["mean_3"][4].currentText(), rows["mean_3"][5].text()) == ("mean_1", "1.13")
        assert (rows["stddev_3"][4].currentText(), rows["stddev_3"][5].text()) == ("stddev_1", "")
        assert rows["amplitude_3"][4].currentText() == ""
        *_, tie, by = rows["amplitude_3"]
        tie.setCurrentText("amplitude_1")
        by.setText("0.5")  # a ratio

    monkeypatch.setattr(_Settings, "exec_", lambda dialog: reopened(dialog) or dialog.reject())
    tools.ui.button_settings.click()
    assert "amplitude_3" in fitter.constraints  # Cancel kept it free
    fit_settings(monkeypatch, tools, reopened)
    model = fitter.model_cls(amplitude_1=40, mean_1=1334.53, stddev_1=0.05)
    assert model.tied["amplitude_3"](model) == 20

    def refused(dialog):
        dialog.rows["amplitude_0"][0].setText("three")
        with pytest.raises(ValueError, match="could not convert string to float: 'three'"):
            dialog.accept()
        dialog.rows["amplitude_0"][0].setText("")
        _, _, lower, upper, *_ = dialog.rows["mean_1"]
        for low, high in ((1403.2, 1402.4), (1403.2, 1403.2)):  # scipy named no parameter, at the fit
            lower.setText(str(low))
            upper.setText(str(high))
            with pytest.raises(ValueError, match=f"The lower bound of mean_1, {low}, is not below its upper .* {high}."):
                dialog.accept()
        lower.setText("")
        dialog.rows["stddev_1"][3].setText("-1")  # a width is positive
        with pytest.raises(ValueError, match="The lower bound of stddev_1, 0, is not below its upper bound, -1."):
            dialog.accept()
        dialog.rows["stddev_1"][0].setText("-0.1")
        with pytest.raises(ValueError, match="The width stddev_1, -0.1, is not above 0."):
            dialog.accept()
        for _ in range(4):
            click(dialog.table, "Remove")
        with pytest.raises(ValueError, match="Add a component to fit."):
            dialog.accept()

    monkeypatch.setattr(_Settings, "exec_", lambda dialog: refused(dialog) or dialog.reject())
    tools.ui.button_settings.click()
    assert len(fitter.components) == 4


def test_removing_a_line_renumbers_the_ties_to_those_below_it(qtbot):
    fitter = iris_fitter(models.Const1D(), *(models.Gaussian1D() for _ in range(3)))
    fitter.components[3][1]["mean"]["tie"] = (2, 0.05)  # mean_3 to mean_2
    dialog = _Settings(fitter)
    qtbot.addWidget(dialog)
    click(dialog.table, "Remove", 1)  # the first Gaussian
    dialog.accept()
    assert fitter.components[2][1]["mean"]["tie"] == (1, 0.05)  # mean_2 to mean_1, the same line


def test_a_chain_of_ties_fits_from_its_root():
    """
    C II's lines, the third's center, amplitude and width tied to the second's and the second's to the first's: each
    follows its chain to the first, as astropy computes a tie from the values before any; the first starts at its own
    peak, not the stronger blend's, the second's center its separation away.
    """
    x = 1334 + 0.01 * np.arange(250)
    centers, amplitudes = (1334.53, 1335.66, 1335.71), (20, 40, 10)
    y = 5 + sum(a * np.exp(-0.5 * ((x - c) / 0.03) ** 2) for a, c in zip(amplitudes, centers, strict=True))
    fitter = iris_fitter(models.Const1D(), *(models.Gaussian1D() for _ in centers))
    fitter.components[1][1]["mean"]["value"] = 1334.53
    for line, separation, ratio in ((2, 1.13, 2), (3, 0.05, 0.25)):
        settings = fitter.components[line][1]
        settings["mean"]["tie"], settings["amplitude"]["tie"] = (line - 1, separation), (line - 1, ratio)
        settings["stddev"]["tie"] = line - 1, None
    assert fitter.parameter_guesses(x, y, None)["mean_1"] == pytest.approx(1334.53)
    model, _ = fitter.build_and_fit(x, y)
    assert model.mean_3.value == pytest.approx(model.mean_1.value + 1.18)
    assert model.amplitude_3.value == pytest.approx(model.amplitude_1.value / 2)
    assert model.parameters == pytest.approx([5, 20, 1334.53, 0.03, 40, 1335.66, 0.03, 10, 1335.71, 0.03])


def test_the_fit_tab_workarounds_install_only_where_glue_qt_needs_them():
    installed = ProfileTools._plot_fit is glue_patches._plot_fit
    assert installed == glue_patches.needs_fit_artists_workaround()  # probes glue-qt's own method
    assert not glue_patches.needs_fit_artists_workaround(glue_patches._plot_fit)
    installed = fitters._profile_settings is glue_patches._on_settings  # what `fitters` wraps
    assert installed == (not hasattr(ProfileTools, "_get_fitter") or glue_patches.needs_fitter_settings_workaround())
    assert not glue_patches.needs_fitter_settings_workaround(glue_patches._on_settings)


@pytest.mark.remote_data
def test_the_iris_fitter_fits_the_c_ii_pair_as_two_lines(qtbot, monkeypatch, irispy_data):
    """The mean C II 1336 of 3620107423's first scan, its 1334.53 and 1335.71 Å lines, then of one width."""
    [c_ii] = raster_data(irispy_data("iris_l2_20250613_123658_3620107423_raster.tar.gz")[:1], ["C II 1336"])
    two, same, *_ = _fit_two_lines(qtbot, monkeypatch, c_ii, (1334.1, 1336.2))
    centers = [float(report[f"center_{line}"]) for report in (two, same) for line in (1, 2)]
    # within 0.1 km / s: the fitter's step differs between astropy versions
    assert centers == pytest.approx([1334.5958, 1335.7652, 1334.5966, 1335.7651], abs=5e-4)
    # each from its own rest wavelength
    assert [two[f"velocity_{line}"] for line in (1, 2)] == [
        "+14.21 km / s from 1334.5326 Å",
        "+12.85 km / s from 1335.7079 Å",
    ]
    assert two["stddev_1"] != two["stddev_2"]
    assert same["stddev_1"] == same["stddev_2"]


@pytest.mark.remote_data
@pytest.mark.parametrize("lorentzian", [False, True])
@pytest.mark.parametrize("linear_background", [False, True])
def test_the_iris_fitter_fits_an_emission_line_on_a_background(irispy_data, linear_background, lorentzian):
    """At a 4000005156 Si IV 1403 point, astropy's model, from the fitter's starts, fitted with its TRF."""
    [raster] = raster_data([irispy_data("iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz")])
    x = raster[raster.id["Wavelength"]][0, 237]
    y = np.asarray(raster[raster.main_components[0]][0, 237])
    keep = (1402.4 <= x) & (x <= 1403.2)
    x, y = x[keep], y[keep]
    fitter = iris_fitter(
        models.Linear1D() if linear_background else models.Const1D(),
        models.Lorentz1D() if lorentzian else models.Gaussian1D(),
    )
    model, fitted_with = fitter.build_and_fit(x, y)
    starts = fitter.parameter_guesses(x, y, None)
    *_, level, amplitude, center, width = model.param_names
    background = models.Linear1D(0, starts[level]) if linear_background else models.Const1D(starts[level])
    line = models.Lorentz1D if lorentzian else models.Gaussian1D
    # an emission line's, of a positive width, a Lorentzian's too
    bounds = {line.param_names[0]: (0, None), line.param_names[2]: models.Gaussian1D.stddev.bounds}
    line = line(starts[amplitude], starts[center], starts[width], bounds=bounds)
    expected = TRFLSQFitter()(background + line, x, y)
    assert isinstance(fitted_with, TRFLSQFitter)
    assert model.param_names == expected.param_names
    assert model.bounds == expected.bounds
    np.testing.assert_allclose(model.parameters, expected.parameters, rtol=1e-3)
    assert 1402.7 < getattr(model, center).value < 1402.9


def test_gaussian_on_a_constant_says_when_the_range_holds_too_few_samples():
    x = np.arange(4.0)
    y = 1 + 4 * np.exp(-0.5 * ((x - 1) / 0.5) ** 2)
    y[3] = np.nan  # three finite samples for four parameters
    message = r"Gaussian \+ constant needs at least 4 finite, unsaturated samples in the range, one per free"
    with pytest.raises(ValueError, match=f"{message} parameter, and has 3: widen the range"):
        GaussianConstantFitter().build_and_fit(x, y)
    fitter = GaussianConstantFitter()
    fitter.components[0][1]["amplitude"].update(value=1, fixed=True)
    model, _ = fitter.build_and_fit(x, y)  # three free parameters, which three samples fit
    assert np.abs(model.parameters) == pytest.approx([1, 4, 1, 0.5])
    fitter.components[1][1]["mean"]["fixed"] = True  # with no estimate, at its start from the data, the peak's sample
    assert np.abs(fitter.build_and_fit(x, y)[0].parameters) == pytest.approx([1, 4, 1, 0.5])
    with pytest.raises(ValueError, match="needs a peak in the range for each line without a start, 1, and finds 0"):
        GaussianConstantFitter().build_and_fit(np.arange(5.0), np.ones(5))
