.. _glue_solar_dev_docs_index:

=======================
Developer Documentation
=======================

Start with :ref:`How it works <glue_solar_dev_docs_how_it_works>`. Then, for:

- a data action, a viewer tool, a key or an analysis, read
  :ref:`Adding features <glue_solar_dev_docs_adding_features>`, which also says how to run the tests;
- a reader of other files, read :ref:`Adding a reader <glue_solar_dev_docs_adding_a_reader>`;
- the IRIS readers, read :ref:`How the IRIS readers work <glue_solar_dev_docs_loader_customization>`;
- the quicklook, its point or its time, read the docstring of ``Coordinator`` in
  ``glue_solar/quicklook.py``;
- a fix for a fault of glue, read the docstring of ``glue_solar/glue_patches.py``.

.. toctree::
   :maxdepth: 1

   how-it-works
   adding-features
   adding-a-reader
   loader-customization
