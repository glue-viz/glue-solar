"""The spectral lines, velocities and units of Profile viewers, and their export (`glue_solar.lines`)."""

import itertools
import os
import re

import numpy as np
import pytest
from glue.core import Data
from glue.core.link_helpers import LinkSame
from glue.core.subset import SliceSubsetState
from glue.core.units import UnitConverter
from glue.viewers.image.pixel_selection_subset_state import PixelSubsetState
from glue.viewers.profile.state import ProfileViewerState
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from matplotlib.text import Text
from qtpy.QtCore import QCoreApplication, QEvent, Qt
from qtpy.QtWidgets import QComboBox, QDialog, QFileDialog, QInputDialog, QListWidget

import astropy.units as u
from astropy import constants
from astropy.table import Table
from astropy.time import Time
from astropy.wcs import WCS

import glue_solar
from glue_solar import describe
from glue_solar.conftest import find_irispy_test_file
from glue_solar.lines import rest_wavelength_iris
from glue_solar.sources.loaders.iris import raster_data
from glue_solar.tests.helpers import restore


def test_lines_in_this_range_lists_the_strongest_first_and_ticks_label_or_hide(app):
    wcs = WCS({"CTYPE1": "WAVE", "CUNIT1": "Angstrom", "CRPIX1": 1, "CRVAL1": 1390, "CDELT1": 0.025})
    data = Data(label="Si IV", flux=np.ones(641), coords=wcs)  # 1390 to 1406 Å
    app.data_collection.append(data)
    viewer = app.new_data_viewer(ProfileViewer, data=data)
    viewer.state.x_att = data.world_component_ids[0]
    viewer.state.x_display_unit = "nm"
    viewer.state.x_min, viewer.state.x_max = 139.8, 140.6
    tool = viewer.toolbar.tools["solar:lines_in_range"]

    def listed():
        tool.activate()
        listing = tool.dialog.findChild(QListWidget)
        return listing, [listing.item(i).text() for i in range(listing.count())]

    listing, texts = listed()  # the plotted range, in nm
    assert tool.dialog.windowTitle() == "IRIS lines in 1398.00–1406.00 Å"
    assert texts[0] == "Si IV 1402.770 Å, 0.5"  # the done-when, at half the passband's strongest, Si IV 1393.76
    assert texts[-1].endswith(" Å")  # no predicted strength: last, with none shown
    region, abundance = tool.dialog.findChildren(QComboBox)
    region.setCurrentText("Flare")
    assert listing.item(0).text().startswith("Si IV 1402.770 Å")
    abundance.setCurrentText("Photospheric")  # each model's own strengths
    assert [listing.item(i).text() for i in range(listing.count())] != texts
    items = [listing.item(i) for i in range(listing.count())]
    o_iv = next(item for item in items if item.text().startswith("O IV 1401.157"))
    other = next(item for item in items if not item.text().startswith(("Si", "O", "S")))
    lines = viewer.toolbar.tools["solar:lines"]
    assert [o_iv.checkState(), other.checkState()] == [Qt.Checked, Qt.Unchecked]  # a main line shows
    other.setCheckState(Qt.Checked)  # labeled
    o_iv.setCheckState(Qt.Unchecked)  # hidden
    assert lines.labeled == [other.data(Qt.UserRole)]
    assert other.data(Qt.UserRole)[0] in ", ".join(name for name, _ in lines.positions())
    assert not any(np.isclose(x, 140.1157) for _, xs in lines.positions() for x in xs)
    other.setCheckState(Qt.Unchecked)
    o_iv.setCheckState(Qt.Checked)
    assert lines.labeled == []
    assert any(np.isclose(x, 140.1157) for _, xs in lines.positions() for x in xs)

    def fe_ix():  # listed twice, as a multiplet's components
        return [listing.item(i) for i in range(listing.count()) if listing.item(i).text().startswith("Fe IX 1400.872")]

    fe_ix()[0].setCheckState(Qt.Checked)
    region.setCurrentText("Active region")  # both ticked
    for item in fe_ix():
        item.setCheckState(Qt.Unchecked)
    assert lines.labeled == []
    # glue's Fit and Collapse range first
    viewer.toolbar.active_tool = "profile-analysis"
    profile_tools = viewer.toolbar.tools["profile-analysis"]._profile_tools
    profile_tools.ui.tabs.setCurrentIndex(1)  # Fit, which shows the range
    profile_tools.rng_mode.state.x_min, profile_tools.rng_mode.state.x_max = 139.45, 139.3  # dragged leftwards
    first = tool.dialog
    _, texts = listed()
    assert texts[0].startswith("Si IV 1393.760 Å")
    assert not first.isVisible()  # one list per viewer
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert viewer.findChildren(QDialog) == [tool.dialog]  # not kept hidden under the viewer
    viewer.state.x_att = data.pixel_component_ids[0]
    with pytest.raises(ValueError, match="wavelength first"):  # not irispy's error on a pixel range
        tool.activate()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    viewer.state.x_att = data.world_component_ids[0]
    assert listed()[1][0].startswith("Si IV 1393.760 Å")  # after a press that raised


