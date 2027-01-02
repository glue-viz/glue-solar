"""
The entry point of the macOS app: glue's own ``glue`` command, on PyQt6.
"""

import os
import runpy
import sys
from multiprocessing import freeze_support

if __name__ == "__main__":
    freeze_support()  # a process that multiprocessing starts runs its task, not glue
    os.environ["QT_API"] = "pyqt6"  # before anything imports qtpy
    os.environ.pop("MPLCONFIGDIR", None)  # PyInstaller's temp dir, which rebuilds the font cache at every launch
    # the bundled ffmpeg, which matplotlib saves MP4 movies with, first: the Finder gives the app no shell PATH
    os.environ["PATH"] = os.pathsep.join([os.path.join(sys._MEIPASS, "bin"), os.environ.get("PATH", os.defpath)])
    # the bundled certificates: this Python looks for its own in the environment that built the app, so that downloads
    # with urllib or aiohttp, as sunpy's, would fail on any other Mac
    os.environ.setdefault("SSL_CERT_FILE", os.path.join(sys._MEIPASS, "certifi", "cacert.pem"))
    if "GLUE_SOLAR_APP_CHECK" in os.environ:  # a script that checks the app, smoke.py; glue's own -x fails
        runpy.run_path(os.environ["GLUE_SOLAR_APP_CHECK"], run_name="__main__")
    else:
        from glue_qt.main import main

        sys.exit(main(sys.argv))
