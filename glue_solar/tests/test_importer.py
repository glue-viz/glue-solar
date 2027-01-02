import copy
import gzip
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from irispy.io import read_raster, read_sji
from qtpy.QtCore import QEvent, QMetaObject, Qt
from qtpy.QtGui import QCursor
from qtpy.QtTest import QTest
from qtpy.QtWidgets import QApplication, QDialog, QFileDialog, QInputDialog, QStyle, QStyleOptionViewItem

import astropy.units as u
from astropy.io import fits
from astropy.utils.masked import Masked
from astropy.wcs.wcsapi import HighLevelWCSWrapper
from astropy.wcs.wcsapi.high_level_api import values_to_high_level_objects
from astropy.wcs.wcsapi.wrappers import BaseWCSWrapper

from glue_solar.conftest import (
    MD5,
    OBS_A,
    OBS_B,
    OBS_C,
    OBS_S,
    find_irispy_test_file,
    int16_raster_copy,
    later_scan,
    startobs,
)
from glue_solar.sources.iris import is_iris_fits, read_iris_file
from glue_solar.sources.loaders import iris
from glue_solar.sources.loaders.iris import (
    _RUNNING,
    QtIRISImporter,
    image_data,
    raster_data,
)
from glue_solar.sources.loaders.scan import extract_archive, find_observation_files, scan_directory
from glue_solar.tests.helpers import load_selected, scanned

# The unit glue is shown each world axis in, by physical type; time, scan and the others keep their own
SHOWN = {"em.wl": u.AA, "custom:pos.helioprojective.lat": u.arcsec, "custom:pos.helioprojective.lon": u.arcsec}


@pytest.fixture
def dialog(qtbot, iris_tree):
    dlg = QtIRISImporter(iris_tree)
    qtbot.addWidget(dlg)
    scanned(qtbot, dlg)
    return dlg


def _row(dialog, obsid):
    tree = dialog.obs_tree
    return next(tree.topLevelItem(i) for i in range(tree.topLevelItemCount()) if tree.topLevelItem(i).text(1) == obsid)


def test_tests_keep_off_the_users_settings(tmp_path):
    """
    The canary for the macOS QSettings leak: conftest's isolated settings and the runner's config dir keep the
    tests off the user's own preferences.
    """
    from glue import config

    from glue_solar.sources.loaders import iris

    # as paths: Qt writes a file's name with '/' on every system
    assert Path(iris.QSettings("glue-solar", "glue-solar").fileName()).parent == tmp_path
    assert config.CFG_DIR != os.path.join(os.path.expanduser("~"), ".glue")


def test_tree_lists_observations_and_files(dialog):
    assert dialog.obs_tree.topLevelItemCount() == 3
    row = _row(dialog, OBS_A[2])
    children = [row.child(i).text(0) for i in range(row.childCount())]
    assert children == [
        "SJI_1400",
        "C II 1336 — 2 raster file(s)",
        "Mg II k 2796 — 2 raster file(s)",
        "AIA 171_THIN",
    ]
    assert all(row.child(i).isFirstColumnSpanned() for i in range(row.childCount()))
    assert row.text(2) == "Test raster 1x2 3s"
    assert row.text(5) == "4"
    # in words, not FITS keywords
    header = dialog.obs_tree.headerItem()
    columns = ["Start", "OBSID", "Description", "Pointing", "Roll", "Files"]
    assert [header.text(i) for i in range(header.columnCount())] == columns
    assert [row.text(i) for i in (0, 3, 4)] == ["2025-03-28T22:56:28", "1.5″, -2.5″", "0.0°"]


def test_derived_raster_file_is_never_a_window_and_counted(dialog, qtbot, tmp_path):
    tree = dialog.obs_tree
    assert OBS_S not in [tree.topLevelItem(i).text(1) for i in range(tree.topLevelItemCount())]
    assert dialog.status.text() == "Skipped 1 raster file(s) that are not Level 2"
    dialog.set_directory(tmp_path)  # nothing left out, so the count goes
    scanned(qtbot, dialog)
    assert dialog.status.text() == ""


def test_a_raster_file_that_cannot_be_read_is_named_and_its_scan_said_missing(qtbot, stack_paths):
    stack_paths[1].write_bytes(b"")  # as an interrupted download leaves it: the stack missed a scan with no word
    dialog = QtIRISImporter(stack_paths[0].parent)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    assert dialog.status.text() == f"Cannot read {stack_paths[1].name}: empty, cut short or not FITS."
    row = _row(dialog, "3860258481")
    assert row.child(0).text(0) == "C II 1336 — 2 raster file(s), no scan 1"


def test_ticking_the_observation_ticks_its_files(dialog):
    row = _row(dialog, OBS_A[2])
    row.setCheckState(0, Qt.Checked)
    assert len(dialog.selected()) == 4


def test_a_row_clicked_beside_its_box_loads_with_none_ticked(dialog, qtbot):
    # the click only highlighted it, and "Load selected" said that nothing was loaded
    dialog.show()
    row, tree = _row(dialog, OBS_A[2]), dialog.obs_tree
    row.setExpanded(True)

    def click(item):
        shown = tree.visualItemRect(item).intersected(tree.viewport().rect())  # a wide font's text runs out of sight
        QTest.mouseClick(tree.viewport(), Qt.LeftButton, pos=shown.center())
        assert item.checkState(0) == Qt.Unchecked
        return [name for _, _, name in dialog.selected()]

    [mg] = [child for child in map(row.child, range(row.childCount())) if child.text(0).startswith("Mg II k")]
    assert click(mg) == ["Mg II k 2796"]
    assert len(click(row)) == 4  # all the observation has, as its box ticks
    tick(dialog, "C II")
    assert [name for _, _, name in dialog.selected()] == ["C II 1336"]  # a tick rules
    row.setCheckState(0, Qt.Unchecked)
    assert click(_row(dialog, OBS_B[2])) == ["SJI_2832"]
    assert _filtered(dialog, qtbot, "mg II") == [OBS_A[2]]  # no longer in sight, so not loaded
    assert dialog.selected() == []


def test_load_selected_real_sji(qtbot, tmp_path, irispy_test_files):
    source = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    shutil.copy2(source, tmp_path / source.name)
    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    dialog.obs_tree.topLevelItem(0).setCheckState(0, Qt.Checked)
    load_selected(qtbot, dialog)
    assert len(dialog.datasets) == 1
    data = dialog.datasets[0]
    assert data is dialog.first_image
    assert data.label == "SJI 1400 2021-09-05 00:18"
    assert data.shape == (62, 40, 37)
    assert data.style.preferred_cmap.name == "irissji1400"


def counted_reads(monkeypatch, on_read=None):
    """
    The ``(files, windows)`` of each read of raster files, as the loaders make them: each file's, without irispy's of
    that file alone, then for a stack irispy's of its files together; ``on_read(n)`` after the n-th, on the thread that
    reads.
    """
    reads, iris_raw_windows = [], iris._raw_windows

    def counted(read):
        def count(files, spectral_windows=None, **kwargs):
            result = read(files, spectral_windows, **kwargs)
            if read is iris_raw_windows or isinstance(files, list):
                reads.append((files, spectral_windows))
                if on_read is not None:
                    on_read(len(reads))
            return result

        return count

    # the loaders import irispy's as they read
    monkeypatch.setattr(
        "irispy.io.read_raster", counted(lambda files, windows, **kw: read_raster(files, spectral_windows=windows, **kw))
    )
    monkeypatch.setattr(iris, "_raw_windows", counted(iris_raw_windows))
    return reads


def test_ticked_raster_windows_of_an_observation_are_read_together_file_by_file(qtbot, monkeypatch, stack_paths):
    # each read maps the file, and a mapped file stays open; one file at a time, so that a load can stop between them
    reads = counted_reads(monkeypatch)
    scans = stack_paths
    dialog = QtIRISImporter(scans[0].parent)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    row = _row(dialog, "3860258481")
    entries = [row.child(i) for i in range(row.childCount()) if "raster file(s)" in row.child(i).text(0)][:2]
    for entry in entries:
        entry.setCheckState(0, Qt.Checked)
    dialog.stack.setChecked(False)
    load_selected(qtbot, dialog)
    windows = [name for _, _, name, _ in dialog.loaded]
    assert reads == [(scan, windows) for scan in scans]
    assert len(windows) == 2
    for _, _, name, datasets in dialog.loaded:
        assert [data.label for data in datasets] == [data.label for data in raster_data(scans, [name])]


def tick(dialog, *entries):
    """Tick the entries of ``OBS_A`` whose names start with any of ``entries``."""
    row = _row(dialog, OBS_A[2])
    for item in map(row.child, range(row.childCount())):
        if item.text(0).startswith(entries):
            item.setCheckState(0, Qt.Checked)


def test_main_window_lists_the_ticked_raster_windows_shown_for_two_or_more(dialog):
    combo, row = dialog.main_window, _row(dialog, OBS_A[2])
    windows = {row.child(i).text(0).split(" — ")[0]: row.child(i) for i in range(row.childCount())}

    def ticked(name, state=Qt.Checked):
        """The windows listed, the one shown and whether Main window shows, a choice from two or more."""
        windows[name].setCheckState(0, state)
        assert combo.isHidden() == dialog.main_window_label.isHidden()
        return [combo.itemText(i) for i in range(combo.count())], combo.currentText(), not combo.isHidden()

    assert (combo.isHidden(), dialog.main_window_label.isHidden()) == (True, True)
    assert ticked("C II 1336") == (["C II 1336"], "C II 1336", False)
    assert ticked("Mg II k 2796") == (["C II 1336", "Mg II k 2796"], "Mg II k 2796", True)  # by default
    combo.setCurrentText("C II 1336")
    combo.textActivated.emit("C II 1336")  # as the user chooses it
    assert ticked("Mg II k 2796", Qt.Unchecked) == (["C II 1336"], "C II 1336", False)
    assert ticked("Mg II k 2796") == (["C II 1336", "Mg II k 2796"], "C II 1336", True)  # kept while ticked
    assert ticked("C II 1336", Qt.Unchecked) == (["Mg II k 2796"], "Mg II k 2796", False)
    assert ticked("Mg II k 2796", Qt.Unchecked) == ([], "", False)


