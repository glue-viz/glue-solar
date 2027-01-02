"""
'IRIS: remove dust', 'IRIS: radiometric calibration' and 'IRIS: correct wavelength drift…', on int16 copies of irispy's test files and irispy-data
files: what glue gets of irispy's own calls.
"""

import gzip
import traceback

import glue.config
import numpy as np
import pytest
from glue.core import Data
from irispy.calibration import apply_radiometric_calibration
from irispy.dust import remove_dust as irispy_remove_dust
from irispy.io import read_raster, read_sji
from irispy.wavelength_drift import calculate_wavelength_drift, remove_wavelength_drift
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg
from qtpy import QtWidgets

import astropy.units as u
from astropy.io import fits

import glue_solar
from glue_solar import describe
from glue_solar.conftest import SCAN, find_irispy_test_file, int16_copy, int16_raster_copy, later_scan
from glue_solar.linking import keep_hpc_linked, link_hpc
from glue_solar.regrid import rebin, regrid_on_time
from glue_solar.sources import calibration
from glue_solar.sources.bursts import sji_bursts
from glue_solar.sources.calibration import _raster_files, correct_wavelength_drift
from glue_solar.sources.loaders import iris
from glue_solar.sources.loaders.iris import image_data, raster_data
from glue_solar.tests.helpers import refused, restore
from glue_solar.tests.test_bursts import SJI_1400

DUST = "IRIS: remove dust"
RADIANCE = "IRIS: radiometric calibration"
DRIFT = "IRIS: correct wavelength drift…"


@pytest.fixture
def sji_path(tmp_path, irispy_test_files):
    """
    4000255147's SJI 1400, 3 frames, stored as int16: lazy in glue; saturated, raw 32760, across the edge of its dust
    at (1, 319, 295) and in a block away from it; frame 0's slit moved 3 pixels right, so part of each frame's dust is
    replaced from the other frames; irispy's cutouts of 3620258102 hold no dust of its bad-pixel table.
    """
    path = int16_copy(find_irispy_test_file(irispy_test_files, SJI_1400), tmp_path / SJI_1400, [0])
    with fits.open(path, mode="update", do_not_scale_image_data=True) as hdulist:
        hdulist[0].data[1, 317:321, 295] = hdulist[0].data[0, 200:203, 200:203] = 32760
        hdulist[1].data[0, hdulist[1].header["SLTPX1IX"]] += 3
    return path


def assert_irispys_dust_removed(dust, path):
    """
    ``dust`` is irispy's ``remove_dust`` of ``path`` read in memory, masked where irispy masks it: NaN, or saturated
    at its value.
    """
    cube = read_sji(path)
    direct = irispy_remove_dust(cube)
    [cid, mask] = dust.main_components[:2]
    values, kept = dust[cid], ~direct.mask
    np.testing.assert_array_equal(dust[mask], direct.mask)
    shown = direct.mask & (direct.data >= 16182)  # saturated, by irispy's read rather than glue's values
    np.testing.assert_array_equal(values[shown], direct.data[shown])
    np.testing.assert_allclose(values[kept], direct.data[kept], rtol=1e-6, atol=0)
    assert (direct.data[kept] != cube.data[kept]).sum() > 100  # dust replaced


