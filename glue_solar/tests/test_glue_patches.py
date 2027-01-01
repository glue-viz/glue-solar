"""glue_patches' probes: one that raises, as on a glue change it did not foresee, installs its patch."""

import inspect
import os
import re
import sys
import weakref

import numpy as np
import pytest
from glue.core import Data
from glue.core.command import ApplySubsetState
from glue.core.link_helpers import LinkSame
from glue.core.roi import RectangularROI
from glue.core.subset import RangeSubsetState, RoiSubsetState
from glue.plugins.tools.path_slicer.path_sliced_data import PathSlicedData
from glue.viewers.image.frb_artist import FRBArtist
from glue_qt.app.application import GlueApplication, GlueLogger
from glue_qt.utils.threading import Worker
from glue_qt.viewers.histogram import HistogramViewer
from glue_qt.viewers.image import ImageViewer
from glue_qt.viewers.profile import ProfileViewer
from glue_qt.viewers.scatter import ScatterViewer
from glue_qt.viewers.table import TableViewer
from qtpy import QtWidgets, sip
from qtpy.QtCore import QThread

import astropy.units as u
from astropy.io import fits
from astropy.wcs import WCS

from glue_solar import glue_patches

PROBES = re.findall(r"^def (needs_\w+)\(", inspect.getsource(glue_patches), re.MULTILINE)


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
    for name in PROBES:
        try:
            getattr(glue_patches, name)()
        except Exception as error:  # noqa: BLE001 - each probe's, named below
            raised[name] = error
    assert not raised


def test_every_probe_finds_its_fault(qapp):
    # by their first answers, as needs_link_restore_workaround finds none once its patch is in
    fixed = [name for name in PROBES if not glue_patches._needs(getattr(glue_patches, name))]
    message = (
        f"no fault found by {', '.join(fixed)}: once a release has the fix, raise the package's floor in pyproject.toml "
        "to it, then cut the probe and what of its patch its entry in WORKAROUNDS.rst, on the plan branch, says can go"
    )
    if fixed and "devdeps" in os.environ.get("TOX_ENV_NAME", ""):
        pytest.skip(message)  # no release has the fix yet
    assert not fixed, message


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


def test_the_slider_patch_reads_a_world_axis_where_glue_qt_reads_an_array_axis(qapp):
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


def test_an_image_has_a_sample_a_pixel_of_the_screen_and_of_a_saved_file_unless_links_place_them(app, tmp_path):
    # glue's have 72 an inch, one to 2.8 pixels of a Retina screen each way; through links each sample costs a transform,
    # and the nine tiles of a VBI mosaic took 6 s a draw
    image, linked = (Data(label=name, values=np.random.random((100, 100))) for name in ("image", "linked"))
    app.data_collection.extend([image, linked])
    app.data_collection.add_link([LinkSame(*pair) for pair in zip(image.pixel_component_ids, linked.pixel_component_ids)])
    y, x = image.pixel_component_ids
    app.data_collection.new_subset_group("region", RoiSubsetState(x, y, RectangularROI(10, 60, 10, 60)))
    viewer = app.new_data_viewer(ImageViewer, data=image)
    viewer.figure.canvas._set_device_pixel_ratio(2)  # a high-resolution screen's
    size = viewer.axes.get_position().size * viewer.figure.get_size_inches()

    def samples():
        """How many the image and each region's mask have along x and y, as last drawn."""
        shapes = [artist.get_array().shape[1::-1] for artist in viewer.axes.images if isinstance(artist, FRBArtist)]
        return [pytest.approx(shape, abs=1) for shape in shapes]

    viewer.figure.canvas.draw()
    assert samples() == [tuple(size * 200)] * 2
    viewer.figure.savefig(tmp_path / "plot.png", dpi=150)
    assert samples() == [tuple(size * 150)] * 2
    viewer.figure.savefig(tmp_path / "plot.pdf", dpi=150)  # whose figure has 72 points an inch
    assert samples() == [tuple(size * 150)] * 2
    viewer.add_data(linked)
    viewer.figure.canvas.draw()
    assert samples() == [tuple(size * 72), tuple(size * 200), tuple(size * 72)]  # its region's mask the last
    viewer.state.layers[-2].visible = False
    viewer.figure.canvas.draw()
    assert samples()[0] == tuple(size * 200)