def from_the_worker(widget, method):
    """The user's ``widget.method()`` on the GUI thread, which the worker thread waits for."""
    # on the GUI thread it would wait for itself: a load moved back there fails rather than hangs
    assert threading.current_thread() is not threading.main_thread()
    QMetaObject.invokeMethod(widget, method, Qt.BlockingQueuedConnection)


def test_load_reads_a_file_at_a_time_off_the_gui_thread(dialog, qtbot, monkeypatch):
    tick(dialog, "SJI_1400", "Mg II k")
    dialog.stack.setChecked(True)
    on_gui = []
    reads = counted_reads(monkeypatch, lambda n: on_gui.append(threading.current_thread() is threading.main_thread()))
    dialog.accepted.connect(lambda: on_gui.append(threading.current_thread() is threading.main_thread()),
                            Qt.DirectConnection)  # on the thread that accepts
    progress = []  # and whether anything that would start or change a load can be used meanwhile
    widgets = dialog.ok, dialog.change, dialog.recursive, dialog.obs_tree, dialog.stack, dialog.quicklook
    dialog.progress.valueChanged.connect(lambda value: progress.append((value, any(w.isEnabled() for w in widgets))))
    load_selected(qtbot, dialog)
    assert dialog.result() == QDialog.Accepted
    assert [files for files, _ in reads] == [*reads[2][0], reads[2][0]]  # each file, then irispy's of them together
    assert on_gui == [False, False, False, True]  # the reads, then the result
    # from the scan's 100%, the slit-jaw file, each raster file, each again as irispy reads them, then the color limits
    assert progress == [(value, False) for value in (0, 16, 33, 50, 66, 83, 100)]
    assert [data.ndim for data in dialog.datasets] == [3, 4]


def test_stop_keeps_the_entries_read_in_full(dialog, qtbot, monkeypatch):
    tick(dialog, "SJI_1400", "Mg II k")
    dialog.stack.setChecked(True)
    dialog.shown = lambda loaded, quicklooks, main: [datasets[0] for *_, datasets in loaded]

    def stop_in_the_first_file(n):
        if n == 1:  # the user presses Stop while raster file 1 is read
            from_the_worker(dialog.cancel, "click")

    reads = counted_reads(monkeypatch, stop_in_the_first_file)
    load_selected(qtbot, dialog)
    assert len(reads) == 1  # file 2 is not read
    assert dialog.result() == QDialog.Accepted
    assert [kind for _, kind, _, _ in dialog.loaded] == ["sji"]
    assert [data.label for data in dialog.datasets] == ["SJI 1400 2025-03-28 22:56"]
    [data] = dialog.datasets
    assert data.get_component(data.main_components[0])._counts is not None  # not left to its first viewer


@pytest.mark.parametrize("stack", [False, True])
def test_stop_keeps_every_window_of_a_raster_read_in_full(dialog, qtbot, monkeypatch, stack):
    # both windows of OBS_A come from the same two raster files, read together: Stop during the last read, of file 2, or
    # for a stack irispy's of both files, each only opened until then
    tick(dialog, "C II", "Mg II k")
    dialog.stack.setChecked(stack)
    last = 3 if stack else 2

    def stop_in_the_last_read(n):
        if n == last:
            from_the_worker(dialog.cancel, "click")

    reads = counted_reads(monkeypatch, stop_in_the_last_read)
    load_selected(qtbot, dialog)
    assert len(reads) == last
    assert dialog.result() == QDialog.Accepted
    assert [name for _, _, name, _ in dialog.loaded] == ["C II 1336", "Mg II k 2796"]


@pytest.mark.parametrize(("pressed", "loaded"), [(1, []), (2, ["C II 1336", "Mg II k 2796"])])
def test_stop_while_irispy_reads_a_stack_s_files_waits_for_the_one_it_is_in(
    dialog, qtbot, monkeypatch, pressed, loaded
):
    tick(dialog, "C II", "Mg II k")
    dialog.stack.setChecked(True)
    opened = []

    def read(files, *, progress=None, **kwargs):
        def pressing(paths):
            for path in progress(paths):
                opened.append(path)
                if len(opened) == pressed:
                    from_the_worker(dialog.cancel, "click")
                yield path

        return read_raster(files, progress=pressing, **kwargs)

    monkeypatch.setattr("irispy.io.read_raster", read)
    load_selected(qtbot, dialog)
    assert len(opened) == pressed
    assert [name for _, _, name, _ in dialog.loaded or []] == loaded  # the last file read, the stack is in full
    assert dialog.status.text() == ("" if loaded else "Nothing was loaded")


def test_stop_before_a_stack_s_files_are_read_together_loads_nothing(dialog, qtbot, monkeypatch):
    tick(dialog, "C II")
    dialog.stack.setChecked(True)
    reads = counted_reads(monkeypatch, lambda n: n == 2 and from_the_worker(dialog.cancel, "click"))
    load_selected(qtbot, dialog)
    assert len(reads) == 2
    assert dialog.status.text() == "Nothing was loaded"


def test_a_load_that_reads_nothing_keeps_the_browser_open_with_its_ticks(dialog, qtbot, monkeypatch):
    dialog.show()
    load_selected(qtbot, dialog)  # with nothing ticked
    assert dialog.isVisible()
    assert dialog.status.text() == "Nothing was loaded: tick or click what to load"
    tick(dialog, "Mg II k")
    reads = counted_reads(monkeypatch, lambda n: from_the_worker(dialog.cancel, "click"))  # Stop, in its first file
    load_selected(qtbot, dialog)
    assert len(reads) == 1
    assert dialog.isVisible()
    assert dialog.result() != QDialog.Accepted
    assert dialog.status.text() == "Nothing was loaded"
    assert dialog.obs_tree.topLevelItemCount() == 3  # the scan, and the tick, to load again
    assert [name for _, _, name in dialog.selected()] == ["Mg II k 2796"]


def test_a_failure_once_the_files_are_read_reads_none_again(dialog, qtbot, monkeypatch):
    tick(dialog, "Mg II k")
    dialog.stack.setChecked(True)

    def fail(*args):
        raise ValueError("The scans differ.")

    monkeypatch.setattr(iris, "_stack_data", fail)
    reads = counted_reads(monkeypatch)
    load_selected(qtbot, dialog)
    assert len(reads) == 3  # each file once and both together: none again to find the one that fails
    assert dialog.status.text() == (
        "Loading Mg II k 2796 from 2 raster files failed: The scans differ. "
        "Untick 'Stack sequential raster scans' to load each scan by itself."
    )


def test_closing_the_dialog_drops_the_load(dialog, qtbot, monkeypatch):
    tick(dialog, "SJI_1400", "Mg II k")

    def close_in_the_first_file(n):
        if n == 1:
            from_the_worker(dialog, "reject")

    reads = counted_reads(monkeypatch, close_in_the_first_file)
    dialog.ok.click()
    qtbot.waitUntil(lambda: not _RUNNING, timeout=60_000)
    assert len(reads) == 1
    assert dialog.result() == QDialog.Rejected
    assert dialog.datasets == []
    assert dialog.loaded == []
    assert dialog.ok.isEnabled()  # ready for another
    assert dialog.cancel.text() == "Cancel"


@pytest.mark.parametrize(
    ("quicklook", "shown"),
    [(True, ["SJI 1400 {}", "C II 1336 {} stack", "Mg II k 2796 {} stack"]), (False, ["SJI 1400 {}"])],
)
def test_color_limits_of_what_browse_iris_shows_are_counted_in_the_background(qtbot, monkeypatch, iris_tree, quicklook,
                                                                              shown):
    from glue_solar.sources.iris import _shown, browse_iris

    loaded, entries = [], []

    def load(dialog):
        qtbot.addWidget(dialog)
        scanned(qtbot, dialog)
        _row(dialog, OBS_A[2]).setCheckState(0, Qt.Checked)
        dialog.quicklook.setChecked(quicklook)
        load_selected(qtbot, dialog)
        loaded.extend(dialog.datasets)
        entries.extend(dialog.loaded)
        return QDialog.Rejected  # before browse_iris opens a viewer

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(iris_tree))
    monkeypatch.setattr(QtIRISImporter, "exec", load)
    browse_iris(SimpleNamespace(application=None), None)
    assert len(loaded) == 4  # the slit-jaw image, the stacks of two raster windows, and the AIA cutout
    # the quicklook's slit-jaw image and the stack of each window, which has a λ–time panel, or the Image viewer's
    # slit-jaw image: no viewer has asked
    counted = [data.label for data in loaded if data.get_component(data.main_components[0])._counts is not None]
    assert counted == [name.format("2025-03-28 22:56") for name in shown]
    assert _shown(entries, True, "C II 1336")[0].label.startswith("C II 1336")  # the browser's main window first


def test_browse_iris_lets_its_dialog_go(app, qtbot, monkeypatch, iris_tree):
    from glue_solar.sources.iris import browse_iris

    def load(dialog):
        scanned(qtbot, dialog)
        _row(dialog, OBS_A[2]).setCheckState(0, Qt.Checked)
        dialog.quicklook.setChecked(False)
        load_selected(qtbot, dialog)
        return QDialog.Accepted

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(iris_tree))
    monkeypatch.setattr(QtIRISImporter, "exec", load)
    browse_iris(app.session, app.data_collection)
    assert len(app.data_collection) == 4
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not app.findChildren(QtIRISImporter)  # the dialog, holding what it loaded, is gone


def test_browse_iris_closed_while_it_scans_lets_its_dialog_go(app, qtbot, monkeypatch, iris_tree):
    from glue_solar.sources.iris import browse_iris
    from glue_solar.sources.loaders import scan

    reading, deleted, read = threading.Event(), threading.Event(), scan._primary_header

    def slow(path):
        reading.set()
        deleted.wait(10)
        return read(path)

    def close(dialog):  # Escape while the scan reads a header
        assert reading.wait(10)
        dialog.reject()
        return QDialog.Rejected

    monkeypatch.setattr(scan, "_primary_header", slow)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args, **kwargs: str(iris_tree))
    monkeypatch.setattr(QtIRISImporter, "exec", close)
    browse_iris(app.session, app.data_collection)
    QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert not app.findChildren(QtIRISImporter)
    deleted.set()  # the scan reports its next file to the deleted dialog, which segfaulted
    qtbot.waitUntil(lambda: not _RUNNING, timeout=60_000)


