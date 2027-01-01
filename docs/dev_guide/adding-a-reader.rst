.. _glue_solar_dev_docs_adding_a_reader:

===============
Adding a reader
===============

A reader is a function that takes the path of a file and returns a :class:`glue.core.data.Data`, or a list
of them. "File → Open Data Set" and glue's ``load_data(path)`` then read the file.

The reader
----------

This one reads the image cubes of a made-up instrument, whose files have a table of the frames' times::

    import warnings
    from pathlib import Path

    import numpy as np
    from glue.config import data_factory
    from glue.core.component import Component
    from glue.core.data import Data

    from astropy.io import fits
    from astropy.wcs import WCS, FITSFixedWarning


    def is_heliocam_fits(filename, **_kwargs):
        """Whether ``filename`` is a Heliocam image cube."""
        try:
            return fits.getheader(filename).get("INSTRUME") == "HELIOCAM"
        except (OSError, ValueError, EOFError):  # not a FITS file
            return False


    @data_factory("Heliocam image cube (FITS)", is_heliocam_fits, priority=200)
    def heliocam_data(path):
        """Load a Heliocam file as one dataset of axes time, y and x, its values left in the file."""
        if not is_heliocam_fits(path):
            raise ValueError(f"{path} is not a Heliocam image cube: choose another file type")
        with fits.open(path, memmap=True, mode="denywrite") as hdulist:
            header = hdulist[0].header
            with warnings.catch_warnings(action="ignore", category=FITSFixedWarning):
                data = Data(label=Path(path).stem, coords=WCS(header))
            data.meta.update(header.items())
            data.add_component(Component(hdulist[0].data, units=header.get("BUNIT")), "Intensity")
            times = np.array(hdulist["FRAMES"].data["DATE-AVG"], dtype="datetime64[ns]")
        data.add_component(np.broadcast_to(times[:, None, None], data.shape), "Time")
        return data

- Put it in a new module of ``glue_solar/sources``, and import that module in ``glue_solar/__init__.py``
  with the others, which registers the reader.
- glue calls ``is_heliocam_fits`` for every file it opens, so read the header only, and return False for a
  file you cannot read.
- glue takes the reader of the highest ``priority``, and its own "FITS file" has 100. A user can also
  choose the reader for any file, so raise a ``ValueError`` that says what is wrong with another.
- ``memmap=True`` leaves the values in the file until glue reads them. astropy cannot map values that
  ``BSCALE``, ``BZERO`` or ``BLANK`` change, such as unsigned 16-bit ones: open those with ``memmap=False``,
  or give glue a dask array, as ``glue_solar/sources/dkist.py`` does.
- Import a large library inside the function, so that glue starts as fast without it, and add its name to
  ``_PLUGIN_LOAD`` in ``glue_solar/tests/test_plugin.py``, whose test fails if glue-solar loads it at start.

What glue-solar reads from a dataset
------------------------------------

``glue_solar/describe.py`` tells the rest of the code what a dataset is, from these:

- **Coordinates.** ``WCS(header)`` is enough for a FITS file. astropy warns of each keyword it derives, and a
  warning fails a test, hence ``catch_warnings``. Any other WCS needs one world axis for each array axis, in
  the reverse of numpy's order: ``DKISTWCS`` in ``dkist.py`` reorders them. Its
  ``world_axis_physical_types`` say what each axis is: ``em.wl``, ``time``, ``phys.polarization.stokes``,
  ``custom:pos.helioprojective.lon`` or ``custom:pos.helioprojective.lat``.
- **Units.** Keep the file's own, on the world axes and on the values: glue-solar converts them where it
  needs to.
- **Time.** ``Time`` is the UTC time of each pixel, as ``datetime64[ns]``, and ``Exposure time`` its seconds.
  ``np.broadcast_to`` gives them the shape of the data without a copy. An Image viewer's "Frame time" line
  then shows the time.
- **Links.** "Link helioprojective coordinates" links the longitude and latitude of data seen from one place,
  to 0.02 AU. A file whose header names no observer counts as seen from the Earth. One that names a rough
  place, such as ``HGLT_OBS = 0`` all year, can be left out, and the status bar says so.
- **Quicklook.** "Quicklook…" takes any cube that ``describe.cube_axes`` takes: one wavelength axis of two
  pixels or more, two axes of position, and at most one of time and one of Stokes parameters.
- **Sessions.** glue saves the path of the file and the name of its reader, and reads it again. Data from
  calling the reader yourself, as ``heliocam_data(path)``, are saved with all their values instead. glue saves
  a FITS WCS, but not one with a lookup table (``-TAB``) or distortion (SIP), nor a gWCS: see
  ``__gluestate__`` and ``__setgluestate__`` of ``_TabularWCS`` in ``sst.py`` and of ``DKISTData`` in
  ``dkist.py``.

Most readers need no more. Data that must follow the time of others need ``role``, ``timed``,
``observation_key`` and ``time_axis`` in ``describe.py`` to know the instrument. A spectral cube with a role
also needs it named in ``quicklook`` (``glue_solar/quicklook.py``) and ``_check_quicklook``
(``glue_solar/sources/iris.py``), or it loses its quicklook.

Its tests and documentation
---------------------------

- Write a test file, ``glue_solar/tests/test_<name>.py``, with a function that writes a small file of the
  kind, as ``write_sst_cube`` in ``test_sst.py`` does. Test that ``load_data(path)`` picks the reader and
  gives the right label, components, units and times; that the reader leaves other files alone; that the data
  link with a map (``_sunpy_map`` in ``test_linking.py`` makes one, and ``linked_data`` in ``helpers.py``
  says what is linked); that a session restores the data (``restore`` in ``helpers.py``); and, for a spectral
  cube, that its quicklook follows a click.
- Add the module to ``docs/api_reference.rst``, with the names for scripts in its ``__all__``, the format to
  ``docs/user_guide/loading-data.rst``, and an entry to ``changelog``: see ``changelog/README.rst``.

The observation browser lists only the files that ``scan_directory`` in
``glue_solar/sources/loaders/scan.py`` knows. For glue's other hooks, see
`its customization guide <https://docs.glueviz.org/en/stable/customizing_guide/customization.html>`__.
