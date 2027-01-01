"""'Save frames or movie…' on an Image viewer: each frame the image at its index, and how a save ends."""

import os
import subprocess
import time

import numpy as np
import pytest
from glue.core.data import Data
from glue.viewers.image.frb_artist import FRBArtist
from glue_qt.viewers.image import ImageViewer
from matplotlib import animation, rcParams
from matplotlib.image import imread
from PIL import Image
from qtpy import QtWidgets
from qtpy.QtCore import QTimer
from qtpy.QtGui import QCloseEvent

import glue_solar
from glue_solar.conftest import find_irispy_test_file
from glue_solar.quicklook import Coordinator, QuicklookImageViewer, add_result, coordinator, quicklook
from glue_solar.sources.loaders.iris import image_data
from glue_solar.tests.helpers import resized
from glue_solar.tests.test_lazy import SJI
from glue_solar.tests.test_quicklook import (
    bare_app_for,
    lead,
    refusals,
    saved,
    sit_and_stare,
    type_in_dialog,
    utc,
)
from glue_solar.tools import _SAVING


@pytest.fixture
def viewer(app, qtbot, monkeypatch, tmp_path, irispy_test_files):
    """An Image viewer of 3620258102's SJI 1400 at frame 20, shown, saving into ``tmp_path``."""
    sji = image_data(find_irispy_test_file(irispy_test_files, SJI))
    app.data_collection.append(sji)
    viewer = app.new_data_viewer(ImageViewer, data=sji)
    viewer.state.slices = (20, 0, 0)
    app.resize(1200, 800)
    app.show()  # for resizes to reach the canvas
    resized(qtbot, [viewer])
    monkeypatch.setitem(rcParams, "savefig.directory", str(tmp_path))
    return viewer


def save(monkeypatch, viewer, path, typed="0 4", tick=False):
    """
    Save the indices ``typed`` to ``path``, as typed in the dialogs, with every stamp if ``tick``; the entry returns once
    the first is saved.
    """
    type_in_dialog(monkeypatch, typed, tick)
    monkeypatch.setattr(QtWidgets.QFileDialog, "getSaveFileName", lambda *args: (str(path), ""))
    button = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"])
    next(action for action in button.menu().actions() if action.text() == "Save frames or movie…").trigger()


@pytest.mark.parametrize("cls", [ImageViewer, QuicklookImageViewer])
def test_the_entry_is_offered_only_with_a_slider(app, cls):
    # a map is one frame: chosen there, the entry said 'The viewer has no slider.'
    cube, one, still = (Data(label=str(shape), flux=np.ones(shape)) for shape in ((3, 4, 5), (1, 4, 5), (4, 5)))
    app.data_collection.extend([cube, one, still])
    viewer = app.new_data_viewer(cls, data=cube)
    viewer.add_data(one)
    viewer.add_data(still)
    menu = viewer.toolbar.widgetForAction(viewer.toolbar.actions["save"]).menu()
    for data in (cube, one, cube, still):
        viewer.state.reference_data = data
        menu.aboutToShow.emit()  # as it opens
        shown = "Save frames or movie…" in [entry.text() for entry in menu.actions() if entry.isVisible()]
        assert shown == (data is cube)


def test_each_frame_is_the_image_at_its_index_just_after_a_resize(viewer, qtbot, monkeypatch, tmp_path):
    # mpl-scatter-density draws an image's last array for 0.5 s after its canvas is resized: frame 20's here
    viewer.viewer_size = (500, 350)
    QtWidgets.QApplication.processEvents()
    assert [image._pressed for image in viewer.axes.images if isinstance(image, FRBArtist)] == [True]
    save(monkeypatch, viewer, tmp_path / "sji.png")
    qtbot.waitUntil(saved)
    resized(qtbot, [viewer])
    for frame in range(5):
        viewer.state.slices = (frame, 0, 0)
        viewer.figure.savefig(tmp_path / "plot.png")
        np.testing.assert_array_equal(imread(tmp_path / f"sji_{frame:04d}.png"), imread(tmp_path / "plot.png"))


def test_a_resize_ends_the_save(viewer, qtbot, monkeypatch, tmp_path):
    canvas = viewer.figure.canvas
    before, frame = (canvas.width(), canvas.height()), canvas.get_width_height(physical=True)

    def gather(slices):  # glue's Gather Windows, from the main window, while frame 2 is saved
        if slices[0] == 2:
            QTimer.singleShot(0, viewer.session.application.gather_current_tab)

    viewer.state.add_callback("slices", gather)
    save(monkeypatch, viewer, tmp_path / "sji.gif")
    qtbot.waitUntil(saved)
    with Image.open(tmp_path / "sji.gif") as gif:
        assert (gif.n_frames, gif.size) == (2, frame)  # frame 2, being saved, is not
    assert viewer.state.slices == (20, 0, 0)
    # the figure the canvas' new size, not the start's
    assert (canvas.width(), canvas.height()) != before
    shown = np.array([canvas.width(), canvas.height()]) * canvas.device_pixel_ratio
    np.testing.assert_allclose(viewer.figure.bbox.max, shown)


