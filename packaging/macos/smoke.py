"""
A check of the built app, which runs it in place of glue with the files of an IRIS observation, and with
``QT_QPA_PLATFORM=offscreen`` to keep it off the screen; from the checkout::

    GLUE_SOLAR_APP_CHECK=packaging/macos/smoke.py "packaging/macos/dist/app/Glue Solar.app/Contents/MacOS/glue-solar" \
        raster.fits sji.fits

It starts glue as ``glue`` does, checks that glue-solar's menu entries are there on PyQt6 and that glue's IPython
terminal starts, that fiasco, the O IV preset's, and the certificates that downloads need are bundled, that sunpy.map
finds its extra dependencies, without which it warns as a session saves or loads, and that matplotlib runs the
bundled ffmpeg and saves a two-frame MP4 through it, loads the files and opens their quicklook as
``glue --startup=iris_quicklook`` does, adds irispy's radiometric calibration of the raster, which needs irispy's
response files, saves and restores the session, which needs asdf's schemas, and prints when the window showed and the
seconds each step took. It exits 1 at the first failure.
"""

import os
import shutil
import ssl
import subprocess
import sys
import tempfile
import time
import traceback

import numpy as np
import qtpy
from glue.main import list_loaded_plugins
from glue_qt.app import GlueApplication
from glue_qt.main import load_data_files, start_glue
from matplotlib import animation
from matplotlib.figure import Figure
from qtpy import QtCore, QtGui

from sunpy.util.sysinfo import find_dependencies


def check(app):
    try:  # an import that fails would leave glue's window open
        from glue_solar.describe import role
        from glue_solar.quicklook import QuicklookImageViewer
        from glue_solar.sources.calibration import radiometric_calibration
        from glue_solar.sources.line_ratio import _has_fiasco

        print(f"window shown at {time.time():.3f}", flush=True)
        entries = {action.text() for action in app.findChildren(QtGui.QAction)}
        assert qtpy.API_NAME == "PyQt6", qtpy.API_NAME
        assert "glue_solar" in list_loaded_plugins(), list_loaded_plugins()
        assert {
            "Browse observations…",
            "Link helioprojective coordinates",
            "Restore last session",
        } <= entries, entries
        assert app.has_terminal()
        assert _has_fiasco()
        certificates = ssl.get_default_verify_paths().cafile  # else the build environment's, on this Mac alone
        assert str(certificates).startswith(sys._MEIPASS), certificates
        assert not find_dependencies(extras=["map"])[0]  # reproject's metadata
        ffmpeg = shutil.which(animation.FFMpegWriter.bin_path())  # as 'Save frames or movie…' offers MP4
        assert str(ffmpeg).startswith(sys._MEIPASS), ffmpeg
        subprocess.run([ffmpeg, "-version"], check=True, capture_output=True)  # with its own libraries
        figure = Figure()
        figure.add_subplot().plot([0, 1])
        with tempfile.TemporaryDirectory() as folder:
            movie = os.path.join(folder, "check.mp4")
            with animation.FFMpegWriter(fps=10).saving(figure, movie, 50) as writer:  # as the tool encodes an MP4
                writer.grab_frame()
                writer.grab_frame()
            assert os.path.getsize(movie) > 0
        began = time.perf_counter()
        app.add_datasets(load_data_files(sys.argv[1:]))
        app.run_startup_action("iris_quicklook")
        app.app.processEvents()
        assert any(isinstance(viewer, QuicklookImageViewer) for tab in app.viewers for viewer in tab)
        print(f"quicklook {time.perf_counter() - began:.2f} s", flush=True)
        began = time.perf_counter()
        raster = next(data for data in app.data_collection if role(data) == "raster")
        assert np.isfinite(raster[radiometric_calibration(raster)]).any()
        print(f"radiometric calibration {time.perf_counter() - began:.2f} s", flush=True)
        began = time.perf_counter()
        with tempfile.TemporaryDirectory() as folder:  # as a .glu opened from the Finder: its WCSs need asdf's schemas
            session = os.path.join(folder, "check.glu")
            GlueApplication.save_session.__wrapped__(app, session)  # raising where Save Session shows a message box
            restored = GlueApplication.restore_session(session, show=False)
            assert len(restored.data_collection) == len(app.data_collection)
        print(f"session {time.perf_counter() - began:.2f} s", flush=True)
    except BaseException:
        traceback.print_exc()
        os._exit(1)
    app.close()  # as glue quits


def start(app, *args, **kwargs):
    QtCore.QTimer.singleShot(0, lambda: check(app))  # once glue shows its window
    return glue_start(app, *args, **kwargs)


if __name__ == "__main__":
    glue_start, GlueApplication.start = GlueApplication.start, start
    start_glue()