def test_a_failure_after_the_reads_stays_in_the_dialog(qtbot, iris_tree, capsys):
    def shown(loaded, quicklooks, main):
        raise ValueError("no viewer to show")

    dialog = QtIRISImporter(iris_tree, shown=shown)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    tick(dialog, "SJI_1400")
    load_selected(qtbot, dialog)
    assert dialog.result() == 0
    assert dialog.datasets == []
    assert dialog.status.text() == "Loading failed: no viewer to show"
    assert 'raise ValueError("no viewer to show")' in capsys.readouterr().err  # the traceback of the bug


def test_deconvolved_sji_is_listed_and_loaded_beside_the_plain_one(qtbot, tmp_path, irispy_test_files):
    source = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    plain = tmp_path / "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits"
    deconvolved = tmp_path / "iris_l2_20210905_001833_3620258102_SJI_1400_t000_deconvolved.fits"
    shutil.copy2(source, plain)
    shutil.copy2(source, deconvolved)
    [observation] = scan_directory(tmp_path)
    assert observation.sji == {"SJI_1400": plain, "SJI_1400 (deconvolved)": deconvolved}

    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    dialog.obs_tree.topLevelItem(0).setCheckState(0, Qt.Checked)
    load_selected(qtbot, dialog)
    labels = [data.label for data in dialog.datasets]
    assert labels == ["SJI 1400 2021-09-05 00:18", "SJI 1400 deconvolved 2021-09-05 00:18"]
    assert read_iris_file(str(deconvolved)).label == labels[1]  # File -> Open labels it the same way
    assert read_iris_file(str(plain)).label == labels[0]


def test_sot_cubes_are_listed_by_observation_and_loaded(qtbot, tmp_path, irispy_test_files):
    sot = sorted(path for path in irispy_test_files if path.parent.name == "sot" and path.suffix == ".fits")
    for path in sot:
        shutil.copy2(path, tmp_path / path.name)
    repeat = tmp_path / sot[-1].name.replace("_185006_", "_190000_")  # another SP map of the same quantity
    shutil.copy2(sot[-1], repeat)
    assert {obs.obsid: list(obs.sot) for obs in scan_directory(tmp_path)} == {
        "3603259402": ["G band 4305"],
        "3680100932": ["TF Na I 5896", "6302A B_LOS", f"6302A B_LOS ({repeat.stem})"],  # as irispy's read_raster keys
    }
    assert len(find_observation_files(tmp_path)) == 4

    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    row = _row(dialog, "3680100932")
    entries = [row.child(i).text(0) for i in range(row.childCount())]
    assert entries == ["SOT 6302A B_LOS", f"SOT 6302A B_LOS ({repeat.stem})", "SOT TF Na I 5896"]
    row.setCheckState(0, Qt.Checked)
    load_selected(qtbot, dialog)
    # glue tells the SP maps apart by their file's time
    assert [data.label for data in dialog.datasets] == [
        "SOT 6302A B_LOS 2016-01-08 19:12 scan 18:50:06",
        "SOT 6302A B_LOS 2016-01-08 19:12 scan 19:00:00",
        "SOT TF Na I 5896 2016-01-08 19:12 from 19:04",
    ]
    assert [data.main_components[0].label for data in dialog.datasets] == ["SOT 6302A B_LOS"] * 2 + ["SOT TF Na I 5896"]
    assert dialog.first_image is dialog.datasets[0]


def test_single_entry_observation_is_ticked_on_its_own_row(dialog):
    row = _row(dialog, OBS_B[2])  # SJI only
    assert row.childCount() == 0
    assert row.text(5) == "1 — SJI_2832"
    row.setCheckState(0, Qt.Checked)
    assert [(kind, name) for _, kind, name in dialog.selected()] == [("sji", "SJI_2832")]


def _listed(dialog):
    tree = dialog.obs_tree
    return [row.text(1) for row in map(tree.topLevelItem, range(tree.topLevelItemCount())) if not row.isHidden()]


def _filtered(dialog, qtbot, text):
    """The observations listed once the filter, set to ``text``, has filtered."""
    with qtbot.waitSignal(dialog._filter_timer.timeout):
        dialog.filter.setText(text)
    return _listed(dialog)


def test_filter_lists_the_observations_whose_row_or_entries_hold_the_text(dialog, qtbot):
    assert _filtered(dialog, qtbot, "mg II") == [OBS_A[2]]  # a raster window of OBS_A, in any case
    assert _filtered(dialog, qtbot, "2014-07-08") == [OBS_C[2]]  # OBS_C's start date
    assert _filtered(dialog, qtbot, "sji_") == [OBS_B[2], OBS_A[2]]  # an entry of OBS_A and OBS_B's own row
    assert _filtered(dialog, qtbot, "3s 1.5") == []  # the end of a description and XCEN: never across texts
    assert _filtered(dialog, qtbot, "") == [OBS_C[2], OBS_B[2], OBS_A[2]]


def test_filter_waits_for_a_pause_in_typing(dialog, qtbot):
    dialog.show()
    dialog._filter_timer.setInterval(2000)  # a pause no wait below overruns on a loaded runner
    filters = []
    dialog._filter_timer.timeout.connect(lambda: filters.append(dialog.filter.text()))
    QTest.keyClicks(dialog.filter, "mg")  # a keystroke at a time, faster than the pause
    qtbot.wait(300)  # beyond a coarse timer's 5% (100 ms) slack, so a restart reads longer
    left = dialog._filter_timer.remainingTime()
    QTest.keyClicks(dialog.filter, " II")
    assert dialog._filter_timer.remainingTime() > left  # each keystroke starts the pause over
    QTest.keyClick(dialog.filter, Qt.Key_Return)  # which does nothing more: the filter still waits
    assert (filters, _listed(dialog)) == ([], [OBS_C[2], OBS_B[2], OBS_A[2]])
    qtbot.waitUntil(lambda: bool(filters))
    assert not dialog._filter_timer.isActive()  # and no other filter waits
    assert (filters, _listed(dialog)) == (["mg II"], [OBS_A[2]])
    assert dialog.isVisible()


def test_ticks_the_filter_hides_still_load(dialog, qtbot):
    _row(dialog, OBS_A[2]).setCheckState(0, Qt.Checked)
    _row(dialog, OBS_B[2]).setCheckState(0, Qt.Checked)
    assert _filtered(dialog, qtbot, "2832") == [OBS_B[2]]
    assert len(dialog.selected()) == 5


def test_a_clicked_entry_of_an_observation_the_filter_hides_does_not_load(dialog, qtbot):
    _row(dialog, OBS_A[2]).child(0).setSelected(True)  # Qt leaves out a hidden row itself, not a hidden row's entry
    assert len(dialog.selected()) == 1
    assert _filtered(dialog, qtbot, "2832") == [OBS_B[2]]
    assert dialog.selected() == []


def test_return_in_a_field_loads_nothing(dialog):
    dialog.show()
    QTest.keyClick(dialog.filter, Qt.Key_Return)
    assert dialog.isVisible()
    assert dialog.ok.isEnabled()


def test_return_in_the_list_loads_the_ticks(dialog, qtbot):
    assert dialog.ok.isDefault()  # Return in a field searches or filters instead (above)
    assert all(widget.toolTip() for widget in (dialog.change, dialog.recursive, dialog.add_place, dialog.cancel))
    dialog.show()
    _row(dialog, OBS_B[2]).setCheckState(0, Qt.Checked)
    QTest.keyClick(dialog.obs_tree, Qt.Key_Return)
    qtbot.waitUntil(lambda: not dialog.isVisible() and not _RUNNING, timeout=60_000)
    assert dialog.result() == QDialog.Accepted
    assert [data.main_components[0].label for data in dialog.datasets] == ["SJI 2832"]


def test_filter_survives_a_rescan(dialog, qtbot):
    dialog.filter.setText("2025-03-28")
    dialog.recursive.setChecked(False)
    scanned(qtbot, dialog)
    assert _row(dialog, OBS_A[2]).text(5) == "1 — SJI_1400"  # listed anew
    assert _listed(dialog) == [OBS_A[2]]


def test_recursive_toggle_rescans(dialog, qtbot):
    dialog.recursive.setChecked(False)
    scanned(qtbot, dialog)
    row = _row(dialog, OBS_A[2])
    assert row.childCount() == 0  # only the top-level SJI is left, so it collapses onto the row
    assert row.text(5) == "1 — SJI_1400"


def test_start_and_end_scan_their_window_and_fill_the_next_browser(qtbot, monkeypatch, iris_tree, tmp_path):
    from glue_solar.sources.loaders import scan

    reads, read = [], scan._primary_header
    monkeypatch.setattr(scan, "_primary_header", lambda path: reads.append(scan.strip_pooch(path.name)) or read(path))
    dialog = QtIRISImporter(iris_tree)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    reads.clear()
    dialog.start.setText("2023-02-11")
    dialog.end.setText("2023-02")  # to the end of February
    dialog.end.editingFinished.emit()
    scanned(qtbot, dialog)
    assert _listed(dialog) == [OBS_B[2]]
    # the derived raster file, whose name has no time, and its slit-jaw image
    assert sorted(reads) == [
        "iris_l2_20140910_fexxi_rb_steps.fits.gz",
        f"iris_l2_{'_'.join(OBS_B)}_SJI_2832_t000.fits.gz",
    ]
    dialog.start.editingFinished.emit()  # as the unchanged field loses focus
    assert dialog.ok.isEnabled()  # no rescan
    dialog.start.setText("2023-02-30")
    dialog.start.editingFinished.emit()
    assert dialog.ok.isEnabled()
    assert dialog.status.text().startswith("Start and End take UTC times")

    again = QtIRISImporter()
    qtbot.addWidget(again)
    assert (again.start.text(), again.end.text()) == ("2023-02-11", "2023-02")
    recent = [again.recent.itemText(i) for i in range(again.recent.count())]
    assert recent == [f"2023-02-11 to 2023-02 in {iris_tree}", str(iris_tree)]
    again.recent.activated.emit(1)
    scanned(qtbot, again)
    assert (again.directory.text(), again.start.text(), again.end.text()) == (str(iris_tree), "", "")
    assert _listed(again) == [OBS_C[2], OBS_B[2], OBS_A[2]]
    again.recent.activated.emit(1)
    scanned(qtbot, again)
    assert (again.start.text(), again.end.text()) == ("2023-02-11", "2023-02")
    assert _listed(again) == [OBS_B[2]]
    gone = tmp_path / "gone"
    gone.mkdir()
    again.set_directory(gone)
    scanned(qtbot, again)
    gone.rmdir()  # as a drive is unmounted
    again.recent.activated.emit(0)
    assert again.ok.isEnabled()  # no scan
    assert again.status.text() == f"No such folder: {gone}"


