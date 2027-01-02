"""
The observation browser (`QtIRISImporter`): the IRIS, SDO, Hinode and SST files of a folder by observation, and the ticked
ones read on glue-qt's worker thread.
"""

import itertools
import json
import os
import re
import tarfile
import threading
import traceback
from functools import partial
from pathlib import Path

import numpy as np
from glue_qt.utils import load_ui
from glue_qt.utils.threading import Worker
from qtpy import QtGui, QtWidgets
from qtpy.QtCore import QEvent, QSettings, Qt, QTimer, Signal

from glue_solar import describe
from glue_solar.sources.loaders.iris import image_data, raster_windows_data, warn_repeated_positions
from glue_solar.sources.loaders.lazy import RawComponent
from glue_solar.sources.loaders.scan import extract_archive, scan_directory, strip_pooch
from glue_solar.sources.sst import sst_data

__all__ = ["QtIRISImporter"]

UI_MAIN = os.path.join(os.path.dirname(__file__), "browser.ui")
_SETTINGS = ("glue-solar", "glue-solar")
_LAST_DIR = "iris/last_dir"
_RECENT = "iris/recent"  # JSON [[folder, start, end], ...] of the latest searches, newest first
_PLACES = "iris/places"  # JSON [[name, folder], ...] of the saved folders
_OPTIONS = ("recursive", "stack", "quicklook")  # the browser's tick boxes, kept as left under iris/<name>
_RECENT_SEARCHES = 10


def last_directory():
    """The folder the user browsed last time (home directory if never)."""
    return str(QSettings(*_SETTINGS).value(_LAST_DIR, str(Path.home())))


def load_entry(observation, kind, name):
    """The dataset of one entry of the observation browser but a raster window, read with its files' others (`_load`)."""
    if kind == "sst":
        return [sst_data(observation.sst[name])]
    return [image_data(getattr(observation, kind)[name])]  # its sji, sdo or sot