def test_the_action_adds_irispys_dust_removed_slit_jaw_image_linked_and_no_viewer(
    app, qtbot, monkeypatch, sji_path, scan_path
):
    monkeypatch.setattr(calibration, "SLAB", 417 * 388)  # slabs of 1 frame, each with 2 on either side
    sji = image_data(sji_path)
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    collection, tree = app.data_collection, app._layer_widget
    collection.extend([raster, sji])
    keep_hpc_linked(collection)
    tree.ui.layerTree.set_selected_layers([sji])
    assert tree._actions[DUST].isVisible()
    tree._actions[DUST].trigger()
    assert iris._RUNNING  # on glue-qt's worker
    assert app.statusBar().currentMessage() == f"Removing dust from {sji.label}…"
    qtbot.waitUntil(lambda: len(collection) == 3 and not iris._RUNNING, timeout=60000)  # irispy on a slow runner
    assert app.statusBar().currentMessage() == ""
    dust = collection[-1]
    label = f"{sji.label} dust removed"
    assert dust.label == label
    name = sji.main_components[0].label  # its values', as the slit-jaw image's
    assert [(cid.label, dust.get_component(cid).units) for cid in dust.main_components] == [
        (name, "DN_IRIS_SJI_FUV"),  # its passband's DN, as irispy reads it
        (f"{name} mask", ""),
        ("Time", ""),
        ("Exposure time", "s"),
    ]
    assert dust.get_component(f"{name} DN / s").units == "DN / s"
    assert_irispys_dust_removed(dust, sji_path)
    assert not any(app.viewers)
    assert tree.ui.layerTree.selected_layers() == [dust]
    assert not tree._actions[DUST].isVisible()  # its dust removed already
    # the slit-jaw image's coordinates, times and per-frame pointing, its helioprojective ones linked
    assert dust.coords._wcs is sji.coords._wcs
    for cid, sji_cid in zip(dust.world_component_ids, sji.world_component_ids):
        np.testing.assert_array_equal(dust[cid], sji[sji_cid])
    for name in ("Time", "Exposure time"):
        np.testing.assert_array_equal(dust[name], sji[name])
    assert {key: dust.meta[key] for key in ("INSTRUME", "TWAVE1", "dust_removed")} == {
        "INSTRUME": "SJI",
        "TWAVE1": 1400.0,
        "dust_removed": True,
    }
    np.testing.assert_array_equal(dust.meta["xcenix"], sji.meta["xcenix"])
    assert link_hpc(collection) == []
    linked = {cid for link in collection.links for cid in (link.get_to_id(), *link.get_from_ids())}
    assert set(dust.world_component_ids[1:]) <= linked


@pytest.mark.remote_data
def test_a_full_size_slit_jaw_image_gives_irispys_dust_removed(monkeypatch, irispy_data):
    """4000255147's SJI 1400, 50 full-size frames gzipped, held as int16, in slabs of 20 frames."""
    path = irispy_data("iris_l2_20130902_163935_4000255147_SJI_1400_t000_f050.fits.gz")
    monkeypatch.setattr(calibration, "SLAB", 20 * 417 * 388)
    assert_irispys_dust_removed(calibration.remove_dust(image_data(path)), path)


@pytest.mark.parametrize(
    ("which", "window"),
    [
        ("3860258481", "Si IV 1403"),
        ("3860258481", "Mg II k 2796"),
        pytest.param("4000005156", "Si IV 1403", marks=pytest.mark.remote_data),
    ],
)
def test_the_radiance_is_irispys_radiometric_calibration(app, request, which, window):
    """The action's ``<label> radiance``, of an FUV or NUV window, is irispy's calibration of it read in memory."""
    if which == "3860258481":
        path = request.getfixturevalue("scan_path")
    else:
        path = request.getfixturevalue("irispy_data")(
            "iris_l2_20130902_182935_4000005156_raster_t000_r00000_si_iv.fits.gz"
        )
    [raster] = raster_data([path], [window])
    app.data_collection.append(raster)
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers([raster])
    tree._actions[RADIANCE].trigger()
    cid = raster.main_components[0]
    said = f"{raster.label}: pick '{cid.label} radiance' as a layer's attribute to see it"  # no viewer shows it by itself
    assert app.statusBar().currentMessage() == said
    radiance, factor = raster.id[f"{cid.label} radiance"], raster.id[f"{cid.label} radiance per DN / s"]
    assert raster.get_component(radiance).units == "erg / (Angstrom s sr cm2)"
    assert raster.get_component(factor).units == "erg / (Angstrom DN sr cm2)"
    assert not any(raster.get_component(factor).data.strides[:-1])  # one spectrum held
    direct = apply_radiometric_calibration(read_raster(path, spectral_windows=[window])[window][0])
    values, kept = raster[radiance], ~direct.mask
    np.testing.assert_array_equal(np.isnan(values), direct.mask)
    np.testing.assert_allclose(values[kept], direct.data[kept], rtol=1e-6, atol=0)


