.. _glue_solar_dev_docs_adding_features:

===============
Adding features
===============

Each kind of feature below has an example, which ``glue_solar/tests/test_documented_workflows.py``
runs line for line.

A data action
-------------

A data action is an entry in a dataset's right-click menu: a function of the dataset and the data
collection, registered with ``layer_action`` from ``glue_solar.actions``. Its ``check`` raises a
``ValueError`` saying why it refuses a dataset: the entry shows only for the data it takes, and the
action calls it first. ``single=True`` and ``data=True`` are glue's own, for one dataset selected.
``messagebox_on_error`` shows an error in a box. A label starts with "IRIS: " where the action takes
IRIS data only.

This one says a slit-jaw image's cadence in glue's status bar::

    import numpy as np
    from glue_qt.utils.decorators import messagebox_on_error

    from glue_solar import describe
    from glue_solar.actions import layer_action
    from glue_solar.sources import analysis


    def _check(data):
        """Raise why ``data`` is not an IRIS slit-jaw image."""
        if describe.role(data) != "sji":
            raise ValueError(f"{data.label} is not an IRIS slit-jaw image.")


    @layer_action(
        "IRIS: cadence",
        single=True,
        data=True,
        check=_check,
        tooltip="Show the median time between the frames of this slit-jaw image",
    )
    @messagebox_on_error("Could not show the cadence")
    def cadence_iris(data, data_collection):
        """Say the median time between the frames of ``data`` in glue's status bar."""
        _check(data)
        seconds = describe.cadence(data["Time"][:, 0, 0]) / np.timedelta64(1, "s")
        analysis.status_bar(data_collection).showMessage(f"{data.label}: {seconds:.2f} s between frames")

A viewer tool
-------------

A viewer tool is a button or a menu entry of a viewer's toolbar: a subclass of glue's ``Tool``,
registered with glue's ``viewer_tool``. glue calls ``activate`` when the user chooses it. Its
``tool_id`` starts with ``solar:``, and its ``icon`` is the name of a file in glue's ``glue/icons`` folder,
without ``.png``, or the path of a PNG file in ``glue_solar/icons``.

This one switches a Profile viewer's y axis between a linear and a logarithmic scale::

    from glue.config import viewer_tool
    from glue.viewers.common.tool import Tool


    @viewer_tool
    class LogScaleTool(Tool):
        """The 'Log scale' button of a Profile viewer."""

        icon = "glue_spectrum"
        tool_id = "solar:log_scale"
        action_text = "Log scale"
        tool_tip = "Plot the profiles on a logarithmic or a linear y axis"

        def activate(self):
            self.viewer.state.y_log = not self.viewer.state.y_log

``_setup`` in ``glue_solar/__init__.py`` adds each tool to its viewer. A Profile viewer's tools are buttons:
add yours to the loop that starts with ``lines.LineTool``, which does this::

    if LogScaleTool.tool_id not in ProfileViewer.tools:
        ProfileViewer.tools.append(LogScaleTool.tool_id)

An Image viewer's tools are in menus, but for "Follow/lock". Add yours to ``menus`` there, in the order the
menu shows: a display tool under ``tools.ViewTool``, a mouse mode under ``tools.ModesTool``.

- As a menu opens, it calls the ``offered()`` of each entry that has one, and hides the entry where that is
  false.
- An entry with a ``checked`` property, as every tool of the View menu has, has a check mark while it is
  true. Make it a plain ``Tool``, as ``HideAxesTool`` is: glue's ``CheckableTool`` is a mouse mode, and would
  end the one that is on.
- A Coordinate menu entry is a subclass of ``_CoordinateEntry`` in ``glue_solar/tools.py``, listed in
  ``CoordinateTool.ENTRIES`` or ``SUBMENUS``, with ``run(coordinator)`` in place of ``activate``.

A quicklook has one toolbar above its panels, that of its active viewer. On an image panel, a tool added to
``ImageViewer`` is in the "Tools" menu, unless it is in the View menu or in ``CoordinateTool.ENTRIES``, which
are in "Time" there. A data action for one dataset is in the "Analyze" menu of the panels whose data it takes,
and in the submenu "Correct or resample" there if ``AnalyzeTool.CORRECTIONS`` lists its label.

A key
-----

A key has one of three forms, by where it acts:

- A viewer's key, such as D, acts on the viewer last clicked. It is an entry of ``KEYS`` in
  ``glue_solar/tools.py``: a Qt key and a function of glue's session. ``_setup`` gives these keys to Image
  and Profile viewers and to a quicklook's image panels.