def test_saved_folders_search_their_folder_and_last_until_removed(qtbot, monkeypatch, iris_tree, tmp_path):
    dialog = QtIRISImporter(iris_tree)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    monkeypatch.setattr(QInputDialog, "getText", lambda parent, title, label, text: (f"{text} tree", True))
    dialog.add_place.click()
    dialog.set_directory(tmp_path)
    scanned(qtbot, dialog)

    again = QtIRISImporter()
    qtbot.addWidget(again)
    assert again.places.itemText(0) == f"{iris_tree.name} tree"
    assert again.places.itemData(0, Qt.ToolTipRole) == str(iris_tree)
    again.places.setCurrentIndex(0)  # as picking it does
    again.places.activated.emit(0)
    scanned(qtbot, again)
    assert again.directory.text() == str(iris_tree)
    assert _listed(again) == [OBS_C[2], OBS_B[2], OBS_A[2]]
    again.remove_place.click()
    third = QtIRISImporter()
    qtbot.addWidget(third)
    assert third.places.count() == 0


def _boxes(dialog):
    return dialog.recursive.isChecked(), dialog.stack.isChecked(), dialog.quicklook.isChecked()


def test_tick_boxes_open_as_the_last_browser_left_them(dialog, qtbot, iris_tree):
    assert _boxes(dialog) == (True, True, True)
    dialog.recursive.setChecked(False)
    scanned(qtbot, dialog)
    dialog.stack.setChecked(False)
    dialog.quicklook.setChecked(False)

    again = QtIRISImporter(iris_tree)
    qtbot.addWidget(again)
    scanned(qtbot, again)
    assert _boxes(again) == (False, False, False)
    assert _row(again, OBS_A[2]).text(5) == "1 — SJI_1400"  # its first scan searches the one folder


def test_a_folder_typed_in_the_folder_field_is_searched(dialog, qtbot, iris_tree, tmp_path):
    dialog.show()
    folder = next(iris_tree.glob("*_raster"))  # OBS_A's raster files
    dialog.directory.setText(f"{folder}/ ")
    QTest.keyClick(dialog.directory, Qt.Key_Return)
    assert dialog.isVisible()  # Return searches, never loads
    scanned(qtbot, dialog)
    assert _listed(dialog) == [OBS_A[2]]
    assert [search[0] for search in dialog._recent] == [str(folder), str(iris_tree)]  # one spelling
    dialog.directory.editingFinished.emit()  # as the unchanged field loses focus
    assert dialog.ok.isEnabled()  # no rescan
    dialog.directory.setText(str(tmp_path / "gone"))
    dialog.directory.editingFinished.emit()
    assert dialog.ok.isEnabled()  # no scan
    assert dialog.status.text() == f"No such folder: {tmp_path / 'gone'}"
    assert _listed(dialog) == [OBS_A[2]]


def test_a_message_shows_as_written_and_wraps_under_the_progress_bar(dialog, qtbot, tmp_path):
    dialog.show()
    size, line = dialog.size(), dialog.status.height()
    # Qt fills in the %v and %m of a progress bar's text and cuts it at the bar's ends, and reads <b> in a label as bold
    gone = tmp_path / "100%valid %m <b>" / ("a folder name too long for one line " * 8 + "x" * 300)
    dialog.set_directory(gone)
    assert dialog.status.text() == f"No such folder: {gone}"
    assert dialog.status.textFormat() == Qt.PlainText
    assert dialog.progress.text() == "100%"
    qtbot.waitUntil(lambda: dialog.status.height() >= 2 * line)  # on as many lines as it takes
    assert dialog.size() == size  # the name's last 300 letters, which nothing can wrap, do not widen the browser


def test_double_click_loads_the_entry_alone_but_not_an_observation(dialog, qtbot, monkeypatch):
    dialog.show()
    tree, row = dialog.obs_tree, _row(dialog, OBS_A[2])
    tick(dialog, "Mg II k")

    def double_click(item, box=False):  # Qt's signal for a double-click there; QTest's do not reach it on every platform
        rect = tree.visualItemRect(item)
        if box:  # its tick box, as the style lays it out
            option = QStyleOptionViewItem()
            option.initFrom(tree)
            option.rect, option.features = tree.visualRect(tree.indexFromItem(item)), QStyleOptionViewItem.HasCheckIndicator
            rect = tree.style().subElementRect(QStyle.SE_ItemViewItemCheckIndicator, option, tree)
        point = tree.viewport().mapToGlobal(rect.center())
        monkeypatch.setattr(QCursor, "pos", lambda *args: point)
        tree.itemDoubleClicked.emit(item, 0)

    double_click(row)
    assert dialog.ok.isEnabled()  # nothing loads: Qt's own double-click expands the row
    row.setExpanded(True)
    double_click(row.child(0), box=True)
    assert dialog.ok.isEnabled()  # a double-click on the tick box loads nothing
    assert dialog.cancel.text() != "Stop"
    double_click(row.child(0))
    assert dialog.cancel.text() == "Stop"  # in the background, as Load selected
    scanned(qtbot, dialog)
    assert dialog.result() == QDialog.Accepted
    assert [(kind, name) for _, kind, name, _ in dialog.loaded] == [("sji", "SJI_1400")]


def gated_scan(monkeypatch, widget, method, last):
    """
    The names of the files whose headers the browser's scan reads, with the user's ``widget.method()`` as the header of
    the one whose name ends with ``last`` is read.
    """
    from glue_solar.sources.loaders import scan

    reads, read = [], scan._primary_header

    def gated(path):
        reads.append(path.name)
        if path.name.endswith(last):
            from_the_worker(widget, method)
        return read(path)

    monkeypatch.setattr(scan, "_primary_header", gated)
    return reads


def test_stop_lists_what_the_scan_found_so_far(qtbot, monkeypatch, iris_tree):
    dialog = QtIRISImporter()
    qtbot.addWidget(dialog)
    reads = gated_scan(monkeypatch, dialog.cancel, "click", "_SJI_1400_t000.fits.gz")  # OBS_A's, before its rasters
    dialog.set_directory(iris_tree)
    assert dialog.cancel.text() == "Stop"
    assert not dialog.change.isEnabled()
    scanned(qtbot, dialog)
    assert reads[-1].endswith("_SJI_1400_t000.fits.gz")  # no header is read after it
    tree = dialog.obs_tree
    assert [tree.topLevelItem(i).text(1) for i in range(tree.topLevelItemCount())] == [OBS_C[2], OBS_B[2], OBS_A[2]]
    assert _row(dialog, OBS_A[2]).text(5) == "2"  # its slit-jaw image and AIA cutout, not its rasters
    assert dialog.progress.value() == 100 * 5 // 9  # 5 of the folder's 9 files were read
    assert dialog.status.text().startswith("Scan stopped at 55% of the files")
    assert dialog.cancel.text() == "Cancel"


def test_stop_once_every_header_is_read_lists_the_whole_folder(qtbot, monkeypatch, iris_tree):
    from glue_solar.sources.loaders import scan

    dialog = QtIRISImporter()
    qtbot.addWidget(dialog)
    describe = scan._obsid_description

    def stop_then_describe(obsid):  # OBS_C's archive has no header to describe it, so after the last one is read
        from_the_worker(dialog.cancel, "click")
        return describe(obsid)

    monkeypatch.setattr(scan, "_obsid_description", stop_then_describe)
    dialog.set_directory(iris_tree)
    scanned(qtbot, dialog)
    assert dialog.obs_tree.topLevelItemCount() == 3
    assert dialog.progress.value() == 100
    assert dialog.status.text() == "Skipped 1 raster file(s) that are not Level 2"


def test_closing_the_dialog_drops_the_scan(qtbot, monkeypatch, iris_tree):
    dialog = QtIRISImporter()
    qtbot.addWidget(dialog)
    reads = gated_scan(monkeypatch, dialog, "reject", "_SJI_2832_t000.fits.gz")
    dialog.set_directory(iris_tree)
    qtbot.waitUntil(lambda: not _RUNNING, timeout=60_000)
    assert reads[-1].endswith("_SJI_2832_t000.fits.gz")
    assert dialog.result() == QDialog.Rejected
    assert dialog.observations == []
    assert dialog.obs_tree.topLevelItemCount() == 0


def test_extract_archive_then_lists_its_windows(qtbot, iris_tree, tmp_path):
    tree = tmp_path / "copy"
    shutil.copytree(iris_tree, tree)  # extraction writes next to the archive; keep the shared fixture pristine
    dlg = QtIRISImporter(tree)
    qtbot.addWidget(dlg)
    scanned(qtbot, dlg)
    row = _row(dlg, OBS_C[2])
    assert row.childCount() == 0
    assert row.text(5).startswith("0 — Extract ")
    row.setCheckState(0, Qt.Checked)
    load_selected(qtbot, dlg)
    assert dlg.result() == 0  # stays open
    assert dlg.datasets == []
    assert (tree / f"{MD5}iris_l2_{'_'.join(OBS_C)}_raster").is_dir()
    row = _row(dlg, OBS_C[2])
    assert [row.child(i).text(0) for i in range(row.childCount())] == [  # archive entry gone once unpacked
        "C II 1336 — 1 raster file(s)",
        "Mg II k 2796 — 1 raster file(s)",
    ]


def test_extract_with_an_invalid_start_frees_the_browser(qtbot, iris_tree, tmp_path):
    tree = tmp_path / "copy"
    shutil.copytree(iris_tree, tree)
    dlg = QtIRISImporter(tree)
    qtbot.addWidget(dlg)
    scanned(qtbot, dlg)
    dlg.start.setText("2023-02-30")
    dlg.start.editingFinished.emit()
    _row(dlg, OBS_C[2]).setCheckState(0, Qt.Checked)
    load_selected(qtbot, dlg)  # unpacked, then listed again once the time is fixed
    assert dlg.status.text().startswith("Start and End take UTC times")