def test_a_calibrated_session_is_kept_and_restores_the_radiance(app, qtbot, monkeypatch, tmp_path, scan_path):
    """
    The calibration of the nine windows of 3860258481's scan grows the session glue-solar keeps as glue closes by under
    0.1 MB, not by their factors' 1.3 MB of float64 values, over the 1 MB it keeps, and the session restores each
    factor as one spectrum held and the same radiance.
    """
    monkeypatch.setattr(glue.config, "CFG_DIR", str(tmp_path))  # glue's settings folder, not the user's
    windows = raster_data([scan_path])
    app.data_collection.extend(windows)
    app.save_session(str(tmp_path / "before.glu"))
    radiances = [calibration.radiometric_calibration(data) for data in windows]
    app.show()
    glue_solar._save_last_session(app)  # as glue's window closes
    last = tmp_path / "glue-solar-last-session.glu"
    assert last.stat().st_size - (tmp_path / "before.glu").stat().st_size < 1e5
    restored = restore(qtbot, monkeypatch, last)
    for data, back, radiance in zip(windows, restored.data_collection, radiances, strict=True):
        factor = back.get_component(f"{radiance.label} per DN / s")
        assert factor.units == "erg / (Angstrom DN sr cm2)"
        assert not any(factor.data.strides[:-1])
        np.testing.assert_array_equal(back[radiance.label], data[radiance])


def test_a_stacks_radiance_is_each_scans_own(app, stack_paths):
    """
    The action's ``<label> radiance`` of a lazy stack of 3860258481's three scans is, at each scan, that of the scan
    loaded alone within 0.2%: its factor one spectrum, at the wavelengths its scans share and the stack's first date.
    """
    [stack] = raster_data(stack_paths, ["Mg II k 2796"], stack=True)
    app.data_collection.append(stack)
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers([stack])
    tree._actions[RADIANCE].trigger()
    cid = stack.main_components[0]
    radiance, factor = stack.id[f"{cid.label} radiance"], stack.id[f"{cid.label} radiance per DN / s"]
    assert not any(stack.get_component(factor).data.strides[:-1])  # one spectrum held
    for k, path in enumerate(stack_paths):
        [scan] = raster_data([path], ["Mg II k 2796"])
        alone = calibration.radiometric_calibration(scan)
        # the response at the stack's first date rather than the scan's own: the effective area changes by at most
        # 0.12% in 10 hours
        np.testing.assert_allclose(stack[radiance][k], scan[alone], rtol=0 if k == 0 else 2e-3, atol=0)


@pytest.mark.filterwarnings("ignore:Mean of empty slice:RuntimeWarning")  # a bin with every sample missing: NaN
@pytest.mark.parametrize("bins", [(2, 2, 1), (1, 1, 2), (1, 2, 3), (2, 1, 1, 2)])
def test_a_rebinned_windows_radiance_is_its_radiance_rebinned(app, scan_path, stack_paths, bins):
    """
    The action's ``<label> radiance`` of 3860258481's C II 1336, or a stack of its scans, rebinned by 'IRIS: rebin…' is
    its radiance rebinned within the factor's change across one bin, as a bin is the mean of the window's pixels: the
    factor, of the window's spectral dispersion and solid angle at each bin's middle, is within 1e-4 of the window's
    mean over the bin.
    """
    stack = len(bins) == 4
    [data] = raster_data(stack_paths if stack else [scan_path], ["C II 1336"], stack=stack)
    rebinned = rebin(data, bins)
    app.data_collection.append(rebinned)
    tree = app._layer_widget
    tree.ui.layerTree.set_selected_layers([rebinned])
    tree._actions[RADIANCE].trigger()
    cid, label = rebinned.main_components[0], data.main_components[0].label
    radiance = data[calibration.radiometric_calibration(data)]
    factor = data[f"{label} radiance per DN / s"]
    covered = tuple(slice(0, n * b) for n, b in zip(rebinned.shape, bins))
    shape = [m for n, b in zip(rebinned.shape, bins) for m in (n, b)]

    def binned(values, operation=np.nanmean):  # as 'IRIS: rebin…' bins them
        return operation(values[covered].reshape(shape), axis=tuple(range(1, len(shape), 2)))

    np.testing.assert_allclose(rebinned[f"{cid.label} radiance per DN / s"], binned(factor, np.mean), rtol=1e-4, atol=0)
    change = (binned(factor, np.max) - binned(factor, np.min)) / binned(factor, np.mean)
    got, expected = rebinned[f"{cid.label} radiance"], binned(radiance)
    np.testing.assert_array_equal(np.isnan(got), np.isnan(expected))
    kept = ~np.isnan(expected)
    # and 1e-5: the rebinned DN / s is a bin's mean DN over its mean exposure time, its steps' 1e-6 apart
    assert np.all(np.abs(got - expected)[kept] <= ((change + 1e-5) * binned(np.abs(radiance)))[kept])