def test_profiles_label_the_main_iris_lines(app, irispy_test_files):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [mg] = raster_data(files[:1], ["Mg II k 2796"])
    app.data_collection.append(mg)
    viewer = app.new_data_viewer(ProfileViewer, data=mg)
    viewer.state.x_att = mg.world_component_ids[mg.ndim - 1]  # wavelength
    tool = viewer.toolbar.tools["solar:lines"]

    def labels():
        return [(text.get_text(), text.get_position()[0]) for text in viewer.axes.texts if text in tool.artists]

    # the window's lines at their vacuum wavelengths; 2798.754 and 2798.823 Å share a label between them
    assert [name for name, _ in labels()] == ["Mg II", "Mg II k", "Mg II", "Ni I", "Mg II h"]
    assert [x for _, x in labels()] == pytest.approx([2791.599, 2796.352, 2798.7885, 2799.47, 2803.530])
    # zoomed out, Mg II k and the triplet closer than a label is wide: the triplet's goes below k's
    viewer.state.x_min, viewer.state.x_max = 2700, 2900
    texts = [artist for artist in tool.artists if isinstance(artist, Text)]
    _, k, triplet, _ = texts
    assert triplet.get_window_extent().x0 < k.get_window_extent().x1
    assert triplet.get_window_extent().y1 < k.get_window_extent().y0
    assert not any(a.get_window_extent().overlaps(b.get_window_extent()) for a, b in itertools.combinations(texts, 2))
    viewer.state.x_display_unit = "nm"
    assert dict(labels())["Mg II k"] == pytest.approx(279.6352)
    button = viewer.toolbar.actions["solar:lines"]
    assert button.isChecked()  # while they show
    button.trigger()  # off
    assert labels() == []
    assert not button.isChecked()
    tool.activate()
    assert len(labels()) == 4
    assert button.isChecked()


