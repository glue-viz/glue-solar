"""glue_patches' probes: one that raises, as on a glue change it did not foresee, installs its patch."""

import inspect
import re
import sys

import numpy as np
from glue_qt.app.application import GlueLogger
from glue_qt.utils.threading import Worker
from qtpy import QtWidgets
from qtpy.QtCore import QThread

import astropy.units as u
from astropy.io import fits
from astropy.wcs import WCS

from glue_solar import glue_patches


def test_a_probe_that_raises_installs_its_patch(caplog):
    def probe():
        raise AttributeError("a glue internal the probe drives is gone")

    assert glue_patches._needs(probe) is True
    # with a warning that names the probe and its error, not without a word
    [record] = caplog.records
    assert record.levelname == "WARNING"
    assert "probe probe raised AttributeError('a glue internal the probe drives is gone')" in record.getMessage()
    assert glue_patches._needs(lambda: False) is False
    # every patch asks its probe through `_needs`
    assert not re.findall(r"(?<!def )\bneeds_\w+_workaround\(\)", inspect.getsource(glue_patches))


def test_no_probe_raises_on_the_installed_versions(qapp):
    # one that did would install its patch whatever glue, glue-qt and astropy now do
    raised = {}
    for name in re.findall(r"^def (needs_\w+)\(", inspect.getsource(glue_patches), re.MULTILINE):
        try:
            getattr(glue_patches, name)()
        except Exception as error:  # noqa: BLE001 - each probe's, named below
            raised[name] = error
    assert not raised


def test_a_write_to_glue_qt_s_log_off_the_gui_thread_is_made_on_it(qtbot, monkeypatch):
    # the log is sys.stderr, where irispy warns as the observation browser reads on a worker thread: glue-qt 0.4.2
    # edits the log's QTextEdit on the thread that writes, and Qt allows that on the GUI thread only
    gui, button, edits = QThread.currentThread(), QtWidgets.QToolButton(), []
    log = GlueLogger(button_console=button)  # sys.stderr from here until it closes, with the test
    qtbot.addWidget(log)
    monkeypatch.setattr(log._text, "insertPlainText", lambda message: edits.append((message, QThread.currentThread())))
    worker = Worker(sys.stderr.write, "from a worker")  # glue-qt's, as the browser's
    worker.start()
    qtbot.waitUntil(lambda: bool(edits))
    worker.wait()
    sys.stderr.write("from the GUI thread")  # at once
    assert edits == [("from a worker", gui), ("from the GUI thread", gui)]


def test_the_slider_patch_installs_where_glue_qt_reads_an_array_axis_for_a_world_axis(qapp):
    assert glue_patches.needs_slider_world_workaround()  # glue-qt 0.4.2's own method
    assert not glue_patches.needs_slider_world_workaround(glue_patches.sync_sliders_from_state)


def test_two_threads_reading_tables_leave_whole_numbers_converted_to_float():
    """astropy 8.1 kept them whole for good after two overlapping reads, so `Angle.wrap_at` refused 180°."""
    first, second = u.preserve_dtype_by_default(), u.preserve_dtype_by_default()
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)
    second.__exit__(None, None, None)
    assert (180 * u.deg).dtype == float


def test_a_nan_pixel_is_nan_on_each_axis_it_reaches_beside_a_lookup_table():
    """As astropy 8.0.3 gave: the wavelength's pixel, on which the longitude depends too, gave a longitude at pixel 0."""
    header = fits.Header({"WCSAXES": 3, "PC1_3": 0.5, "PS3_0": "WCS-TABLE", "PS3_1": "COORDS"})
    for i, (kind, unit) in enumerate((("HPLN-TAN", "deg"), ("HPLT-TAN", "deg"), ("WAVE-TAB", "m")), 1):
        header.update({f"CTYPE{i}": kind, f"CUNIT{i}": unit, f"CRPIX{i}": 1.0, f"CDELT{i}": 1.0 if i == 3 else 0.1})
    header["CRVAL3"] = 1.0
    row = np.array([(np.arange(1.0, 6)[:, None],)], dtype=[("COORDS", float, (5, 1))])
    wcs = WCS(header, fits.HDUList([fits.PrimaryHDU(), fits.BinTableHDU(row, name="WCS-TABLE")]))
    assert np.isfinite(wcs.pixel_to_world_values(2.0, 2.0, 1.0)).all()
    assert np.isnan(wcs.pixel_to_world_values(2.0, 2.0, np.nan)).all()
    np.testing.assert_array_equal(np.isnan(wcs.pixel_to_world_values(np.nan, 2.0, 1.0)), [True, True, False])