def test_refusals_show_why(app, monkeypatch, sji_path, scan_path):
    sji = image_data(sji_path)
    [raster] = raster_data([scan_path], ["Si IV 1403"])
    plain = Data(label="plain", x=np.zeros((3, 4, 5)))
    dust = calibration.remove_dust(sji)
    rebinned = rebin(dust, (1, 2, 2))  # data made from it keep its meta['dust_removed']
    regridded, binned = regrid_on_time(dust), rebin(sji, (1, 2, 2))  # whose pixels irispy cannot place dust in
    [bursts, _] = sji_bursts(sji)  # its labels, with its meta and coordinates
    collection = app.data_collection
    collection.extend([sji, raster, plain, dust, rebinned, regridded, binned, bursts])
    shown = []
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tree = app._layer_widget
    for action, datasets in (
        (DUST, (raster, plain, dust, rebinned, regridded, binned, bursts)),
        (RADIANCE, (sji, plain)),
    ):
        for data in datasets:
            tree.ui.layerTree.set_selected_layers([data])
            refused(tree._actions[action])
    tree.ui.layerTree.set_selected_layers([raster])
    tree._actions[RADIANCE].trigger()
    refused(tree._actions[RADIANCE])  # calibrated already: hidden at once, the row still selected
    assert not iris._RUNNING  # no thread started
    assert shown == [
        f"Could not remove dust\n{raster.label} is not an IRIS slit-jaw image.",
        "Could not remove dust\nplain is not an IRIS slit-jaw image.",
        f"Could not remove dust\n{dust.label} has its dust removed already.",
        f"Could not remove dust\n{rebinned.label} has its dust removed already.",
        f"Could not remove dust\n{regridded.label} has its dust removed already.",
        f"Could not remove dust\n{binned.label} is rebinned or regridded: irispy finds dust in the pixels of a file only.",
        f"Could not remove dust\n{bursts.label} is not an IRIS slit-jaw image.",
        f"Could not calibrate the radiance\n{sji.label} is not an IRIS raster window.",
        "Could not calibrate the radiance\nplain is not an IRIS raster window.",
        f"Could not calibrate the radiance\n{raster.label} has its radiance already.",
    ]
    assert len(collection) == 8


@pytest.fixture
def drift_paths(tmp_path, irispy_test_files):
    """
    3824262996's O I 1356, Si IV 1394 and Mg II k 2796, 8 steps half an hour apart, stored as int16, and a scan as it 4
    hours later, in the folder of another observation's file; a sample of Si IV 1394 saturated, raw 32760, in both.
    """
    name = "iris_l2_20140708_114109_3824262996_raster_t000_r0000{}_wavelength_drift.fits"
    path = int16_raster_copy(find_irispy_test_file(irispy_test_files, name.format(0)), tmp_path / name.format(0))
    with fits.open(path, mode="update", do_not_scale_image_data=True) as hdulist:
        hdulist[2].data[3, 500, 12] = 32760
    int16_raster_copy(find_irispy_test_file(irispy_test_files, SCAN), tmp_path / SCAN)
    return path, later_scan(path, tmp_path / name.format(1), 14400)