def test_a_save_stops_a_blink(viewer, qtbot, monkeypatch, tmp_path):
    # else the partner's position lay in some of the frames, or ended the save
    tool, state, shown = viewer.toolbar.tools["solar:coordinate"], viewer.state, []
    tool.partner = (state.reference_data, (40, 0, 0), (), ())
    tool._blink.setInterval(1)
    tool.blink(True)
    state.slices = (20, 0, 0)
    savefig = viewer.figure.savefig
    monkeypatch.setattr(
        viewer.figure, "savefig", lambda *a, **k: shown.append(state.slices[0]) or qtbot.wait(5) or savefig(*a, **k)
    )
    save(monkeypatch, viewer, tmp_path / "sji.png")
    qtbot.waitUntil(saved)
    assert shown == [0, 1, 2, 3, 4]
    assert len(list(tmp_path.glob("sji_*.png"))) == 5
    assert not tool._blink.isActive()
    assert state.slices == (20, 0, 0)


def test_cancel_between_frames_keeps_those_saved(viewer, qtbot, monkeypatch, tmp_path):
    save(monkeypatch, viewer, tmp_path / "sji.png")  # frame 0 saved, frame 1 at the next turn of the event loop
    [progress] = viewer.session.application.findChildren(QtWidgets.QProgressDialog)
    progress.cancel()
    qtbot.waitUntil(saved)
    assert [path.name for path in tmp_path.glob("sji_*.png")] == ["sji_0000.png"]
    assert viewer.state.slices == (20, 0, 0)


def test_a_png_has_the_movies_pixels_and_a_rasters_times_on_two_lines(qtbot, monkeypatch, tmp_path, irispy_test_files):
    raster, sji = sit_and_stare(irispy_test_files)
    viewer = quicklook(bare_app_for(qtbot, monkeypatch), [raster, sji])["map"]  # its times those of every exposure
    figure = viewer.figure
    figure.canvas._set_device_pixel_ratio(2)  # a high-resolution screen's
    stamps, savefig = [], figure.savefig

    def record(*args, **kwargs):
        stamps.extend(text.get_text() for text in figure.texts)
        savefig(*args, **kwargs)

    monkeypatch.setattr(figure, "savefig", record)
    save(monkeypatch, viewer, tmp_path / "map.png", "16 16", tick=True)
    qtbot.waitUntil(saved)
    times = raster[raster.id["Time"]][:, 0, 0]
    assert stamps[0] == f"{utc(times.min())[:-1]} –\n{utc(times.max())[:-1]} UTC"
    save(monkeypatch, viewer, tmp_path / "map.gif", "16 16")
    qtbot.waitUntil(saved)
    with Image.open(tmp_path / "map_0016.png") as png, Image.open(tmp_path / "map.gif") as gif:
        assert png.size == gif.size == figure.canvas.get_width_height(physical=True)
    monkeypatch.setitem(rcParams, "savefig.dpi", 50)  # a user's own, as 'Save plot to file' has it
    save(monkeypatch, viewer, tmp_path / "own.png", "16 16")
    qtbot.waitUntil(saved)
    figure.savefig(tmp_path / "plot.png")
    with Image.open(tmp_path / "own_0016.png") as png, Image.open(tmp_path / "plot.png") as plot:
        assert png.size == plot.size != figure.canvas.get_width_height(physical=True)


@pytest.mark.parametrize(("width", "lines"), [(700, 1), (250, 2), (150, 3)])
def test_the_time_is_whole_and_beside_the_scale_bar(viewer, qtbot, monkeypatch, tmp_path, width, lines):
    # beside four slit-jaw images it ran off the frame before 'UTC', under the bar
    viewer.viewer_size = (width, 250)
    viewer.state.show_axes = False  # as a quicklook's panels open
    resized(qtbot, [viewer])
    figure, axes, drawn, savefig = viewer.figure, viewer.axes, [], viewer.figure.savefig

    def record(*args, **kwargs):
        [stamp] = [text for text in figure.texts if "UTC" in text.get_text()]
        ends = [artist.get_window_extent().x0 for artist in (axes.lines[-1], axes.texts[-1])]
        drawn.append((stamp.get_text(), stamp.get_window_extent().x1 <= min(ends)))
        savefig(*args, **kwargs)

    monkeypatch.setattr(figure, "savefig", record)
    save(monkeypatch, viewer, tmp_path / "sji.png", "0 0", tick=True)
    qtbot.waitUntil(saved)
    whole = ("2021-09-05T00:18:47.39 UTC", "2021-09-05\n00:18:47.39 UTC", "2021-09-05\n00:18:47.39\nUTC")
    assert drawn == [(whole[lines - 1], True)]