@pytest.mark.parametrize("kind", [HistogramViewer, ImageViewer, ProfileViewer, ScatterViewer, TableViewer])
def test_a_closed_viewer_is_freed_with_its_removed_data(app, qtbot, kind):
    data = Data(x=np.arange(4.0) if kind is TableViewer else np.arange(16.0).reshape(4, 4))
    app.data_collection.append(data)
    viewer = app.new_data_viewer(kind, data=data)
    qtbot.wait(20)
    freed = [weakref.ref(item) for item in (data, viewer, viewer.state, viewer._view, viewer.options)]
    freed += [weakref.ref(viewer.figure.canvas)] if hasattr(viewer, "figure") else []
    viewer.close(warn=False)
    qtbot.wait(20)
    data.style.color = "#ff0000"  # reaches none of the options Qt deleted
    data.id["x"].label = "renamed"
    app.data_collection.remove(data)
    del data, viewer
    qtbot.waitUntil(lambda: not any(ref() for ref in freed))  # with no collection but glue-solar's own


def test_undo_lets_a_closed_viewer_go(app, qtbot):
    shown, dragged = (Data(x=np.arange(16.0).reshape(4, 4), label=label) for label in ("shown", "dragged"))
    app.data_collection.extend([shown, dragged])
    viewer = app.new_data_viewer(ImageViewer, data=shown)
    viewer.request_add_layer(dragged)
    freed = [weakref.ref(item) for item in (shown, viewer)]
    glue_patches.COLLECT.stop()  # of the viewers of the test before
    viewer.close(warn=False)
    assert not app._actions["undo"].isEnabled()
    assert glue_patches.COLLECT.isActive()  # Python may collect too, whenever
    del shown, viewer
    qtbot.waitUntil(lambda: freed[1]() is None)
    app.data_collection.remove(freed[0]())
    qtbot.waitUntil(lambda: freed[0]() is None)


def test_a_layer_taken_off_before_its_viewer_closes_follows_its_data_no_more(app, qtbot):
    # its options stay with the viewer until Qt deletes both
    shown, taken = (Data(x=np.arange(16.0).reshape(4, 4), label=label) for label in ("shown", "taken"))
    app.data_collection.extend([shown, taken])
    viewer = app.new_data_viewer(ScatterViewer, data=shown)
    viewer.add_data(taken)
    viewer.remove_layer(taken)
    viewer.close(warn=False)
    qtbot.waitUntil(lambda: sip.isdeleted(viewer.options))
    for data in (shown, taken):
        data.style.color, data.style.alpha = "#ff0000", 0.3


@pytest.mark.parametrize("kind", [HistogramViewer, ImageViewer, ProfileViewer, ScatterViewer])
def test_a_region_deleted_lets_its_removed_dataset_go_from_a_viewer_left_open(app, qtbot, kind):
    shown, drawn = (Data(x=np.arange(16.0).reshape(4, 4), label=label) for label in ("shown", "drawn"))
    app.data_collection.extend([shown, drawn])
    viewer = app.new_data_viewer(kind, data=shown)
    region = app.data_collection.new_subset_group("region", drawn.pixel_component_ids[0] > 1)
    viewer.request_add_layer(shown.subsets[0])  # as dragged there, an Undo step
    qtbot.wait(20)
    drawn.subsets[0].to_mask()  # which glue keeps, as once shown
    app.data_collection.remove_subset_group(region)
    glue_patches.COLLECT.stop()  # of the viewers of the test before
    app.data_collection.remove(drawn)
    assert glue_patches.COLLECT.isActive()
    freed = weakref.ref(drawn)
    del drawn, region
    qtbot.waitUntil(lambda: freed() is None)
    if kind is ScatterViewer:
        viewer.state.x_att = shown.pixel_component_ids[0]  # to which the state of the layer gone still listens