def assert_irispys_drift_removed(corrected, paths, window, scan=slice(0, 1)):
    """``corrected`` is a ``scan`` of irispy's own ``window`` of ``paths``, read in one call, without their drift."""
    rasters = read_raster(list(paths))
    direct = remove_wavelength_drift(rasters, calculate_wavelength_drift(rasters))[window][scan]
    [cid, mask] = corrected.main_components[:2]
    values, saturated = corrected[cid].reshape(direct.shape), direct.meta["saturated"]
    np.testing.assert_allclose(values[~saturated], direct.data[~saturated], rtol=1e-6)
    np.testing.assert_array_equal(values[saturated], 16182)
    np.testing.assert_array_equal(corrected[mask].reshape(direct.shape), direct.mask)
    added = direct.meta["wavelength drift"].to_value("Angstrom")
    np.testing.assert_allclose(corrected.meta["wavelength drift"].reshape(added.shape), added)
    return added


def test_the_action_shows_the_observations_drift_and_adds_the_window_without_it(app, qtbot, monkeypatch, drift_paths):
    monkeypatch.setattr(calibration, "SLAB", 3 * 1095 * 30)  # slabs of 3 steps
    [raster] = raster_data(drift_paths[:1], ["Si IV 1394"])  # the later scan, not loaded, is in the folder
    raster.meta["rest_wavelength"] = 1393.8
    raster.coords.pointing_offset = (1.5, -0.5)
    collection, tree, shown, accept = app.data_collection, app._layer_widget, [], [False, True]

    def answer(dialog):
        assert "_add" not in {frame.name for frame in traceback.extract_stack()}  # the worker's slot has returned
        qtbot.waitUntil(lambda: not iris._RUNNING)  # the worker ends in the dialog's event loop, if not before
        [canvas] = dialog.findChildren(FigureCanvasQTAgg)
        canvas.draw()
        shown.append((dialog.findChild(QtWidgets.QLabel).text(), canvas.figure.axes[0]))
        return QtWidgets.QDialog.Accepted if accept.pop(0) else QtWidgets.QDialog.Rejected

    monkeypatch.setattr(QtWidgets.QDialog, "exec", answer)
    collection.append(raster)
    keep_hpc_linked(collection)
    tree.ui.layerTree.set_selected_layers([raster])
    assert tree._actions[DRIFT].isVisible()
    tree._actions[DRIFT].trigger()
    assert app.statusBar().currentMessage() == "Measuring the wavelength drift in 2 raster files…"
    qtbot.waitUntil(lambda: len(shown) == 1, timeout=60000)
    assert list(collection) == [raster]  # Cancel
    tree._actions[DRIFT].trigger()
    qtbot.waitUntil(lambda: len(collection) == 2 and not iris._RUNNING, timeout=60000)
    corrected = collection[-1]
    assert corrected.label == f"{raster.label} drift corrected"
    added = assert_irispys_drift_removed(corrected, drift_paths, "Si IV 1394")
    alone = calculate_wavelength_drift(read_raster(drift_paths[0]))["FUV"].to_value("Angstrom")
    assert np.abs(added - alone).max() > 1e-4  # measured over both scans
    (text, axes), again = shown
    assert again[0] == text
    assert "irispy fits this to the observation's 2 raster files in the folder: a drift of " in text
    table, (wavelengths, _) = calculate_wavelength_drift(read_raster(list(drift_paths))), describe.wavelengths(raster)
    minutes = (table["time"] - table["time"][0]).to_value("min")
    for curve, name in zip(axes.lines, ("O I", "FUV")):
        np.testing.assert_allclose(curve.get_xdata(), minutes)
        velocities = table[name].to_value("Angstrom") / wavelengths.mean() * 299792.458
        np.testing.assert_allclose(curve.get_ydata(), velocities)
    [band] = axes.patches
    np.testing.assert_allclose([band.get_x(), band.get_x() + band.get_width()], minutes[[0, 7]])  # its own 8 steps
    assert corrected.get_component(corrected.main_components[0]).units == "DN_IRIS_FUV"
    # the window's coordinates, times and metadata, without the rest wavelength set, which can hold the same offset
    assert corrected.coords._wcs is raster.coords._wcs
    assert corrected.coords.pointing_offset == (1.5, -0.5)
    for name in ("Time", "Exposure time"):
        np.testing.assert_array_equal(corrected[name], raster[name])
    assert "rest_wavelength" not in corrected.meta
    assert corrected.meta["raster files"] == raster.meta["raster files"]
    assert link_hpc(collection) == []
    assert not any(app.viewers)
    tree.ui.layerTree.set_selected_layers([corrected])
    assert not tree._actions[DRIFT].isVisible()