def test_a_profile_shows_a_layer_whose_attribute_has_another_unit_than_the_others(app, irispy_test_files):
    path = min(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [mg] = raster_data([path], ["Mg II k 2796"])
    app.data_collection.append(mg)
    viewer = app.new_data_viewer(ProfileViewer, data=mg)
    viewer.state.x_att, viewer.state.function = mg.world_component_ids[-1], "mean"
    app.data_collection.new_subset_group("point", SliceSubsetState(mg, [slice(2, 3), slice(20, 21)]))
    [cid, rate] = mg.main_components[0], mg.id["Mg II k 2796 DN / s"]
    point = viewer.layers[1]
    label = viewer.state.y_axislabel
    assert label == f"Data values [{mg.get_component(cid).units}]"
    for shown, given in ((rate, "Data values"), (cid, label)):  # glue converted DN / s to DN, and kept the spectrum
        point.state.attribute = shown
        np.testing.assert_allclose(point.plot_artist.get_ydata(), mg[shown][2, 20], rtol=1e-6)
        assert (point.plot_artist.get_visible(), viewer.state.y_axislabel) == (True, given)


def test_iris_counts_are_drawn_in_their_own_unit_alone(app, irispy_test_files):
    # irispy's units convert through photons: with a region defined, Mg II k was drawn at 4.5 times its counts
    path = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits")
    si, mg = raster_data([path], ["Si IV 1403", "Mg II k 2796"])
    app.data_collection.extend([si, mg])
    for ids in zip(si.pixel_component_ids[:2], mg.pixel_component_ids[:2]):
        app.data_collection.add_link(LinkSame(*ids))
    viewer = app.new_data_viewer(ProfileViewer, data=si)
    viewer.state.x_att, viewer.state.function = si.pixel_component_ids[0], "mean"
    assert ProfileViewerState.y_display_unit.get_choices(viewer.state) == [None, "DN_IRIS_FUV"]
    app.data_collection.new_subset_group("region", SliceSubsetState(si, [slice(None), slice(10, 20)]))
    viewer.add_data(mg)
    assert viewer.state.y_display_unit is None
    [drawn] = [layer.plot_artist.get_ydata() for layer in viewer.layers if layer.layer is mg]
    np.testing.assert_allclose(drawn, np.nanmean(mg["Mg II k 2796"], axis=(1, 2)), rtol=1e-5)
    fit = Data(label="fit", integrated_intensity=np.ones(3))  # as 'Fit every spectrum' gives it
    cid, fit.get_component("integrated_intensity").units = fit.id["integrated_intensity"], "Angstrom DN_IRIS_FUV"
    assert UnitConverter().equivalent_units(fit, cid) == ["Angstrom DN_IRIS_FUV"]
    with pytest.raises(u.UnitConversionError, match="shown in no other unit"):
        UnitConverter().to_unit(fit, cid, 1.0, "Angstrom DN_IRIS_NUV")


def test_a_profile_keeps_the_y_unit_picked_where_every_layer_converts_to_it(app):
    # a region added reset it, and drew the same flux in each dataset's own unit, 1000 times apart
    one, other = Data(label="one", flux=np.full((3, 4), 5e3)), Data(label="other", flux=np.full((3, 4), 5))
    one.get_component("flux").units, other.get_component("flux").units = "erg / (s cm2)", "W / m2"
    app.data_collection.extend([one, other])
    app.data_collection.add_link([LinkSame(*ids) for ids in zip(one.pixel_component_ids, other.pixel_component_ids)])
    viewer = app.new_data_viewer(ProfileViewer, data=one)
    viewer.add_data(other)
    viewer.state.function, viewer.state.y_display_unit = "mean", "W / m2"
    app.data_collection.new_subset_group("region", SliceSubsetState(one, [slice(1, 2)]))
    assert viewer.state.y_display_unit == "W / m2"
    assert len(viewer.layers) == 4
    for layer in viewer.layers:
        np.testing.assert_allclose(layer.plot_artist.get_ydata(), 5)


def test_profiles_give_the_doppler_velocity_from_the_rest_wavelength(
    app, qtbot, monkeypatch, tmp_path, irispy_test_files
):
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [none, mg] = sorted(raster_data(files[:1], ["Mg II k 2796", "2832"]), key=lambda data: data.label)
    app.data_collection.extend([mg, none])
    viewer = app.new_data_viewer(ProfileViewer, data=mg)
    viewer.add_data(none)
    state = viewer.state
    state.x_att = mg.world_component_ids[mg.ndim - 1]  # wavelength
    units = ProfileViewerState.x_display_unit.get_choices
    assert units(state)[-1] == "km / s"  # after the lengths
    assert UnitConverter().to_unit(mg, state.x_att, 2796.352, "km / s") == pytest.approx(0, abs=1e-9)  # Mg II k
    tool, button = viewer.toolbar.tools["solar:velocity"], viewer.toolbar.actions["solar:velocity"]
    assert tool.axis is None  # it starts off
    assert (button.isCheckable(), button.isChecked(), button.isEnabled()) == (True, False, True)
    button.trigger()
    assert button.isChecked()
    state.x_min, state.x_max = 2795, 2798

    def velocities(waves, rest):
        return (np.asarray(waves) / rest - 1) * constants.c.to_value("km / s")

    viewer.figure.canvas.draw()
    assert tool.axis.get_xlim() == pytest.approx(velocities([2795, 2798], 2796.352))
    assert tool.axis.get_xlabel() == "Velocity from 2796.352 Å [km / s]"  # as the x unit is written

    def zero():
        """Where the top axis has its tick at 0 km / s, in Å."""
        viewer.figure.canvas.draw()
        assert 0 in tool.axis.get_xticks()
        return viewer.axes.transData.inverted().transform(tool.axis.transData.transform((0, 0)))[0]

    def set_rest(text):
        monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (text, True))
        rest_wavelength_iris(state.reference_data, app.data_collection)

    assert zero() == pytest.approx(2796.352, abs=1e-6)
    set_rest("2796.2")
    assert zero() == pytest.approx(2796.2, abs=1e-6)
    state.x_display_unit = "km / s"  # the profile and its range from the rest wavelength, and no top axis
    assert tool.axis is None
    assert state.x_axislabel == "Velocity from 2796.2 Å [km / s]"  # as the top axis was
    assert [state.x_min, state.x_max] == pytest.approx(velocities([2795, 2798], 2796.2))
    assert viewer.layers[0].state.profile[0] == pytest.approx(velocities(describe.wavelengths(mg)[0], 2796.2))
    set_rest("")  # back to Mg II k, still in km / s and about the same wavelengths
    assert [state.x_min, state.x_max] == pytest.approx(velocities([2795, 2798], 2796.352))
    assert state.x_display_unit == "km / s"
    assert state.x_axislabel == "Velocity from 2796.352 Å [km / s]"
    assert viewer.layers[0].state.profile[0] == pytest.approx(velocities(describe.wavelengths(mg)[0], 2796.352))
    # a session opens in km / s
    app.save_session(str(tmp_path / "kms.glu"))
    assert '"st__km / s"' in (tmp_path / "kms.glu").read_text()
    restored = restore(qtbot, monkeypatch, tmp_path / "kms.glu")
    assert restored.viewers[0][0].state.x_display_unit == "km / s"
    # 2832 has no line: no km / s or velocity axis until a rest wavelength is set, and none after, back in Å
    state.reference_data = none
    state.x_att = none.world_component_ids[none.ndim - 1]
    assert "km / s" not in units(state)
    assert not button.isEnabled()
    set_rest("2832.7")
    assert units(state)[-1] == "km / s"
    assert button.isEnabled()
    state.x_display_unit = "km / s"
    set_rest("")
    assert "km / s" not in units(state)
    assert state.x_display_unit == "Angstrom"
    assert 2830 < state.x_min < state.x_max < 2835