@pytest.mark.parametrize(
    ("kind", "limit"), [(HistogramViewer, "hist_x_max"), (ImageViewer, "x_max"), (ProfileViewer, "x_max")]
)
def test_a_layer_taken_off_follows_its_viewer_no_more(app, monkeypatch, kind, limit):
    # without its worker, or an image's its region, it raised at the viewer's next change, until Python freed it
    monkeypatch.setattr(kind, "warn", lambda *args, **kwargs: True)  # glue's 'Add large data set?'
    data = Data(x=np.broadcast_to(np.arange(100.0), (1001, 100, 100)))  # so large that glue-qt computes on a worker
    app.data_collection.append(data)
    viewer = app.new_data_viewer(kind, data=data)
    region = app.data_collection.new_subset_group("region", data.pixel_component_ids[0] > 1)
    removed = viewer.layers[-1]  # and so not freed yet
    app.data_collection.remove_subset_group(region)
    assert removed not in viewer.layers
    setattr(viewer.state, limit, getattr(viewer.state, limit) + 1)


def test_a_region_left_lets_its_removed_dataset_go(app, qtbot):
    # glue keeps the region, which selects nothing on the data left: their links to the one removed went with it
    left, drawn = (Data(x=np.arange(16.0).reshape(4, 4), label=label) for label in ("left", "drawn"))
    collection = app.data_collection
    collection.extend([left, drawn])
    collection.add_link([LinkSame(*pair) for pair in zip(left.pixel_component_ids, drawn.pixel_component_ids)])
    both = collection.new_subset_group("both", drawn.pixel_component_ids[0] > 1)
    own = collection.new_subset_group("own", left.pixel_component_ids[0] > 1)
    assert [subset.to_mask().sum() for subset in left.subsets] == [8, 8]
    freed = weakref.ref(drawn)
    collection.remove(drawn)
    del drawn
    qtbot.waitUntil(lambda: freed() is None)
    assert list(collection.subset_groups) == [both, own]
    assert [subset.to_mask().sum() for subset in left.subsets] == [0, 8]


@pytest.mark.parametrize("link", ["read", "joined"])
def test_a_selection_stays_while_a_dataset_left_reads_the_removed_one(app, qtbot, link):
    # glue's slice along a path of a cube, whose values are the cube's, or rows joined on a key, still has it
    drawn = Data(x=np.arange(60.0).reshape(3, 4, 5), label="drawn")
    if link == "joined":
        drawn = Data(x=np.arange(5), label="drawn")
    app.data_collection.append(drawn)
    if link == "read":
        z, y, x = drawn.pixel_component_ids
        left = PathSlicedData(drawn, x, [0.0, 4.0], y, [0.0, 3.0], label="left")
        app.data_collection.append(left)
    else:
        x, left = drawn.id["x"], Data(x=np.arange(5), label="left")
        app.data_collection.append(left)
        left.join_on_key(drawn, "x", "x")
    group = app.data_collection.new_subset_group(label="region")
    app.session.edit_subset_mode.edit_subset = [group]
    state = RangeSubsetState(2, 4, x)
    app.session.command_stack.do(ApplySubsetState(data_collection=app.data_collection, subset_state=state))
    selected = next(subset for subset in left.subsets if subset.group is group)
    before = selected.to_mask().sum()
    assert before > 0
    app.data_collection.remove(drawn)
    assert selected.to_mask().sum() == before
    assert app._actions["undo"].isEnabled()
    freed = weakref.ref(drawn)
    app.data_collection.remove(left)
    assert not group.subset_state.attributes  # nothing left has it
    del drawn, left, selected, state, x
    if link == "read":
        del y, z
    qtbot.waitUntil(lambda: freed() is None)


def test_undo_after_a_removal_leaves_the_other_datasets_selections(app, qtbot):
    qtbot.addWidget(window := GlueApplication())
    first, second = (Data(x=np.arange(9.0).reshape(3, 3), label=label) for label in ("first", "second"))
    window.data_collection.extend([first, second])
    group = window.data_collection.new_subset_group(label="region")
    window.session.edit_subset_mode.edit_subset = [group]
    for data in (second, first, second):
        state = RangeSubsetState(1, 2, data.pixel_component_ids[0])
        window.session.command_stack.do(ApplySubsetState(data_collection=window.data_collection, subset_state=state))

    def selected():
        return [cid.parent.label for cid in group.subset_state.attributes]

    window.data_collection.remove(first)
    assert selected() == ["second"]
    window.undo()
    assert selected() == []  # not the selection on the removed dataset
    window.undo()
    assert selected() == []
    window.redo()
    assert selected() == ["second"]