def test_a_panel_leads_the_time_as_its_frames_are_saved_none_under_anothers_index(
    qtbot, monkeypatch, tmp_path, irispy_test_files
):
    raster, sji = sit_and_stare(irispy_test_files)
    viewers = quicklook(bare_app_for(qtbot, monkeypatch), [raster, sji])
    viewer, shown = viewers["spectrogram"], refusals(monkeypatch)
    lead(viewers["sji"][0])
    # a name about as long as a system takes, but for Windows, which limits its folder's with it
    movie = tmp_path / f"{'raster' * (1 if os.name == 'nt' else 40)}.gif"
    movie.write_bytes(b"saved before")
    movie.chmod(0o600)
    mode = movie.stat().st_mode
    with monkeypatch.context() as patch:
        patch.setattr(Coordinator, "lead", lambda *args: None)  # the time sync puts it back to the image's exposure
        save(monkeypatch, viewer, tmp_path / "raster.png")
        qtbot.waitUntil(saved)
        [text] = shown
        assert "The viewer went back from 1 to 0, where another dataset of its observation puts it." in text
        assert [path.name for path in tmp_path.glob("raster_*.png")] == ["raster_0000.png"]
        for refused, typed in enumerate(("5 7", "0 4"), 2):  # put back at the first frame, and at the second
            save(monkeypatch, viewer, movie, typed)
            qtbot.waitUntil(saved)
            assert (len(shown), list(tmp_path.glob("*.gif")), movie.read_bytes()) == (refused, [movie], b"saved before")
    save(monkeypatch, viewer, tmp_path / "raster.png")
    qtbot.waitUntil(saved)
    save(monkeypatch, viewer, movie)
    assert movie.read_bytes() == b"saved before"  # until the movie is whole
    qtbot.waitUntil(saved)
    with Image.open(movie) as gif:
        assert (gif.n_frames, list(tmp_path.glob("*.gif")), movie.stat().st_mode) == (5, [movie], mode)
    assert (len(list(tmp_path.glob("raster_*.png"))), len(shown)) == (5, 3)


def test_a_result_that_opens_meanwhile_does_not_end_the_save(qtbot, monkeypatch, tmp_path, irispy_test_files):
    # its row makes the panels smaller, and a resize ends a save: 'Line maps' begun before it left 5 frames of 61
    raster, sji = sit_and_stare(irispy_test_files)
    app, shown = bare_app_for(qtbot, monkeypatch), refusals(monkeypatch)
    app.resize(1200, 800)
    app.show()
    viewers = quicklook(app, [raster, sji])
    [viewer] = viewers["sji"]
    resized(qtbot, [viewer])
    size = viewer.parent().size()
    save(monkeypatch, viewer, tmp_path / "sji.png")
    result = app.new_data_viewer(ImageViewer, data=raster)
    add_result(result)
    qtbot.waitUntil(saved)
    assert (len(list(tmp_path.glob("sji_*.png"))), shown) == (5, [])
    qtbot.waitUntil(lambda: viewer.parent().size() != size)  # and is laid out then


def test_a_panel_led_in_time_saves_its_frames_without_the_no_match_veil(qtbot, monkeypatch, tmp_path, irispy_test_files):
    app, (raster, sji) = bare_app_for(qtbot, monkeypatch), sit_and_stare(irispy_test_files)
    viewers = quicklook(app, [raster, sji])  # the raster leads
    [viewer] = viewers["sji"]
    figure, gray = viewer.figure, viewer.toolbar.tools["solar:frame_time"]._gray
    grayed, savefig = [], figure.savefig
    monkeypatch.setattr(figure, "savefig", lambda *args, **kwargs: (grayed.append(gray.get_visible()), savefig(*args)))
    viewers["spectrogram"].state.slices = (0, *viewers["spectrogram"].state.slices[1:])
    qtbot.waitUntil(lambda: not coordinator(app.data_collection)._timer.isActive())
    assert viewer.state.slices[0] == 0  # its match, to which a time sync would put it back
    viewer.state.slices = (3, 0, 0)  # the first frame saved
    assert gray.get_visible()
    monkeypatch.setattr(Coordinator, "lead", lambda *args: None)  # as of a slider that is not of time
    save(monkeypatch, viewer, tmp_path / "sji.png", "3 7")
    qtbot.waitUntil(saved)
    assert grayed == [False] * 5
    assert (gray.get_visible(), viewer.state.slices[0]) == (True, 3)