def test_stop_keeps_the_archives_unpacked_in_full(qtbot, iris_tree, tmp_path, monkeypatch):
    tree = tmp_path / "copy"
    shutil.copytree(iris_tree, tree)
    later = tree / f"iris_l2_20140709_000000_{OBS_C[2]}_raster.tar.gz"  # another run of the program
    shutil.copy2(tree / f"{MD5}iris_l2_{'_'.join(OBS_C)}_raster.tar.gz", later)
    dlg = QtIRISImporter(tree)
    qtbot.addWidget(dlg)
    scanned(qtbot, dlg)
    for row in map(dlg.obs_tree.topLevelItem, range(dlg.obs_tree.topLevelItemCount())):
        if row.text(5).startswith("0 — Extract "):
            row.setCheckState(0, Qt.Checked)
    unpacked = []

    def extract(path):
        unpacked.append(extract_archive(path))
        from_the_worker(dlg.cancel, "click")  # Stop, as the first is unpacked

    monkeypatch.setattr("glue_solar.sources.loaders.iris.extract_archive", extract)
    load_selected(qtbot, dlg)
    assert unpacked == [tree / f"{MD5}iris_l2_{'_'.join(OBS_C)}_raster"]
    assert dlg.result() == 0  # stays open, listing what it holds
    assert dlg.status.text() == "Extracted 1 archive(s) — now tick what to load"
    assert [row.text(5) for row in map(dlg.obs_tree.topLevelItem, range(dlg.obs_tree.topLevelItemCount()))
            if row.text(5).startswith("0 — Extract ")] == [f"0 — Extract {later.name} (0 MB, next to the archive)"]