def test_readout_gives_the_velocity_axis_value_from_the_rest_wavelength(app, monkeypatch, irispy_test_files):
    sit_and_stare = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"
    path = find_irispy_test_file(irispy_test_files, sit_and_stare)
    [none, si] = sorted(raster_data([path], ["Si IV 1403", "2832"]), key=lambda data: data.label)
    app.data_collection.extend([si, none])
    profile = app.new_data_viewer(ProfileViewer, data=si)
    profile.state.x_att = si.world_component_ids[2]  # wavelength
    tool = profile.toolbar.tools["solar:velocity"]
    tool.activate()  # the top axis of the Doppler velocity
    image = app.new_data_viewer(ImageViewer, data=si)
    image.add_data(none)

    def show(data, x, y):  # array axes, x against y
        image.state.reference_data = data
        image.state.x_att, image.state.y_att = data.pixel_component_ids[x], data.pixel_component_ids[y]
        image.figure.canvas.draw()

    def set_rest(data, text):
        monkeypatch.setattr(QInputDialog, "getItem", lambda *args: (text, True))
        rest_wavelength_iris(data, app.data_collection)

    def check(x, y=5):
        """The readout's velocity at pixel x of the wavelength axis, which is the velocity axis's there."""
        text = image.axes.format_coord(x, y)
        wave = describe.wavelengths(si)[0][x]
        assert f"{wave:.3f} Å" in text
        profile.figure.canvas.draw()
        expected = tool.axis.transData.inverted().transform(profile.axes.transData.transform((wave, 0)))[0]
        [velocity] = re.findall(r" \(world\) · (-?\d+\.\d) km / s · ", text)  # after the position, before the time
        assert float(velocity) == pytest.approx(expected, abs=0.05 + 1e-9)  # to the printed precision
        return float(velocity)

    show(si, 2, 1)  # the spectrogram, wavelength against slit
    velocities = [check(x) for x in (0, 20, len(describe.wavelengths(si)[0]) - 1)]
    assert velocities[0] < 0 < velocities[-1]
    set_rest(si, "1402.5")  # 'Set rest wavelength…'
    assert tool.axis.get_xlabel() == "Velocity from 1402.5 Å [km / s]"
    assert check(20) > velocities[1] + 50  # 0.27 Å nearer the blue: 58 km / s more
    set_rest(si, "")  # back to Si IV 1402.77
    assert check(20) == velocities[1]
    show(si, 2, 0)  # wavelength against exposure
    check(20)
    show(si, 0, 1)  # the map: no wavelength shown, so no velocity, nor its rest wavelength looked up at each move
    asked, rest_wavelength = [], glue_solar.tools.rest_wavelength
    monkeypatch.setattr(glue_solar.tools, "rest_wavelength", lambda data: asked.append(data) or rest_wavelength(data))
    assert "km / s" not in image.axes.format_coord(10, 5)
    assert asked == []
    show(none, 2, 1)  # 2832 has no line, so no rest wavelength
    text = image.axes.format_coord(5, 5)
    assert asked == [none]
    assert " Å " in text
    assert "km / s" not in text
    assert "nan" not in text
    set_rest(none, "2832.7")
    assert re.search(r" \(world\) · -?\d+\.\d km / s · ", image.axes.format_coord(5, 5))