def _load(load, observations, picks, stack, shown, stop, report):
    """
    Read the browser's ticked entries on glue-qt's worker thread until ``stop`` is set, ``report(load, percent)`` after
    each file, and count the color limits of the datasets ``shown(loaded)`` gives, else counted on the GUI thread as
    their first viewers open; returns ``(load, loaded, error)``, ``error`` the text of a reader error, loading nothing.
    """
    windows, rasters, loaded = {}, {}, []  # each observation's ticked raster windows, read together
    for i, kind, name in picks:
        if kind == "raster":
            windows.setdefault(i, []).append(name)
    # one step per file, two per file of a stack (`raster_windows_data`), and one for the color limits
    rasters_of = [len(observations[i].rasters) for i in windows]
    files = sum(2 * n if stack and n > 1 else n for n in rasters_of) + sum(kind != "raster" for _, kind, _ in picks) + 1
    done = itertools.count(1)

    def step():
        report(load, 100 * next(done) // files)

    for i, kind, name in picks:
        if stop.is_set() and (kind != "raster" or i not in rasters):  # another window of a raster read is read in full
            break
        obs = observations[i]
        try:
            if kind == "raster":
                if i not in rasters:
                    rasters[i] = raster_windows_data(obs.rasters, windows[i], stack=stack, stop=stop, step=step)
                if rasters[i] is None:  # stopped between its files
                    break
                datasets = rasters[i][name]
            else:
                datasets = load_entry(obs, kind, name)
                step()
        except Exception as error:  # noqa: BLE001 - third-party reader errors must stay inside the dialog
            named = getattr(error, "_iris_file", f"{len(obs.rasters)} raster files")  # else they failed together
            failing = named if kind == "raster" else getattr(obs, kind)[name].name
            refused = kind == "raster" and stack and isinstance(error, ValueError) and not hasattr(error, "_iris_file")
            untick = " Untick 'Stack sequential raster scans' to load each scan by itself." if refused else ""
            return load, [], f"Loading {name} from {failing} failed: {error}{untick}"
        loaded.append((obs, kind, name, datasets))
    for data in shown(loaded) if shown else ():
        component = data.get_component(data.main_components[0])
        if isinstance(component, RawComponent):
            component._sample()
    step()
    return load, loaded, None


def _extract(load, archives, stop, report):
    """
    Unpack the browser's ticked archives on glue-qt's worker thread until ``stop`` is set, ``report(load, percent)``
    after each; returns ``(load, extracted, error)``, how many and the text of an extraction error.
    """
    for n, archive in enumerate(archives):
        if stop.is_set():
            return load, n, None
        try:
            extract_archive(archive)
        except (OSError, tarfile.TarError, EOFError) as error:  # an archive cut short raises EOFError
            return load, n, f"Extracting {archive.name} failed: {error}"
        report(load, 100 * (n + 1) // len(archives))
    return load, len(archives), None


def _scan(load, directory, recursive, start, end, stop, report):
    """
    `scan_directory` from ``start`` to ``end`` on glue-qt's worker thread until ``stop`` is set, ``report(load,
    percent)`` before each file; returns ``(load, observations, skipped, unreadable)``, ``skipped`` the raster files not
    Level 2 and ``unreadable`` the Level 2 files whose header cannot be read.
    """
    skipped, unreadable = [], []
    found = scan_directory(
        directory, recursive, skipped, stop, partial(report, load), start, end, unreadable=unreadable
    )
    return load, found, skipped, unreadable


# glue-qt's workers that are still running: Python would delete one that nothing holds, which aborts the process
_RUNNING = set()


class _Worker(Worker):
    """glue-qt's worker, which passes its own ``progressed.emit`` as the ``report`` its function is called with last."""

    progressed = Signal(int, int)  # (load, percent): the worker's own, as emitting a deleted dialog's signal segfaults

    def __init__(self, function, *args):
        super().__init__(function, *args)
        self.args += (self.progressed.emit,)


def _fmt(value, unit):
    return "" if value is None else f"{round(value, 1) + 0.0:.1f}{unit}"  # + 0.0 turns -0.0 into 0.0


def _window_time(text, end=False):
    """
    The UTC time ``text`` names, such as 2014-03-29T14:00, 2014-03-29 or 2014-03, or None if empty; as ``end``, one
    that names no second runs to the last second of the minute, hour, day, month or year it names.
    """
    if not text:
        return None
    time = np.datetime64(text)
    unit = np.datetime_data(time.dtype)[0]
    if end and unit in ("Y", "M", "D", "h", "m"):
        time = (time + np.timedelta64(1, unit)).astype("datetime64[s]") - np.timedelta64(1, "s")
    return time


class QtIRISImporter(QtWidgets.QDialog):
    """
    The observation browser (see the loading guide), which scans a folder, ``directory`` at first, and loads the
    selection in the background. After ``exec()`` returns ``Accepted``, ``datasets`` holds the loaded data,
    ``first_image`` the first dataset that is not a raster window, or None, and ``loaded`` each ticked entry's
    ``(observation, kind, name, datasets)``. ``shown(loaded, quicklooks, main)``, if given, names the datasets the
    first viewers will show, whose color limits are counted in the background too.
    """

    def __init__(self, directory=None, parent=None, shown=None):
        super().__init__(parent)
        self.ui = load_ui(UI_MAIN, self)
        settings = QSettings(*_SETTINGS)
        for name in _OPTIONS:  # before they are connected to a rescan
            box, key = getattr(self, name), f"iris/{name}"
            box.setChecked(settings.value(key, box.isChecked(), type=bool))
            box.toggled.connect(lambda checked, key=key: QSettings(*_SETTINGS).setValue(key, checked))
        self.cancel.clicked.connect(self._cancel)
        self.ok.clicked.connect(lambda: self.finalize(self.selected()))
        self.obs_tree.itemDoubleClicked.connect(self._double_clicked)
        self.obs_tree.itemChanged.connect(self._ticked_windows)
        self.main_window.textActivated.connect(lambda text: setattr(self, "_main", text))
        self._ticked, self._main = set(), None  # the payloads of the ticked raster windows, and the main one chosen
        self.change.clicked.connect(self.choose_directory)
        self.recursive.toggled.connect(lambda _checked: self.set_directory(self.directory.text()))
        self._filter_timer = QTimer(self)  # one filter a pause in typing, not one a keystroke
        self._filter_timer.setSingleShot(True)
        self._filter_timer.setInterval(250)
        self._filter_timer.timeout.connect(self._filter)
        self.filter.textChanged.connect(lambda _text: self._filter_timer.start())
        for field in (self.directory, self.start, self.end):
            field.editingFinished.connect(self._search_edited)
        for field in (self.directory, self.start, self.end, self.filter):
            field.installEventFilter(self)
        self.places.activated.connect(lambda i: self.set_directory(self._places[i][1]))
        self.add_place.clicked.connect(self._add_place)
        self.remove_place.clicked.connect(self._remove_place)
        self.recent.activated.connect(self._restore)
        self._places = json.loads(settings.value(_PLACES, "[]"))
        self._recent = json.loads(settings.value(_RECENT, "[]"))
        self._store_places(-1)
        self._list_recent()
        if self._recent:
            self.start.setText(self._recent[0][1])
            self.end.setText(self._recent[0][2])
        self.observations = []
        self.datasets = []
        self.first_image = None
        self.loaded = []
        self._payloads = []
        self._load, self._stop = 0, threading.Event()  # the latest load, and its stop
        self.shown = shown
        self._list_main()
        if directory:
            self.set_directory(directory)

    def eventFilter(self, field, event):
        """Let Return in a field search, or filter, and go no further: not to Load selected, the default button."""
        if event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key_Return, Qt.Key_Enter):
            field.keyPressEvent(event)
            event.accept()
            return True
        return super().eventFilter(field, event)

    def choose_directory(self):
        directory = QtWidgets.QFileDialog.getExistingDirectory(
            self, "Select a folder of IRIS Level 2 files or SST cubes", self.directory.text() or last_directory()
        )
        if directory:
            self.set_directory(directory)

    def set_directory(self, directory):
        """Scan ``directory`` in the background and remember it as the last browsed, or say that it is no folder."""
        directory = str(directory or "").strip()
        if not directory:
            return
        directory = os.path.normpath(os.path.expanduser(directory))  # one spelling for a typed ~ or trailing slash
        if not Path(directory).is_dir():  # a saved or recent folder since removed or unmounted
            self.status.setText(f"No such folder: {directory}")
            return
        self.directory.setText(str(directory))
        QSettings(*_SETTINGS).setValue(_LAST_DIR, str(directory))
        self._rescan()

    def _search(self):
        """The folder, Start and End."""
        return [self.directory.text(), self.start.text().strip(), self.end.text().strip()]

    def _rescan(self, note=None):
        """
        List the folder's observations from Start to End in the background, as the latest recent search; ``note`` is
        then the message under the progress bar.
        """
        search = self._search()
        try:
            start, end = _window_time(search[1]), _window_time(search[2], end=True)
        except ValueError as error:
            self.status.setText(f"Start and End take UTC times, such as 2014-03-29T14:00 or 2014-03: {error}")
            self._busy(False)  # after an archive is unpacked
            return
        self._recent = [search, *(kept for kept in self._recent if kept != search)][:_RECENT_SEARCHES]
        QSettings(*_SETTINGS).setValue(_RECENT, json.dumps(self._recent))
        self._list_recent()
        self.status.setText("Scanning the folder")
        self._start(partial(self._scanned, note), _scan, search[0], self.recursive.isChecked(), start, end)

    def _search_edited(self):
        if self._recent[:1] != [self._search()]:  # editingFinished also comes as an unchanged field loses focus
            self.set_directory(self.directory.text())

    def _restore(self, i):
        """Search the folder of recent search ``i`` from its Start to its End again."""
        folder, start, end = self._recent[i]
        self.start.setText(start)
        self.end.setText(end)
        self.set_directory(folder)

    def _list_recent(self):
        self.recent.clear()
        self.recent.addItems(
            f"{start or '…'} to {end or '…'} in {folder}" if start or end else folder
            for folder, start, end in self._recent
        )

    def _add_place(self):
        """Save the folder under a name the user gives, in place of a folder saved under that name."""
        folder = self.directory.text()
        if not folder:
            return
        name, ok = QtWidgets.QInputDialog.getText(self, "Add current folder", "Name:", text=Path(folder).name)
        if ok and name.strip():
            self._places = [place for place in self._places if place[0] != name.strip()] + [[name.strip(), folder]]
            self._store_places(len(self._places) - 1)

    def _remove_place(self):
        if self.places.currentIndex() >= 0:
            del self._places[self.places.currentIndex()]
            self._store_places(-1)

    def _store_places(self, index):
        """Keep the saved folders in the settings and list them, showing the one at ``index``."""
        QSettings(*_SETTINGS).setValue(_PLACES, json.dumps(self._places))
        self.places.clear()
        for i, (name, folder) in enumerate(self._places):
            self.places.addItem(name)
            self.places.setItemData(i, folder, Qt.ToolTipRole)
        self.places.setCurrentIndex(index)

    def _scanned(self, note, result):
        load, observations, skipped, unreadable = result
        if load != self._load:
            return
        self._busy(False)
        self.observations = observations
        self.populate()
        if self.progress.value() < 100:  # Stop broke the scan off before it read every file
            note = f"Scan stopped at {self.progress.value()}% of the files: observations may be missing or incomplete"
        elif not note:
            note = f"Skipped {len(skipped)} raster file(s) that are not Level 2" if skipped else ""
            if unreadable:
                names = ", ".join(strip_pooch(path.name) for path in unreadable[:3])
                more = f" and {len(unreadable) - 3} more" if len(unreadable) > 3 else ""
                note = f"Cannot read {names}{more}: empty, cut short or not FITS. {note}".strip()
        self.status.setText(note or "")

    def populate(self):
        """List ``observations``, each with its windows, images and archives to tick, in place of those listed."""
        self.obs_tree.clear()
        self._ticked, self._payloads, children = set(), [], []
        self._list_main()
        for i, obs in enumerate(self.observations):
            top = QtWidgets.QTreeWidgetItem(
                self.obs_tree,
                [
                    obs.startobs,
                    obs.obsid,
                    obs.description,
                    ", ".join(filter(None, (_fmt(obs.xcen, "″"), _fmt(obs.ycen, "″")))),
                    _fmt(obs.sat_rot, "°"),
                    str(obs.nfiles),
                ],
            )
            numbers = {int(n) for path in obs.rasters for n in re.findall(r"_r(\d{5})", path.name)}
            gaps = [str(n) for n in range(min(numbers, default=0), max(numbers, default=0)) if n not in numbers]
            gap = f", no scan {', '.join(gaps[:5])}{'…' if len(gaps) > 5 else ''}" if gaps else ""
            entries = [(band, (i, "sji", band)) for band in sorted(obs.sji)]
            entries += [(f"{w} — {len(obs.rasters)} raster file(s){gap}", (i, "raster", w)) for w in obs.windows]
            entries += [(f"AIA {band}", (i, "sdo", band)) for band in sorted(obs.sdo)]
            entries += [(f"SOT {band}", (i, "sot", band)) for band in sorted(obs.sot)]
            entries += [(f"SST {obs.obsid} {name}", (i, "sst", name)) for name in sorted(obs.sst)]
            entries += [
                (f"Extract {a.name} ({a.stat().st_size / 1e6:.0f} MB, next to the archive)", (i, "archive", a))
                for a in obs.archives
            ]
            top.setCheckState(0, Qt.Unchecked)
            if len(entries) == 1:
                # one thing to load: the row itself is the tick box, no need for a child
                text, payload = entries[0]
                top.setText(5, f"{obs.nfiles} — {text}")
                self._make_checkable(top, payload)
            else:
                # ticking the observation ticks everything under it
                top.setFlags(top.flags() | Qt.ItemIsUserCheckable | Qt.ItemIsAutoTristate)
                for text, payload in entries:
                    children.append(self._make_checkable(QtWidgets.QTreeWidgetItem(top, [text]), payload))
        # don't squeeze their labels into the Start column; once every row is in, as Qt moves every spanned row at
        # each row added after it (2 s for the 15000 rows of 5000 observations, against 0.05 s)
        for child in children:
            child.setFirstColumnSpanned(True)
        for column in range(self.obs_tree.columnCount()):
            self.obs_tree.resizeColumnToContents(column)
        self._filter()

    def _filter(self):
        """List only the observations whose row or entries contain the filter's text, in any case."""
        text, columns = self.filter.text().casefold(), range(self.obs_tree.columnCount())
        for top in map(self.obs_tree.topLevelItem, range(self.obs_tree.topLevelItemCount())):
            texts = [*map(top.text, columns), *(top.child(j).text(0) for j in range(top.childCount()))]
            top.setHidden(text not in "\n".join(texts).casefold())  # within one text: no line break can be typed

    def _make_checkable(self, item, payload):
        item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
        item.setCheckState(0, Qt.Unchecked)
        item.setData(0, Qt.UserRole, len(self._payloads))
        self._payloads.append(payload)
        if payload[1] == "raster":
            item.setToolTip(0, self.observations[payload[0]].window_tips.get(payload[2], ""))
        return item

    def _ticked_windows(self, item):
        """Keep the ticked raster windows as ``item`` is ticked or un-ticked, and list them (`_list_main`)."""
        i = item.data(0, Qt.UserRole)
        if i is None or (item.checkState(0) == Qt.Checked) == (i in self._ticked) or self._payloads[i][1] != "raster":
            return  # an unchanged tick, as for each entry `populate` adds before its payload
        self._ticked ^= {i}
        self._list_main()

    def _list_main(self):
        """
        List the ticked raster windows in Main window, showing the one last chosen there while ticked, else
        `describe.DEFAULT_WINDOW`, else the first; shown only for two or more, where it is a choice.
        """
        names = list(dict.fromkeys(self._payloads[j][2] for j in sorted(self._ticked)))
        self.main_window.clear()
        self.main_window.addItems(names)
        self.main_window.setCurrentText(
            next((n for n in (self._main, describe.DEFAULT_WINDOW, *names) if n in names), "")
        )
        for widget in (self.main_window_label, self.main_window):
            widget.setVisible(len(names) > 1)

    def selected(self):
        """
        ``(observation index, kind, name)`` for every ticked loadable entry, or with none ticked for the row clicked, an
        observation's for all it has, as a tick of it.
        """
        root = self.obs_tree.invisibleRootItem()
        items = [root.child(i) for i in range(root.childCount())]
        items += [top.child(j) for top in items for j in range(top.childCount())]
        picked = [item for item in items if item.checkState(0) == Qt.Checked]
        if not picked:
            clicked = [item for item in self.obs_tree.selectedItems() if not (item.parent() or item).isHidden()]
            picked = [item for item in items if item in clicked or item.parent() in clicked]
        return [self._payloads[i] for item in picked if (i := item.data(0, Qt.UserRole)) is not None]

    def _double_clicked(self, item):
        if item.data(0, Qt.UserRole) is None:  # an observation's row of several entries
            return
        tree, option = self.obs_tree, QtWidgets.QStyleOptionViewItem()
        option.initFrom(tree)  # the tick box's rect, as the style lays out the item and Qt toggles it
        option.rect = tree.visualRect(tree.indexFromItem(item))  # past its indentation, as an entry spans the row
        option.features = QtWidgets.QStyleOptionViewItem.HasCheckIndicator
        box = tree.style().subElementRect(QtWidgets.QStyle.SE_ItemViewItemCheckIndicator, option, tree)
        if not box.contains(tree.viewport().mapFromGlobal(QtGui.QCursor.pos())):
            self.finalize([self._payloads[item.data(0, Qt.UserRole)]])

    def finalize(self, picks):
        """Load ``picks``, as `selected` gives them, or unpack the archives among them."""
        self.status.clear()
        archives = [name for _, kind, name in picks if kind == "archive"]
        if archives:  # unpack, rescan and stay open so the user can pick from what was inside
            self._start(self._extracted, _extract, archives)
        else:
            quicklooks, main = self.quicklook.isChecked(), self.main_window.currentText()
            shown = self.shown and partial(self.shown, quicklooks=quicklooks, main=main)
            self._start(self._loaded, _load, self.observations, picks, self.stack.isChecked(), shown)

    def _start(self, done, function, *args):
        """Run ``function(load, *args, stop, report)`` on glue-qt's worker thread, and ``done`` with its result."""
        self._busy(True)
        self.progress.setValue(0)
        self._load += 1
        self._stop = threading.Event()
        worker = _Worker(function, self._load, *args, self._stop)
        worker.progressed.connect(self._progressed)
        worker.result.connect(done)
        worker.error.connect(partial(self._failed, self._load))
        _RUNNING.add(worker)
        worker.finished.connect(lambda: _RUNNING.discard(worker))
        worker.start()

    def _busy(self, busy):
        """While a load runs, only Stop: the ticks and boxes it was started with stay as they were."""
        searching = self.directory, self.change, self.recursive, self.start, self.end, self.places, self.recent
        for widget in (self.ok, *searching, self.obs_tree, self.stack, self.quicklook, self.main_window):
            widget.setEnabled(not busy)
        self.cancel.setText("Stop" if busy else "Cancel")

    def _cancel(self):
        if self.ok.isEnabled():
            self.reject()
        else:
            self._stop.set()  # the load ends with what is read in full

    def reject(self):
        self._load += 1  # its result is dropped
        self._stop.set()
        self._busy(False)
        super().reject()

    def _progressed(self, load, percent):
        if load == self._load:
            self.progress.setValue(percent)

    def _failed(self, load, exc_info):
        traceback.print_exception(*exc_info)  # not a reader error, so a bug: the dialog shows only its text
        self._loaded((load, [], f"Loading failed: {exc_info[1]}"))

    def _extracted(self, result):
        load, extracted, error = result
        if load == self._load:
            self._rescan(error or f"Extracted {extracted} archive(s) — now tick what to load")

    def _loaded(self, result):
        load, loaded, error = result
        if load != self._load:
            return
        self._busy(False)
        if error or not loaded:  # nothing ticked, or stopped before an entry was read: the list and its ticks stay
            nothing = "Nothing was loaded" + ("" if self.selected() else ": tick or click what to load")
            self.status.setText(error or nothing)
            return
        self.loaded = loaded
        self.datasets = [data for *_, datasets in loaded for data in datasets]
        warn_repeated_positions(self.datasets)  # here, on the GUI thread, which glue's Error Console must be used from
        self.first_image = next((datasets[0] for _, kind, _, datasets in loaded if kind != "raster"), None)
        self.progress.setValue(100)
        self.accept()