def test_a_stacks_scans_are_corrected_each_and_a_session_keeps_them(app, qtbot, monkeypatch, tmp_path, drift_paths):
    [stack] = raster_data(drift_paths[::-1], ["Mg II k 2796"], stack=True)
    corrected = correct_wavelength_drift(stack)
    rasters = read_raster(list(drift_paths))
    direct = remove_wavelength_drift(rasters, calculate_wavelength_drift(rasters))["Mg II k 2796"]
    cid = corrected.main_components[0]
    np.testing.assert_allclose(corrected[cid], direct.data, rtol=1e-6)
    app.data_collection.extend([stack, corrected])
    app.save_session(tmp_path / "drift.glu", include_data=False)
    contents = restore(qtbot, monkeypatch, tmp_path / "drift.glu").data_collection
    restored = contents[1]
    np.testing.assert_array_equal(restored[cid.label], corrected[cid])
    np.testing.assert_array_equal(restored.meta["wavelength drift"], corrected.meta["wavelength drift"])
    assert describe.same_file(*contents)  # so that it follows the quicklook's point still


def test_the_raster_files_of_an_observation_are_found_beside_its_own(tmp_path, drift_paths):
    first, later = drift_paths
    [raster] = raster_data([first], ["Si IV 1394"])
    assert _raster_files(raster) == ([first], (first, later))
    (tmp_path / f"{first.name}.gz").write_bytes(gzip.compress(first.read_bytes()))
    (tmp_path / f"{later.name}.part").touch()
    assert _raster_files(raster) == ([first], (first, later))  # not read twice
    cached = [tmp_path / "pooch" / f"{k * 32}-{path.name}" for k, path in zip("ab", drift_paths)]  # as pooch names them
    cached[0].parent.mkdir()
    for path, copy in zip(drift_paths, cached):
        copy.write_bytes(path.read_bytes())
    assert _raster_files(raster_data(cached[1:], ["Si IV 1394"])[0]) == (cached[1:], tuple(cached))
    scan = tmp_path / "scan.fits"
    scan.write_bytes(first.read_bytes())  # not renamed: Windows renames no file mapped into memory
    [alone] = raster_data([scan], ["Si IV 1394"])
    assert _raster_files(alone) == ([tmp_path / "scan.fits"], (tmp_path / "scan.fits",))