def test_profiles_save_as_drawn_to_ecsv(app, monkeypatch, tmp_path, irispy_test_files):
    sit_and_stare = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, sit_and_stare)], ["Si IV 1403"])
    app.data_collection.append(raster)
    # (exposure, slit, wavelength): a light curve and a spectrum
    raster.new_subset(PixelSubsetState(raster, [slice(None), slice(5, 6), slice(10, 11)]), label="Curve")
    raster.new_subset(PixelSubsetState(raster, [slice(3, 4), slice(5, 6), slice(None)]), label="Spectrum")
    viewer = app.new_data_viewer(ProfileViewer, data=raster)
    state = viewer.state
    whole, curve, spectrum = state.layers
    state.x_att = raster.pixel_component_ids[0]  # the exposures
    spectrum.visible = False  # left out, and named
    path, suggested = tmp_path / "profiles.ecsv", []

    def dialog(parent, caption, start, filters):
        suggested.append(os.path.basename(start))
        return str(path), ""

    monkeypatch.setattr(QFileDialog, "getSaveFileName", dialog)
    [tool] = [tool for tool in viewer.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    save = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"]).menu()  # after glue's entries
    assert [entry.text() for entry in save.actions()][-2:] == [
        "Save Python script to reproduce plot",
        "Save profiles as ECSV…",
    ]

    def saved():
        tool.activate()
        return Table.read(path, format="ascii.ecsv")

    def check(table, name, layer):
        x, y = table[f"{name}_x"], table[f"{name}_y"]
        np.testing.assert_array_equal(x, layer.profile[0])
        np.testing.assert_array_equal(y, layer.profile[1])
        assert (x.description, y.description) == (state.x_att.label, layer.layer.label)

    def sky(view):  # lon and lat, in arcsec
        return [raster[cid, view] for cid in raster.world_component_ids[:2]]

    table = saved()
    label = raster.label
    name = re.sub(r"[^A-Za-z0-9_]", "_", label)  # as glue names a variable, one _ a character
    assert name != label
    assert suggested[-1] == f"{raster.meta['OBSID']} maximum profiles.ecsv"
    assert table.colnames == [f"{name}_{kind}" for kind in ("x", "y", "time")] + [
        f"Curve_{kind}" for kind in ("x", "y", "time", "lon", "lat")
    ]
    check(table, name, whole)
    check(table, "Curve", curve)
    times = raster[raster.id["Time"]]
    assert isinstance(table["Curve_time"], Time)
    np.testing.assert_array_equal(table["Curve_time"].datetime64, times[:, 5, 10])
    np.testing.assert_array_equal(table[f"{name}_time"].datetime64, times[:, 0, 0])
    assert table["Curve_y"].unit == raster.get_component(raster.main_components[0]).units
    assert table["Curve_y"].meta["pixel"] == {"Pixel Axis 1 [y]": 5, "Pixel Axis 2 [x]": 10}
    lon, lat = sky((slice(None), 5, 10))  # each exposure's own pointing
    assert np.ptp(lon) > 0
    np.testing.assert_allclose(table["Curve_lon"], lon)
    np.testing.assert_allclose(table["Curve_lat"], lat)
    assert table["Curve_lon"].unit == table["Curve_lat"].unit == u.arcsec
    assert table.meta == {"function": "maximum", **{key: str(raster.meta[key]) for key in ("OBSID", "STARTOBS")}}
    assert app.statusBar().currentMessage() == "Left out, hidden: Spectrum"
    # the spectrum, in km / s from Si IV 1402.77 Å, and the curve, one wavelength wide, is left out
    spectrum.visible = True
    state.x_att = raster.world_component_ids[2]
    state.x_display_unit = "km / s"
    state.function = "mean"
    table = saved()
    assert suggested[-1] == f"{raster.meta['OBSID']} mean profiles.ecsv"
    assert app.statusBar().currentMessage() == "Left out, without a profile: Curve"
    assert table.colnames == [f"{name}_x", f"{name}_y", *(f"Spectrum_{kind}" for kind in ["x", "y", "lon", "lat"])]
    check(table, name, whole)
    check(table, "Spectrum", spectrum)
    assert table["Spectrum_x"].unit == "km / s"
    assert table["Spectrum_y"].meta["pixel"] == {"Pixel Axis 0 [z]": 3, "Pixel Axis 1 [y]": 5}
    lon, lat = sky((3, 5, slice(None)))  # the same at each wavelength
    np.testing.assert_allclose(table["Spectrum_lon"], lon)
    np.testing.assert_allclose(table["Spectrum_lat"], lat)
    assert table.meta["function"] == "mean"
    state.normalize = True  # in the y unit, beside the values as drawn
    whole.visible = False
    table = saved()
    assert app.statusBar().currentMessage() == f"Left out, hidden: {label}; without a profile: Curve"
    assert table.colnames == [f"Spectrum_{kind}" for kind in ["x", "y", "y_normalized", "lon", "lat"]]
    check(table, "Spectrum", spectrum)
    assert table["Spectrum_y"].unit == raster.get_component(raster.main_components[0]).units
    np.testing.assert_allclose(table["Spectrum_y_normalized"], spectrum.normalize_values(spectrum.profile[1]))
    assert table["Spectrum_y_normalized"].unit is None
    # a subset whose label makes the dataset's name, line breaks included, made unique after
    whole.visible = True
    spectrum.layer.label = label.replace("-", "\n")
    assert spectrum.layer.label != label
    names = [f"{name}{repeat}_{kind}" for repeat in ("", "_01") for kind in ("x", "y", "y_normalized")]
    assert saved().colnames[:6] == names
    for layer in state.layers:
        layer.visible = False
    with pytest.raises(ValueError, match="No visible layer has a profile"):
        tool.activate()
    # a stack's scans, whose times differ by step: at the Pixel subset's step, slit row and wavelength
    files = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [stack] = raster_data(files, ["Si IV 1403"], stack=True)
    app.data_collection.append(stack)
    stack.new_subset(PixelSubsetState(stack, [slice(None), slice(1, 2), slice(3, 4), slice(4, 5)]), label="Scans")
    # a scripted slice subset along scans over a band, shaped as a cut's
    stack.new_subset(SliceSubsetState(stack, [slice(None), slice(1, 2), slice(3, 4), slice(4, 8)]), label="Band")
    viewer = app.new_data_viewer(ProfileViewer, data=stack)
    viewer.state.x_att = stack.pixel_component_ids[0]
    [tool] = [tool for tool in viewer.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    times = stack[stack.id["Time"]]
    assert not np.array_equal(times[:, 1, 3, 4], times[:, 0, 0, 0])
    table = saved()
    name = re.sub(r"[^A-Za-z0-9_]", "_", stack.label)
    np.testing.assert_array_equal(table["Scans_time"].datetime64, times[:, 1, 3, 4])
    np.testing.assert_array_equal(table[f"{name}_time"].datetime64, times[:, 0, 0, 0])
    np.testing.assert_array_equal(table["Band_time"].datetime64, times[:, 1, 3, 4])
    lon = stack[stack.id["Helioprojective Longitude"], (slice(None), 1, 3, 4)]  # each scan's
    np.testing.assert_allclose(table["Band_lon"], lon)
    assert f"{name}_lon" not in table.colnames  # no one place
    assert app.statusBar().currentMessage() == ""  # the earlier note cleared, as nothing was left out
    # no OBSID: the reference data's label, made a file name
    cube = Data(label="cube: 6563/scans", flux=np.ones((3, 4)))
    app.data_collection.append(cube)
    viewer = app.new_data_viewer(ProfileViewer, data=cube)
    [tool] = [tool for tool in viewer.toolbar.tools["save"].subtools if tool.tool_id == "solar:save_profile"]
    saved()
    assert suggested[-1] == "cube_6563_scans maximum profiles.ecsv"