def test_a_movie_writer_that_cannot_start_ends_the_save(viewer, qtbot, monkeypatch, tmp_path):
    shown = refusals(monkeypatch)
    missing = tmp_path / "ffmpeg"
    monkeypatch.setitem(rcParams, "animation.ffmpeg_path", str(missing))  # an MP4 typed where ffmpeg is not
    save(monkeypatch, viewer, tmp_path / "sji.mp4")
    with pytest.raises(FileNotFoundError) as error:  # the system's own words, which on Windows leave out the file
        subprocess.Popen([str(missing)])
    assert shown == [f"Could not save the frames or movie\n{error.value}"]
    held = viewer.parent(), viewer.options_widget(), viewer.layer_view()
    assert (saved(), viewer.state.slices, *(widget.isEnabled() for widget in held)) == (True, (20, 0, 0), *[True] * 3)
    assert viewer.figure.canvas.manager is not None
    save(monkeypatch, viewer, tmp_path / "sji.png", "0 1")  # not refused
    qtbot.waitUntil(saved)
    assert (len(list(tmp_path.glob("sji_*.png"))), len(shown)) == (2, 1)


def test_a_movie_that_cannot_be_finished_says_why_and_leaves_the_one_there(viewer, qtbot, monkeypatch, tmp_path):
    shown, movie = refusals(monkeypatch), tmp_path / "sji.gif"
    movie.write_bytes(b"saved before")

    def finish(writer):  # on glue-qt's Worker
        with open(writer.outfile, "wb") as file:
            file.write(b"GIF89a")
        raise OSError("No space left on device")

    monkeypatch.setattr(animation.PillowWriter, "finish", finish)
    save(monkeypatch, viewer, movie, "0 1")
    qtbot.waitUntil(saved)
    assert shown == ["Could not save the frames or movie\nNo space left on device"]
    assert (list(tmp_path.iterdir()), movie.read_bytes()) == ([movie], b"saved before")


def test_a_viewer_closed_as_its_first_frame_is_drawn_leaves_the_movie_there(viewer, qtbot, monkeypatch, tmp_path):
    shown, movie = refusals(monkeypatch), tmp_path / "sji.gif"
    movie.write_bytes(b"saved before")
    QTimer.singleShot(0, lambda: viewer.close(warn=False))  # clicked meanwhile
    save(monkeypatch, viewer, movie)
    qtbot.waitUntil(saved)
    assert (shown, list(tmp_path.iterdir()), movie.read_bytes()) == ([], [movie], b"saved before")


def test_the_later_of_two_movies_of_one_name_stays(viewer, qtbot, monkeypatch, tmp_path):
    finish, movie, finished = animation.PillowWriter.finish, tmp_path / "sji.gif", []

    def first_slowly(writer):  # on glue-qt's Worker, as a long GIF
        finished.append(writer)
        time.sleep(1 if len(finished) == 1 else 0)
        finish(writer)

    monkeypatch.setattr(animation.PillowWriter, "finish", first_slowly)
    for typed in ("0 0", "0 1"):
        save(monkeypatch, viewer, movie, typed)
        qtbot.waitUntil(lambda: not _SAVING)
    qtbot.waitUntil(saved)
    with Image.open(movie) as gif:
        assert (len(finished), gif.n_frames) == (2, 2)


@pytest.mark.parametrize("drawn", [True, False])
def test_glue_quits_once_the_movie_is_written(viewer, qtbot, monkeypatch, tmp_path, drawn):
    finish = animation.PillowWriter.finish

    def slowly(writer):  # on glue-qt's Worker, as a long GIF
        time.sleep(0.3)
        finish(writer)

    monkeypatch.setattr(animation.PillowWriter, "finish", slowly)
    save(monkeypatch, viewer, tmp_path / "sji.gif")
    if drawn:
        qtbot.addWidget(other := type(viewer.session.application)())
        glue_solar._close_event(other, QCloseEvent())  # which ends no save of another window's
        qtbot.waitUntil(lambda: not _SAVING)
    glue_solar._close_event(viewer.session.application, QCloseEvent())  # as File → Quit does, but for deleting it
    assert saved()
    with Image.open(tmp_path / "sji.gif") as gif:
        assert gif.n_frames == (5 if drawn else 1)  # the frames drawn by then