- A tool's key, such as U for "Measure", acts while the viewer's toolbar has the keyboard. It is the
  tool's ``shortcut``.
- A mouse mode's own key, such as Esc in "Follow/lock", acts on the plot while the mode is on. It is the
  tool's ``key(event)`` method: ``if event.key == "escape":``, with matplotlib's name of the key. Call
  ``super().key(event)`` where the mode you extend has keys too, as ``SlopeTool`` in
  ``glue_solar/paths.py`` does.

This one makes N show the whole of the active viewer's data, as its "Home" button does::

    from qtpy import QtCore

    from glue_solar.tools import KEYS


    def _whole_key(session):
        """N: show the whole of the active viewer's data."""
        viewer = session.application.current_tab.activeSubWindow().widget()
        viewer.state.reset_limits()


    KEYS[QtCore.Qt.Key_N] = _whole_key

In ``tools.py``, write the entry in ``KEYS`` itself. ``_pressed(session)`` there gives the viewer, the
quicklooks' ``Coordinator`` and the time master, and ``_step`` steps a slider. The viewer may be empty: its
``state.reference_data`` is then None.

Choose a key that nothing else uses:

- the tooltips of glue's buttons give glue's keys, but for Tab and Backspace;
- the "Keys" table of ``docs/user_guide/viewer-tools-and-windows.rst`` gives glue-solar's, and W, astropy's;
- the ``keymap`` settings in ``matplotlib.rcParams`` give matplotlib's, which act in glue's viewers too, but
  for those of ``_DROPPED_KEYMAPS`` in ``glue_solar/glue_patches.py``. A Profile viewer keeps G and Shift+G.

An analysis
-----------

An analysis is a data action that computes a new dataset in the background and adds it, linked.
``glue_solar/sources/analysis.py`` has what the analyses share:

- ``check(data)`` raises why ``data`` is not an IRIS raster window or a stack of its scans.
- ``dataset(data, label)`` makes the new dataset, on the raster's scans, steps and slit pixels, and
  ``with_times(maps, data)`` adds the ``Time`` of each step once the maps are in it.
- ``start(data_collection, text, title, function, *args)`` computes ``function(*args)`` on a worker
  thread while glue's status bar says ``text``, then adds the result, its helioprojective coordinates
  linked with the other IRIS data's. An error shows in a box, under ``title``. With ``view=True`` the
  result opens in an Image viewer, below a quicklook's panels, and with ``view=[label, …]`` in one for
  each of those components, side by side. ``quicklook.add_result`` puts a viewer you open yourself
  there.
- ``form(title)`` and ``accepted(dialog, form)`` make and run a dialog for settings: see ``_ask`` in
  ``glue_solar/sources/mg_features.py``.

This one maps the largest value of each spectrum::

    import numpy as np
    from glue.core.component import Component
    from glue_qt.utils.decorators import messagebox_on_error

    from glue_solar.actions import layer_action
    from glue_solar.sources import analysis


    def peak(data):
        """The largest value of each spectrum of ``data``, an IRIS raster window or a stack of its scans."""
        analysis.check(data)
        cid = data.main_components[0]
        values = np.fmax.reduce(data[cid], axis=-1)  # NaN where every sample is missing
        maps = analysis.dataset(data, f"{data.label} peak")
        maps.add_component(Component(values, units=data.get_component(cid).units), "peak")
        return analysis.with_times(maps, data)


    @layer_action(
        "IRIS: peak map",
        single=True,
        data=True,
        check=analysis.check,
        tooltip="Add the largest value of each spectrum of this raster window or stack",
    )
    @messagebox_on_error("Could not compute the peak map")
    def peak_iris(data, data_collection):
        """Add the `peak` of ``data``, computed in the background."""
        text, title = f"Computing the peak map of {data.label}…", "Could not compute the peak map"
        analysis.start(data_collection, text, title, peak, data, view=True)

``peak`` reads the whole window at once. ``analysis.slabs`` reads large data a slab of raster steps at
a time, as in ``glue_solar/sources/red_blue.py``.

Where the code goes
-------------------

Put a new data action or analysis in a module of ``glue_solar/sources``, as ``calibration.py`` is,
and a viewer tool in ``glue_solar/tools.py``, or ``glue_solar/paths.py`` if it is for paths. A module
imports no name of another that starts with an underscore: make the name public, or move it. The
exceptions are in ``ALLOWED``, in ``glue_solar/tests/test_boundaries.py``, and that list only shrinks.

glue loads glue-solar by calling ``setup`` in ``glue_solar/__init__.py``, the ``glue.plugins`` entry
point in ``pyproject.toml``. Import a new module at the top of that file, which registers its actions
and tools. List a new data action in ``_DATA_ACTIONS`` there, which orders the right-click menu.