def test_an_archive_cut_short_is_named_and_the_one_unpacked_before_it_listed(qtbot, iris_tree, tmp_path, capsys):
    tree = tmp_path / "copy"
    shutil.copytree(iris_tree, tree)
    whole = tree / f"{MD5}iris_l2_{'_'.join(OBS_C)}_raster.tar.gz"
    cut = tree / f"iris_l2_20140709_000000_{OBS_C[2]}_raster.tar.gz"  # another run of the program
    cut.write_bytes(whole.read_bytes()[: whole.stat().st_size // 2])  # as an interrupted download leaves it
    dlg = QtIRISImporter(tree)
    qtbot.addWidget(dlg)
    scanned(qtbot, dlg)
    for row in map(dlg.obs_tree.topLevelItem, range(dlg.obs_tree.topLevelItemCount())):
        if row.text(5).startswith("0 — Extract "):
            row.setCheckState(0, Qt.Checked)
    load_selected(qtbot, dlg)
    assert dlg.status.text() == (
        f"Extracting {cut.name} failed: Compressed file ended before the end-of-stream marker was reached"
    )
    assert "Traceback" not in capsys.readouterr().err  # which is for a bug
    assert whole.with_suffix("").with_suffix("").is_dir()
    assert [row.text(5) for row in map(dlg.obs_tree.topLevelItem, range(dlg.obs_tree.topLevelItemCount()))
            if row.text(5).startswith("0 — Extract ")] == [f"0 — Extract {cut.name} (0 MB, next to the archive)"]


def test_closing_the_dialog_drops_the_unpacking(dialog, qtbot, monkeypatch):
    _row(dialog, OBS_C[2]).setCheckState(0, Qt.Checked)
    monkeypatch.setattr("glue_solar.sources.loaders.iris.extract_archive", lambda path: from_the_worker(dialog, "reject"))
    dialog.ok.click()
    qtbot.waitUntil(lambda: not _RUNNING, timeout=60_000)
    assert dialog.result() == QDialog.Rejected
    assert dialog.status.text() == ""  # the closed dialog does not list the folder again


def test_browser_and_file_open_read_only_the_primary_header_of_a_gzipped_file(tmp_path):
    d, t, o = OBS_B
    header = fits.PrimaryHDU(np.zeros((100, 100), np.int16)).header
    header.update(TELESCOP="IRIS", INSTRUME="SJI", DATA_LEV=2.0, OBSID=o, STARTOBS=startobs(d, t), TDESC1="SJI_2832")
    path = tmp_path / f"iris_l2_{d}_{t}_{o}_SJI_2832_t000.fits.gz"
    # not even gzip after the header: reading on into the data, as astropy's getheader does, fails
    path.write_bytes(gzip.compress(header.tostring().encode()) + b"not the data")
    [observation] = scan_directory(tmp_path)
    assert observation.sji == {"SJI_2832": path}
    assert is_iris_fits(str(path))


def test_scan_skips_the_hidden_folder_an_archive_is_unpacked_into(tmp_path):
    d, t, o = OBS_B
    header = fits.Header({"TELESCOP": "IRIS", "INSTRUME": "SJI", "OBSID": o, "STARTOBS": startobs(d, t),
                          "TDESC1": "SJI_2832"})
    unpacking = tmp_path / f".iris_l2_{d}_{t}_{o}_SJI-k2v9x0"  # as extract_archive names it
    unpacking.mkdir()
    fits.PrimaryHDU(header=header).writeto(unpacking / f"iris_l2_{d}_{t}_{o}_SJI_2832_t000.fits")
    assert scan_directory(tmp_path) == []


def test_file_open_reads_no_header_from_a_file_that_does_not_start_as_fits(tmp_path):
    # File > Open asks about every file; read on to an END card, a large file of another kind is read whole
    path = tmp_path / "table.csv"
    path.write_text(fits.Header({"TELESCOP": "IRIS", "DATA_LEV": 2.0}).tostring())
    assert not is_iris_fits(str(path))


def test_real_sji_adapter_preserves_mask_units_and_coordinates(irispy_test_files):
    path = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    cube = read_sji(path)
    data = image_data(path)

    science, mask, _time, exposure = data.main_components
    assert data.shape == cube.shape
    assert data.get_component(exposure).units == "s"
    with fits.open(path) as hdul:
        aux = hdul[1]
        np.testing.assert_array_equal(data[exposure][:, 0, 0], aux.data[:, aux.header["EXPTIMES"]])
        pointing = {"PZT x offset": "PZTX", "PZT y offset": "PZTY", "xcenix": "XCENIX", "slit x position": "SLTPX1IX"}
        for key, column in pointing.items():
            # the slit's 0-based pixel, the header's less 1, since LM-SAL/irispy#247
            column = aux.data[:, aux.header[column]] - (column == "SLTPX1IX")
            np.testing.assert_allclose(data.meta[key], column, rtol=0, atol=1e-9)
    assert data.get_component(science).units == str(cube.unit)
    [rate] = data.derived_components
    assert rate.label == f"{science.label} DN / s"
    assert data.get_component(rate).units == "DN / s"
    np.testing.assert_allclose(data[rate], data[science] / data[exposure], rtol=1e-6)
    mask = data.get_component(mask).data
    assert mask.dtype == np.uint8
    np.testing.assert_array_equal(mask, np.isnan(data.get_component(science).data))
    np.testing.assert_array_equal(mask, cube.mask)  # -200 and -199, which irispy masks too

    longitude = next(component for component in data.world_component_ids if component.label == "Helioprojective Longitude")
    expected = cube.axis_world_coords()[0][0, 0, 0].Tx.to_value(u.arcsec)
    assert data.get_component(longitude).units == "arcsec"
    assert data.get_component(longitude).data[0, 0, 0] == pytest.approx(expected)
    assert np.nanmax(np.abs(data.get_component(longitude).data)) < 180 * 3600
    world = data.coords.pixel_to_world_values(0, 0, 0)
    assert data.coords.world_to_pixel_values(*world) == pytest.approx((0, 0, 0), abs=1e-8)


def test_aia_cube_uses_the_same_irispy_adapter(tmp_path, irispy_test_files):
    source = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_SJI_1400_t000.fits")
    path = tmp_path / "aia_l2_20210905_001833_3620258102_171.fits"
    shutil.copy2(source, path)
    with fits.open(path, mode="update") as hdul:
        hdul[0].header["INSTRUME"] = "AIA_3"
        hdul[0].header["OBSID"] = "20210905_001833_3620258102"
        hdul[0].header["TDESC1"] = "171_THIN"
        hdul[0].header["TWAVE1"] = 171

    data = image_data(path)
    assert data.label == "AIA 171 THIN 2021-09-05 00:18"
    assert data.style.preferred_cmap.name == "sdoaia171"
    assert len(data.main_components) == 4  # science, mask and the per-frame Time and Exposure time


def test_labels_name_the_window_and_its_observation_and_results_follow_them(irispy_test_files):
    # '<window> <start>', then 'scan <n>' in an observation of several rasters or 'stack', the components named
    # after the window, and '<label> <result>'
    from glue_solar.regrid import rebin
    from glue_solar.sources.moments import line_moments

    scans = sorted(path for path in irispy_test_files if "3860258481_raster_t000_r" in path.name)[:2]
    other = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits")
    first, second = raster_data(scans, ["Si IV 1403"])
    [stack], [another] = raster_data(scans, ["Si IV 1403"], stack=True), raster_data([other], ["Si IV 1403"])
    assert [data.label for data in (first, second, stack, another)] == [
        "Si IV 1403 2014-03-29 14:09 scan 0",
        "Si IV 1403 2014-03-29 14:09 scan 1",
        "Si IV 1403 2014-03-29 14:09 stack",
        "Si IV 1403 2021-09-05 00:18",  # another observation, apart, of one raster (RASNRPT 1)
    ]
    assert raster_data(scans[:1], ["Si IV 1403"])[0].label == first.label  # one file of several rasters (RASNRPT)
    assert second.label in [data.label for data in read_iris_file(str(scans[1]))]  # as File -> Open labels it
    for data in (first, stack, another):
        assert {"Si IV 1403", "Si IV 1403 mask", "Si IV 1403 DN / s"} <= {cid.label for cid in data.components}
    results = line_moments(first, 1402.77), rebin(first, (2, 1, 1))
    assert [data.label for data in results] == [f"{first.label} moments 1402.77", f"{first.label} rebinned 2x1x1"]
    assert results[1].main_components[0].label == "Si IV 1403"


def test_real_raster_preserves_exact_exposure_times(irispy_test_files):
    path = find_irispy_test_file(irispy_test_files, "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits")
    data = raster_data([path], ["C II 1336"], stack=True)
    cube = read_raster(path, spectral_windows=["C II 1336"])["C II 1336"][0]
    expected_times = cube.time.utc.to_value("datetime64")

    assert len(data) == 1
    assert data[0].label == "C II 1336 2014-03-29 14:09 scan 0"
    assert data[0].shape == (8, 109, 17)
    assert [c.label for c in data[0].world_component_ids] == [
        "Helioprojective Longitude",
        "Helioprojective Latitude",
        "Wavelength",
    ]
    assert data[0].get_component(data[0].main_components[0]).units == "DN_IRIS_FUV"
    assert [data[0].get_component(cid).units for cid in data[0].world_component_ids[:2]] == ["arcsec", "arcsec"]
    np.testing.assert_array_equal(data[0]["Time"][:, 0, 0], expected_times)
    np.testing.assert_array_equal(data[0]["Time"][:, -1, -1], expected_times)
    world = data[0].coords.pixel_to_world_values(0, 0, 0)
    assert data[0].coords.world_to_pixel_values(*world) == pytest.approx((0, 0, 0), abs=1e-8)
    assert len(data[0].main_components) == 4
    np.testing.assert_array_equal(data[0]["Exposure time"][:, 0, 0], cube.meta["exposure time"].to_value(u.s))


def test_real_rasters_stack_without_resampling_and_keep_scan_times(irispy_test_files):
    paths = sorted(path for path in irispy_test_files if "20140329_140938_3860258481_raster_t000_r" in path.name)
    sequence = list(read_raster(paths, spectral_windows=["C II 1336"])["C II 1336"])
    expected_times = [cube.time.utc.to_value("datetime64") for cube in sequence]
    data = raster_data(paths, ["C II 1336"], stack=True)[0]

    science = data.main_components[0]
    mask = data.id[f"{science.label} mask"]
    values = data.get_component(science).data
    times = data["Time"]
    raw_last = np.asarray(sequence[-1].data, dtype=np.float32).copy()
    raw_last[np.isin(raw_last, (-200, -199))] = np.nan
    assert data.shape == (len(paths), 8, 109, 17)
    assert [c.label for c in data.world_component_ids][0] == "Scan"
    assert data.coords.world_axis_units == ("Angstrom", "arcsec", "arcsec", "")
    np.testing.assert_array_equal(values[-1], raw_last)
    assert data.get_component(mask).data.dtype == np.uint8
    np.testing.assert_array_equal(data.get_component(mask).data, np.isnan(values))
    for i, expected in enumerate(expected_times):
        np.testing.assert_array_equal(times[i, :, 0, 0], expected)
        np.testing.assert_array_equal(times[i, :, -1, -1], expected)
    for i, scan in enumerate(sequence):  # each scan's own exposure times, not scan 0's
        exposure = scan.meta["exposure time"].to_value(u.s)
        np.testing.assert_array_equal(data["Exposure time"][i, :, 0, 0], exposure)
        np.testing.assert_allclose(data[f"{science.label} DN / s"][i], values[i] / exposure[:, None, None], rtol=1e-6)
    np.testing.assert_array_equal(
        data.coords.pixel_to_world_values(0, 0, 0, np.arange(len(paths)))[-1], np.arange(len(paths))
    )

    # every scan's pixels in that scan's own coordinates, a tenth of an arcsec apart here, in one call or one scan at a
    # time, and glue's world components too
    pixel = np.meshgrid(np.arange(17), np.arange(109), np.arange(8), np.arange(len(paths)), indexing="ij")
    stacked_world = data.coords.pixel_to_world_values(*pixel)
    for k, cube in enumerate(sequence):
        scan_world = data.coords.pixel_to_world_values(*(p[..., k] for p in pixel[:3]), k)
        wcs = cube.wcs.low_level_wcs  # irispy's own order of the world axes, with the time
        source_world = zip(wcs.pixel_to_world_values(*(p[..., k] for p in pixel[:3])), wcs.world_axis_units)
        source_world = dict(zip(wcs.world_axis_physical_types, source_world))
        for actual, alone, physical_type in zip(stacked_world, scan_world, data.coords.world_axis_physical_types[:3]):
            expected, unit = source_world[physical_type]
            np.testing.assert_allclose(actual[..., k], (expected * u.Unit(unit)).to_value(SHOWN[physical_type]))
            np.testing.assert_array_equal(alone, actual[..., k])
    assert np.ptp(stacked_world[2][0, 0, 0]) > 0.05  # longitude, arcsec
    for i, name in ((1, "Helioprojective Latitude"), (2, "Helioprojective Longitude")):
        np.testing.assert_array_equal(data[name], stacked_world[i].T)
    for actual, expected in zip(data.coords.world_to_pixel_values(*stacked_world), pixel):
        np.testing.assert_allclose(actual, expected, atol=2e-4)  # the slit taken as straight in longitude and latitude


def test_a_place_on_a_raster_with_missing_exposures_is_at_the_step_that_took_it():
    """irispy's data_gap files: 3620104038's r00049 lost its last 9 of 16 exposures, 3860258481's r00066 every one."""
    from irispy.data.test import ROOTDIR

    [partial] = ROOTDIR.glob("data_gap/*_3620104038_raster_*")
    gaps = sorted(ROOTDIR.glob("data_gap/*_3860258481_*"))
    datasets = raster_data([partial])[:1] + raster_data(gaps[:1])[:1] + raster_data(gaps, stack=True)[:1]
    for data, placed in zip(datasets, (7, 0, 1), strict=True):
        pixel = np.meshgrid(*[np.arange(n, dtype=float) for n in data.shape[::-1]], indexing="ij")
        world = data.coords.pixel_to_world_values(*pixel)
        lost = np.isnan(world[1])  # the steps with no pointing, along every wavelength and slit pixel
        assert (~lost).sum() == placed * data.shape[-1] * data.shape[-2]
        np.testing.assert_array_equal(np.isnan(world[2]), lost)
        found = data.coords.world_to_pixel_values(*world)
        for axis, (actual, expected) in enumerate(zip(found, pixel)):
            tied = axis in (1, 2)  # the slit pixel and the step
            np.testing.assert_allclose(actual, np.where(lost & tied, np.nan, expected), atol=2e-3)
    # between two steps is the nearer one's slit; past an edge step's far side, or either end of the slit, none
    [scan] = datasets[:1]
    for step, row, on in ((2.4, 5, True), (-0.4, 5, True), (-0.6, 5, False), (3, -0.4, True), (3, 14.6, False)):
        ends = [np.array(scan.coords.pixel_to_world_values(0, r, s)) for r, s in ((5, 3), (6, 3), (5, 2))]
        wavelength, lat, lon = ends[0] + (row - 5) * (ends[1] - ends[0]) + (step - 3) * (ends[0] - ends[2])
        pixels = scan.coords.world_to_pixel_values(wavelength, lat, lon)
        assert np.isfinite(pixels).tolist() == [True, on, on]
        if on:
            assert pixels[1:] == pytest.approx((row, step), abs=0.05)  # as the steps are not quite even


def test_a_raster_rebinned_along_its_steps_keeps_its_slit_rows():
    """
    irispy's 3824262996, 20 arcsec steps of a slit tilted to them: a pixel of two steps lies half way between their slits,
    27 rows from the row level with it on either. Within a third of a row, as its step is found from parallel slits.
    """
    from irispy.data.test import ROOTDIR

    from glue_solar.regrid import rebin

    [path] = (ROOTDIR / "wavelength_drift").glob("*_3824262996_raster_*")
    for data in (raster_data([path])[0], rebin(raster_data([path])[0], (2, 1, 1))):
        rows, steps = np.meshgrid([0.0, 500.0, data.shape[1] - 1], np.arange(data.shape[0]) * 1.0)
        found = data.coords.world_to_pixel_values(*data.coords.pixel_to_world_values(0, rows, steps))
        np.testing.assert_allclose(found[1], rows, atol=0.35)
        np.testing.assert_allclose(found[2], steps, atol=0.02)


def test_a_file_without_a_window_of_the_first_is_named(stack_paths):
    with fits.open(stack_paths[1], mode="update") as hdulist:
        hdulist[0].header["TDESC5"] = "Other"
    with pytest.raises(ValueError, match=f"Si IV 1403.* not in .*{stack_paths[1].name}"):
        raster_data(stack_paths)


def test_scans_whose_wavelengths_differ_are_refused_as_a_stack_naming_the_first(qtbot, stack_paths):
    """
    3860258481's three scans, the second's Si IV 1403 a third of a sample redder, are not stacked, as irispy combines
    no scans of different grids, and the browser says how to load them; they load scan by scan, and their other windows
    stack.
    """
    with fits.open(stack_paths[1], mode="update") as hdulist:
        hdulist[5].header["CRVAL1"] += hdulist[5].header["CDELT1"] / 3
    why = f"{stack_paths[1].name}, window Si IV 1403: CRVAL1 is .*, expected .*with different detector grids separately"
    with pytest.raises(ValueError, match=why):
        raster_data(stack_paths, ["Si IV 1403"], stack=True)
    assert [data.ndim for data in raster_data(stack_paths, ["Si IV 1403"])] == [3] * 3
    assert raster_data(stack_paths, ["C II 1336"], stack=True)[0].ndim == 4
    dialog = QtIRISImporter(stack_paths[0].parent)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    _row(dialog, "3860258481").setCheckState(0, Qt.Checked)
    load_selected(qtbot, dialog)
    assert dialog.status.text().endswith("Untick 'Stack sequential raster scans' to load each scan by itself.")


class _CountedWCS(BaseWCSWrapper):
    """A WCS that counts how often its world axis units and physical types are read, and its conversions to world."""

    def __init__(self, wcs):
        super().__init__(wcs)
        self.reads = 0
        self.conversions = 0

    @property
    def world_axis_units(self):
        self.reads += 1
        return self._wcs.world_axis_units

    @property
    def world_axis_physical_types(self):
        self.reads += 1
        return self._wcs.world_axis_physical_types

    def pixel_to_world_values(self, *pixel_arrays):
        self.conversions += 1
        return self._wcs.pixel_to_world_values(*pixel_arrays)

    def world_to_pixel_values(self, *world_arrays):
        return self._wcs.world_to_pixel_values(*world_arrays)


def test_arcsec_coordinates_read_the_axes_once(irispy_test_files):
    obs = "iris_l2_20210905_001833_3620258102_{}.fits"
    raster = raster_data([find_irispy_test_file(irispy_test_files, obs.format("raster_t000_r00000"))], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, obs.format("SJI_1400_t000")))
    for data in (*raster, sji):
        raw = _CountedWCS(data.coords._wcs)
        wcs = type(data.coords)(raw)
        units, kinds = raw._wcs.world_axis_units, raw._wcs.world_axis_physical_types
        arrays = [np.array([-0.5, 1.5, n - 1.5]) for n in data.shape[::-1]]
        missing = [np.array([np.nan, 1.5])] * raw.pixel_n_dim  # gWCS cannot take NaN back to pixels
        for pixel in (missing, arrays, [1] * raw.pixel_n_dim, [np.float64(2.5)] * raw.pixel_n_dim):
            world = wcs.pixel_to_world_values(*pixel)
            # the values of a Quantity conversion, bit for bit
            for value, expected, unit, kind in zip(world, raw.pixel_to_world_values(*pixel), units, kinds):
                if kind in SHOWN:
                    if kind.endswith(".lon"):
                        circle = (360 * u.deg).to_value(unit)
                        expected = (np.asarray(expected) + circle / 2) % circle - circle / 2
                    expected = (np.asarray(expected) * u.Unit(unit)).to_value(SHOWN[kind])
                assert type(value) is type(expected)
                assert np.asarray(value).tobytes() == np.asarray(expected).tobytes()
            if pixel is not missing:
                # and back, also as a single-precision world position
                for where in (world, [np.asarray(value, dtype=np.float32) for value in world]):
                    native = [
                        value if kind not in SHOWN else (np.asarray(value) * SHOWN[kind]).to_value(unit)
                        for value, unit, kind in zip(where, units, kinds)
                    ]
                    for value, expected in zip(wcs.world_to_pixel_values(*where), raw.world_to_pixel_values(*native)):
                        assert np.asarray(value).tobytes() == np.asarray(expected).tobytes()
        # WCSAxes converts through these dozens of times per draw: the axes are read once, not per call
        assert raw.reads == 2


def _same(shown, wrapped):
    """Whether two high-level world objects are the same position, time or quantity."""
    if hasattr(shown, "Tx"):
        return u.allclose(shown.Tx, wrapped.Tx, rtol=0, atol=1e-9 * u.arcsec) and u.allclose(
            shown.Ty, wrapped.Ty, rtol=0, atol=1e-9 * u.arcsec
        )
    if hasattr(shown, "jd"):
        return abs((shown - wrapped).to_value(u.s)) < 1e-6
    return u.allclose(shown, wrapped, rtol=1e-15)


def test_high_level_objects_agree_with_the_values(irispy_test_files):
    # glue's WCS link builds SkyCoords and SpectralCoords from the values: they said degrees and meters while the
    # values were arcsec and Angstrom, which raised (latitude past 90 deg) or gave positions 3600 times too far out
    obs = "iris_l2_20210905_001833_3620258102_{}.fits"
    [raster] = raster_data([find_irispy_test_file(irispy_test_files, obs.format("raster_t000_r00000"))], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, obs.format("SJI_1400_t000")))
    scans = sorted(str(p) for p in irispy_test_files if "3860258481_raster" in p.name)
    [stack] = raster_data(scans, ["C II 1336"], stack=True)
    for data in (raster, sji, stack):
        pixel = [n / 2 + 0.25 for n in data.shape[::-1]]
        shown, wrapped = HighLevelWCSWrapper(data.coords), HighLevelWCSWrapper(data.coords._wcs)
        objects = shown.pixel_to_world(*pixel)
        assert all(map(_same, objects, wrapped.pixel_to_world(*pixel)))
        np.testing.assert_allclose(shown.world_to_pixel(*objects), wrapped.world_to_pixel(*objects), rtol=0, atol=1e-9)
        values = map(Masked, data.coords.pixel_to_world_values(*pixel))  # astropy takes masked low-level values too
        assert all(map(_same, values_to_high_level_objects(*values, low_level_wcs=data.coords), objects))