@pytest.mark.filterwarnings("ignore:Too few shifts to fit the FUV drift")
def test_no_drift_is_said_and_other_data_refused(app, qtbot, monkeypatch, drift_paths, sji_path):
    folder = drift_paths[0].parent
    [raster] = raster_data([folder / SCAN], ["Si IV 1403"])
    [window] = raster_data(drift_paths[:1], ["Si IV 1394"])
    corrected, binned, sji = correct_wavelength_drift(window), rebin(window, (1, 5, 1)), image_data(sji_path)
    collection, shown = app.data_collection, []
    collection.extend([raster, corrected, binned, sji])
    monkeypatch.setenv("GLUE_TESTING", "False")  # glue raises the error instead while testing
    monkeypatch.setattr(QtWidgets.QMessageBox, "exec_", lambda box: shown.append(box.text()))
    tree = app._layer_widget
    for data in (corrected, binned, sji):
        tree.ui.layerTree.set_selected_layers([data])
        refused(tree._actions[DRIFT])
    tree.ui.layerTree.set_selected_layers([raster])
    tree._actions[DRIFT].trigger()
    qtbot.waitUntil(lambda: len(shown) == 4 and not iris._RUNNING, timeout=60000)
    title = "Could not measure the wavelength drift\n"
    assert shown[:3] == [
        f"{title}{corrected.label} has its wavelength drift corrected already.",
        f"{title}{binned.label} is not as loaded: correct the window it is made from instead.",
        f"{title}{sji.label} is not an IRIS raster window.",
    ]
    assert shown[3].startswith(
        f"{title}irispy measures no FUV drift in the observation's 1 raster file in the folder: it finds O I 1355.60 Å in "
    )
    assert len(collection) == 4


@pytest.mark.filterwarnings("ignore:The measured coverage is too short")
def test_a_short_scan_gets_one_shift_and_a_file_without_the_line_says_so(app, monkeypatch, tmp_path, irispy_test_files):
    name = "iris_l2_20260206_210853_3460104433_raster_t000_r00000.fits"  # C II 1336 and Mg II k 2796, 8 steps
    source = find_irispy_test_file(irispy_test_files, name)
    fuv, nuv = raster_data([int16_raster_copy(source, tmp_path / name)], ["C II 1336", "Mg II k 2796"])
    shown, (_, files) = [], _raster_files(nuv)
    monkeypatch.setattr(QtWidgets.QDialog, "exec", lambda box: shown.append(box.findChild(QtWidgets.QLabel).text()))
    calibration._show_drift(nuv, app.data_collection, files, calibration._drift(files, "NUV"))
    shift = calculate_wavelength_drift(read_raster(files[0]))["NUV"][0].to_value("Angstrom")
    velocity = shift / describe.wavelengths(nuv)[0].mean() * 299792.458
    assert shown[0].startswith(
        f"irispy fits this to the observation's 1 raster file in the folder: one shift of {velocity:+.2f} km / s, as less"
    )
    with pytest.raises(ValueError, match="^No window of the observation has O I 1355.60 Å, on which irispy measures the"):
        correct_wavelength_drift(fuv)


def test_stray_exposures_do_not_flatten_the_drift_shown_nor_a_missing_one_move_the_band(app, monkeypatch, drift_paths):
    with fits.open(drift_paths[0], mode="update", do_not_scale_image_data=True) as hdulist:
        hdulist[-2].data[0, hdulist[-2].header["EXPTIMEN"]] = 0
    [raster] = raster_data(drift_paths[:1], ["Mg II k 2796"])
    table = calibration._drift(drift_paths, "NUV").copy()
    table["Ni I"][[4, 9, 12]] = 0.24 * table["Ni I"].unit  # 26 km / s, as noise gives
    table["time"] += 1 * u.ms  # the missing exposure, timed at its start, is before the first
    shown = []
    monkeypatch.setattr(QtWidgets.QDialog, "exec", lambda box: shown.append(box.findChild(FigureCanvasQTAgg).figure))
    calibration._show_drift(raster, app.data_collection, drift_paths, table)
    [axes] = shown[0].axes
    each, fitted = (line.get_ydata() for line in axes.lines)
    low, high = axes.get_ylim()
    assert low < fitted.min()
    assert fitted.max() < high < each[4]
    assert axes.lines[0].get_label() == f"Ni I 2799.47 Å, each exposure ({np.sum((each < low) | (each > high))} outside)"
    [band], minutes = axes.patches, axes.lines[0].get_xdata()
    np.testing.assert_allclose([band.get_x(), band.get_x() + band.get_width()], minutes[[0, 7]])