What else a change touches
--------------------------

Tests in ``glue_solar/tests`` hold some lists in full, so that none changes by accident. Edit those your
feature changes:

- The data actions, in the order of the right-click menu: ``ours`` in ``test_setup_registers_hooks``
  (``test_plugin.py``). In the same file, ``expected`` in
  ``test_data_actions_show_only_for_the_data_they_take`` has the data each one takes, and ``offered`` in
  ``test_only_entries_for_iris_data_alone_say_iris`` the labels without "IRIS: ".
- The entries of the "Plugins" menu, of the mouse modes' menu and of the View menu: also in
  ``test_setup_registers_hooks``.
- Each entry of the View menu: ``test_toolbar_menus_hold_the_mouse_modes_and_display_tools``
  (``test_tools.py``) turns it on and off on a plain cube. Give the cube what your entry needs, or add its
  ``tool_id`` to those the loop skips and test it on its own.
- What the menus show for each kind of data: the lists of
  ``test_the_menus_offer_what_can_act_on_the_data`` (``test_quicklook.py``), for the Coordinate and View
  menus and a quicklook panel's "Analyze".
- The tools' icons, in ``test_icons.py``: ``OWN`` for a PNG file of ``glue_solar/icons``, ``FROM_GLUE`` for
  an icon that a tool of glue has too, and ``REPEATED`` for one that two tools of glue-solar share. Any other
  icon of glue needs no entry.
- The keys: the "Keys" table of ``docs/user_guide/viewer-tools-and-windows.rst``, which has each key
  once, as ``:kbd:`N```. ``test_tools.py`` compares it with the code: the tools' shortcuts, each
  ``Qt.Key_…`` that a module names, and each ``event.key == "…"`` of a mouse mode.
- The libraries that must not load with glue-solar, as glue loads it each time it starts: the names in
  ``_PLUGIN_LOAD`` (``test_plugin.py``), such as irispy and ``sunpy.map``. Import one in the function that
  uses it.

No test reads these:

- the table of tools in ``docs/user_guide/viewer-tools-and-windows.rst``, and ``ViewTool.tool_tip``, which names
  the View menu's entries;
- ``docs/api_reference.rst``: add an ``automodapi`` entry for a new module whose functions are for scripts. It
  shows the names in the module's ``__all__``;
- ``changelog``, for a change that users see: see ``changelog/README.rst``.

``tox -e build_docs`` builds the docs, and a warning fails it.

Running the tests
-----------------

In a clone, install glue-solar with what its tests need, then run one module's tests, or all::

    pip install -e ".[tests]"
    pytest glue_solar/tests/test_regrid.py
    pytest

The tests that download data run only with ``--remote-data=any``. No window opens:
``glue_solar/conftest.py`` chooses Qt's ``offscreen`` platform, unless you set ``QT_QPA_PLATFORM``. A
warning fails a test.

A test file has the name of the module or the feature it tests. These hold more than their name says:

- ``test_plugin.py``: what glue-solar registers with glue, and the files that glue opens through it;
- ``test_quicklook.py``: also ``describe.py`` and the Coordinate menu of ``tools.py``;
- ``test_importer.py``: the readers of ``sources/loaders/iris.py``, ``sources/browser.py``, and the
  conversions of ``coordinates.py``, whose lock is in ``test_linking.py`` and whose records are in
  ``test_sessions.py``;
- ``test_dkist.py``: also ``sources/dkist_actions.py``.

Start a new test from the fixtures of ``glue_solar/conftest.py``:

- ``app``: glue's window, with glue-solar set up.
- ``sns``: a slit-jaw image and a raster window of one observation, as glue datasets.
- ``irispy_test_files``: the paths of the small data files that irispy has for its tests.
  ``find_irispy_test_file(irispy_test_files, name)`` gives one.

``glue_solar/tests/helpers.py`` acts as a user does: ``select_point`` clicks a pixel, ``mouse`` sends a
mouse event, ``press`` presses a key, ``answer`` fills in a dialog, and ``run_action`` runs an analysis and
returns the datasets it adds. ``refused`` runs a data action on data it does not take, and ``restore`` opens
a session. ``viewer.toolbar.actions[tool_id].trigger()`` chooses a tool or a menu's entry. A menu works out
which entries show, and their check marks, as it opens, so emit its ``aboutToShow`` before you test them.

Before you commit, run the style checks, which also correct some of what they find::

    pip install pre-commit
    pre-commit run --all-files