def test_arcsec_coordinates_reuse_identical_conversions(irispy_test_files):
    from glue_solar.sources.loaders.iris import _MEMO_ENTRIES, _MEMO_SAMPLES

    obs = "iris_l2_20210905_001833_3620258102_{}.fits"
    raster = raster_data([find_irispy_test_file(irispy_test_files, obs.format("raster_t000_r00000"))], ["Si IV 1403"])
    sji = image_data(find_irispy_test_file(irispy_test_files, obs.format("SJI_1400_t000")))
    for data in (*raster, sji):
        raw = _CountedWCS(data.coords._wcs)
        wcs, fresh = type(data.coords)(raw), type(data.coords)(raw)
        pixel = [np.array([-0.5, 1.5, n - 1.5]) for n in data.shape[::-1]]
        for inputs in (pixel, [np.float64(2.5)] * raw.pixel_n_dim):
            first = wcs.pixel_to_world_values(*inputs)
            conversions = raw.conversions
            again = wcs.pixel_to_world_values(*copy.deepcopy(inputs))  # the same inputs in other objects
            assert raw.conversions == conversions  # reused
            # bit for bit what the wrapped WCS gives, of the same types
            for value, expected in zip(again, fresh.pixel_to_world_values(*inputs)):
                assert type(value) is type(expected)
                assert np.asarray(value).tobytes() == np.asarray(expected).tobytes()
            # each caller has its own arrays: changing them changes nothing kept
            for value in (*first, *again):
                if isinstance(value, np.ndarray):
                    value[...] = 0
            for value, expected in zip(wcs.pixel_to_world_values(*inputs), fresh.pixel_to_world_values(*inputs)):
                assert np.asarray(value).tobytes() == np.asarray(expected).tobytes()
        # another type, dtype, shape or value is converted again
        conversions = raw.conversions
        wcs.pixel_to_world_values(*[np.asarray(2.5)] * raw.pixel_n_dim)  # a 0-d array, not a scalar
        for change in (lambda p: p.astype(np.float32), lambda p: p[:2], lambda p: np.nextafter(p, 0)):
            wcs.pixel_to_world_values(*map(change, pixel))
        assert raw.conversions == conversions + 4
        # at most the _MEMO_ENTRIES inputs used last are kept, and none larger than _MEMO_SAMPLES samples
        scalars = [np.float64(2.5)] * raw.pixel_n_dim
        for shift in range(1, 2 * _MEMO_ENTRIES + 1):
            wcs.pixel_to_world_values(*[p + shift for p in pixel])
            conversions = raw.conversions
            wcs.pixel_to_world_values(*scalars)  # used after each new input, as by an unchanged panel's redraw
            assert raw.conversions == conversions
        assert len(wcs._memo) == _MEMO_ENTRIES
        conversions = raw.conversions
        wcs.pixel_to_world_values(*[p + 2 * _MEMO_ENTRIES for p in pixel])  # the latest is kept
        wcs.pixel_to_world_values(*pixel)  # the first is not
        large = [np.zeros(_MEMO_SAMPLES + 1)] * raw.pixel_n_dim
        side = int(_MEMO_SAMPLES**0.5) + 1  # small inputs that broadcast to more samples
        spread = [np.zeros((side, 1)), np.zeros((1, side)), *[np.zeros((1, 1))] * (raw.pixel_n_dim - 2)]
        for inputs in (large, large, spread, spread):
            wcs.pixel_to_world_values(*inputs)
        assert raw.conversions == conversions + 5


_THREADS = """
import os, sys, threading, traceback
import numpy as np
from astropy.io import fits
from astropy.wcs import WCS
from glue_solar.sources.loaders import iris

table = np.moveaxis(np.indices((2, 2)) * 6.0, 0, -1)[None]  # a FITS -TAB lookup table, as an SST cube's coordinates
table = fits.BinTableHDU.from_columns([fits.Column("C", "8D", dim="(2,2,2)", array=table)], name="T")
header = fits.Header({"WCSAXES": 2})
for i, kind in enumerate(("HPLN-TAB", "HPLT-TAB"), 1):
    header.update({f"CTYPE{i}": kind, f"CUNIT{i}": "arcsec", f"CRPIX{i}": 1, f"CRVAL{i}": 1, f"CDELT{i}": 1 / 19})
    header.update({f"PS{i}_0": "T", f"PS{i}_1": "C", f"PV{i}_3": i})
wcs = WCS(header, fits.HDUList([fits.PrimaryHDU(), table]))
wcs.pixel_shape = 20, 20
wcs = iris._GlueWCS(wcs)
pixels = [np.arange(1000.0) % n for n in wcs.pixel_shape]
done = threading.Event()

def pixels_of(i):  # more inputs than the wrapper keeps, so each conversion reaches wcslib
    return [p + i % 300 * 1e-3 for p in pixels]

def convert():
    try:
        i = 0
        while not done.is_set():
            wcs.pixel_to_world_values(*pixels_of(i))
            wcs.axis_correlation_matrix
            i += 1
    except Exception:  # wcslib errors from a race are as much a failure as a crash
        traceback.print_exc()
        os._exit(1)

thread = threading.Thread(target=convert)
thread.start()
for i in range(10_000):
    wcs.pixel_to_world_values(*pixels_of(i))
done.set()
thread.join()

# then threads that reuse and evict the wrapper's kept conversions at once, with room for 2 of 4 inputs
iris._MEMO_ENTRIES = 2
wcs._memo.clear()
sys.setswitchinterval(1e-6)

def reuse(seed):
    try:
        for i in np.random.default_rng(seed).integers(0, 4, 5000):
            wcs.pixel_to_world_values(*[p[:2] + i for p in pixels])
    except Exception:
        traceback.print_exc()
        os._exit(1)

threads = [threading.Thread(target=reuse, args=(seed,)) for seed in range(4)]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
"""


def test_wcslib_coordinates_are_thread_safe():
    # wcslib crashes when two threads use one of its -TAB WCSs (astropy/astropy#19174), so run it apart
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}
    result = subprocess.run([sys.executable, "-c", _THREADS], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr[-2000:]


def test_negative_step_raster_fill_follows_the_flipped_data(tmp_path, irispy_test_files):
    # The fill must follow irispy's flip of STEPS_AV < -0.01 rasters and cover -199
    source = find_irispy_test_file(irispy_test_files, "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits")
    path = tmp_path / source.name
    shutil.copy2(source, path)
    with fits.open(path, mode="update") as hdul:
        hdul[0].header["STEPS_AV"] = -1.0
        window = [hdul[0].header[f"TDESC{i}"] for i in range(1, hdul[0].header["NWIN"] + 1)].index("Si IV 1403") + 1
        first = hdul[window].data[0]
        first[tuple(np.argwhere(first != -200)[0])] = -199  # the fixtures hold no -199
    with fits.open(path) as hdul:
        fill = np.flip(np.isin(hdul[window].data, (-200, -199)), axis=0)
    scan = raster_data([path], ["Si IV 1403"])[0]
    np.testing.assert_array_equal(np.isnan(scan[scan.main_components[0]]), fill)
    np.testing.assert_array_equal(scan[f"{scan.main_components[0].label} mask"], fill)
    later = later_scan(path, tmp_path / path.name.replace("r00000", "r00001"), 86400)
    stack = raster_data([path, later], ["Si IV 1403"], stack=True)[0]
    for values in stack[stack.main_components[0]]:
        np.testing.assert_array_equal(np.isnan(values), fill)


def test_raster_of_several_exposures_per_position_warns_once(qtbot, tmp_path, irispy_test_files):
    # NEXP_PRP > 1 repeats each raster position along the steps, which world to pixel cannot tell apart
    source = find_irispy_test_file(irispy_test_files, "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits")
    path = tmp_path / source.name
    shutil.copy2(source, path)
    with fits.open(path, mode="update") as hdul:
        hdul[0].header["NEXP_PRP"] = 2
    sji = find_irispy_test_file(irispy_test_files, "iris_l2_20230408_110821_3880012095_SJI_1400_t000.fits")
    shutil.copy2(sji, tmp_path / sji.name)
    with fits.open(tmp_path / sji.name, mode="update") as hdul:
        hdul[0].header["NEXP_PRP"] = 2  # a slit-jaw image of a 16-position raster, as 4000005156 SJI 2796: not a raster
    expected = "3860258481-2014-03-29T14:09:38 takes 2 exposures at each raster position"
    with pytest.warns(UserWarning, match=expected) as record:
        assert len(raster_data([path])) == 9  # once for all its windows
    assert len(record) == 1
    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    for obsid in ("3860258481", "3880012095"):
        _row(dialog, obsid).setCheckState(0, Qt.Checked)
    with pytest.warns(UserWarning, match=expected) as record:  # and from the browser, on the GUI thread
        load_selected(qtbot, dialog)
    assert len(dialog.datasets) == 10
    assert len(record) == 1
    # A sit-and-stare raster's one position takes every exposure (NRASTERP 1, NEXP_PRP 1872): no warning, which the
    # suite would raise
    sit_and_stare = "iris_l2_20210905_001833_3620258102_raster_t000_r00000.fits"
    raster_data([find_irispy_test_file(irispy_test_files, sit_and_stare)])


def test_duplicate_real_raster_is_listed_and_loaded_once(qtbot, tmp_path, irispy_test_files):
    source = find_irispy_test_file(irispy_test_files, "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits")
    for directory in (tmp_path / "download", tmp_path / "extracted"):
        directory.mkdir()
        shutil.copy2(source, directory / source.name)
    # and its gzipped copy, which listed as a second scan
    (tmp_path / "download" / f"{source.name}.gz").write_bytes(gzip.compress(source.read_bytes(), 1))

    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    row = dialog.obs_tree.topLevelItem(0)
    assert row.text(5) == "1"
    assert all("1 raster file(s)" in row.child(i).text(0) for i in range(row.childCount()))
    row.child(0).setCheckState(0, Qt.Checked)
    dialog.stack.setChecked(True)
    load_selected(qtbot, dialog)
    assert len(dialog.datasets) == 1
    plain, gzipped = (tmp_path / "download" / f"{source.name}{end}" for end in ("", ".gz"))
    assert dialog.observations[0].rasters == [plain]
    # a plain file cut short, as by a gunzip that was stopped, leaves its gzipped copy
    (cut := tmp_path / "cut").mkdir()  # not the file loaded, as Windows refuses to write to one in use
    (cut / plain.name).write_bytes(plain.read_bytes()[:-5000])
    kept = shutil.copy2(gzipped, cut / gzipped.name)
    [observation] = scan_directory(cut)
    assert observation.rasters == [kept]


def test_reader_failure_stays_in_dialog(qtbot, tmp_path):
    name, band = "iris_l2_20240101_000000_1234567890_SJI_1400_t000.fits", "SJI_1400"
    fits.PrimaryHDU(
        header=fits.Header(
            {
                "TELESCOP": "IRIS",
                "INSTRUME": "SJI",
                "OBSID": "1234567890",
                "STARTOBS": "2024-01-01T00:00:00",
                "TDESC1": band,
                "TWAVE1": 1400,
            }
        )
    ).writeto(tmp_path / name)

    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    dialog.obs_tree.topLevelItem(0).setCheckState(0, Qt.Checked)
    load_selected(qtbot, dialog)

    assert dialog.result() == 0
    assert dialog.datasets == []
    assert dialog.status.text().startswith(f"Loading {band} from {name} failed:")
    assert dialog.cancel.text() == "Cancel"  # and Load selected is back


@pytest.mark.parametrize("suffix", ["", ".gz"], ids=["plain", "gzipped"])
@pytest.mark.parametrize("keep", [lambda n: n // 2, lambda n: n - 5000], ids=["headers", "data"])
def test_raster_load_failure_names_the_file_that_fails(qtbot, tmp_path, irispy_test_files, keep, suffix):
    scans = sorted(path for path in irispy_test_files if "3860258481_raster_t000_r0000" in path.name)[:2]
    if suffix:  # alone, stored as int16, which the loader opens in memory itself
        int16_raster_copy(scans[1], tmp_path / f"{scans[1].name}{suffix}")
    else:
        for scan in scans:
            shutil.copy2(scan, tmp_path / scan.name)
    truncated = tmp_path / f"{scans[1].name}{suffix}"
    data = truncated.read_bytes()
    truncated.write_bytes(data[: keep(len(data))])  # as an interrupted download leaves it

    dialog = QtIRISImporter(tmp_path)
    qtbot.addWidget(dialog)
    scanned(qtbot, dialog)
    _row(dialog, "3860258481").child(0).setCheckState(0, Qt.Checked)
    load_selected(qtbot, dialog)

    assert dialog.result() == 0
    window = dialog.observations[0].windows[0]
    assert dialog.status.text().startswith(f"Loading {window} from {truncated.name} failed:")


# astropy's, of the same
@pytest.mark.filterwarnings("ignore:File may have been truncated", "ignore:Error validating header")
@pytest.mark.parametrize("part", [0.25, 0.5, 0.75, 0.99])
def test_a_stack_s_file_cut_short_is_named_and_said_so(stack_paths, part):
    # by the browser: 'Loading Mg II k 2796 from …r00001.fits failed: list index out of range'
    data = stack_paths[1].read_bytes()
    stack_paths[1].write_bytes(data[: int(part * len(data))])
    with pytest.raises(EOFError, match=f"{stack_paths[1].name} (is cut short|has an incomplete FITS header or data)"):
        raster_data(stack_paths, ["Mg II k 2796"], stack=True)


@pytest.mark.remote_data
def test_negative_step_raster_keeps_irispys_orientation(app, tmp_path, irispy_data):
    # a STEPS_AV < 0 raster keeps irispy's orientation, unflipped, and longitude grows with step
    from glue_qt.viewers.image import ImageViewer

    [path] = irispy_data("iris_l2_20250328_225628_3400109360_cutout_raster.tar.gz")
    [scan] = raster_data([path], ["Mg II k 2796"])
    later = later_scan(path, tmp_path / "iris_l2_20250328_225628_3400109360_raster_t000_r00001.fits", 86400)
    [stack] = raster_data([path, later], ["Mg II k 2796"], stack=True)
    assert scan.meta["STEPS_AV"] < -0.01
    row = scan.shape[1] // 2

    longitude = scan[scan.id["Helioprojective Longitude"]][:, row, 0]
    with fits.open(path) as hdul:  # the per-step FOV center, stored in acquisition order
        aux = hdul[hdul[0].header["NWIN"] + 1]
        np.testing.assert_allclose(longitude, aux.data[::-1, aux.header["XCENIX"]], atol=0.01)
    assert longitude[[0, 63]] == pytest.approx([-970.73, -907.89], abs=0.01)
    assert (np.diff(longitude) > 0).all()
    for i in range(2):  # every scan of the stack keeps scan 0's orientation
        np.testing.assert_array_equal(stack[stack.id["Helioprojective Longitude"]][i, :, row, 0], longitude)
    times = scan["Time"][:, 0, 0]
    assert (np.diff(times) < np.timedelta64(0, "s")).all()  # acquired from the last step to the first
    assert np.datetime_as_string(times[[0, 63]], unit="s").tolist() == ["2025-03-28T23:06:15", "2025-03-28T22:56:32"]

    app.data_collection.append(scan)
    viewer = app.new_data_viewer(ImageViewer, data=scan)
    viewer.state.x_att, viewer.state.y_att = scan.pixel_component_ids[0], scan.pixel_component_ids[1]
    assert viewer.state.x_min < viewer.state.x_max  # unflipped: step, and so longitude, grows to the right
    viewer.figure.canvas.draw()  # WCSAxes only formats positions once drawn
    assert f'{longitude[0]:.2f}"' in viewer.axes.format_coord(0, row)
    assert f'{longitude[63]:.2f}"' in viewer.axes.format_coord(63, row)


def test_raster_rows_show_their_detector_and_wavelength_range(qtbot, monkeypatch, tmp_path, irispy_test_files):
    from glue_solar.sources.loaders import scan

    shutil.copy(find_irispy_test_file(irispy_test_files, "iris_l2_20140329_140938_3860258481_raster_t000_r00000.fits"),
                tmp_path)
    reads = []
    read = scan._primary_header
    monkeypatch.setattr(scan, "_primary_header", lambda path: reads.append(path) or read(path))
    dlg = QtIRISImporter(tmp_path)
    qtbot.addWidget(dlg)
    scanned(qtbot, dlg)
    top = dlg.obs_tree.topLevelItem(0)
    tips = {top.child(i).text(0).split(" — ")[0]: top.child(i).toolTip(0) for i in range(top.childCount())}
    assert tips["C II 1336"] == "FUV1, 1332.7–1337.2 Å"
    assert tips["Mg II k 2796"] == "NUV, 2790.5–2806.6 Å"
    assert len(reads) == 1  # from the header the scan reads anyway
