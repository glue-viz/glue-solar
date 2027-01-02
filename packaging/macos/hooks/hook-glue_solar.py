# After glue-viz/glue-standalone-apps' hooks/hook-glue.py (4e35d18), used with the glue team's permission
import json
import sys
from importlib.metadata import distributions
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

# glue imports its plugins' modules by name, which PyInstaller does not follow
hiddenimports = collect_submodules("glue_solar", filter=lambda name: not {"tests", "conftest"} & {*name.split(".")})
datas = collect_data_files("glue_solar", excludes=["**/tests/"])
# The metadata of every package, as the environment holds only what the app needs: glue finds its plugins by their
# entry points, packages read their versions and look for what they need, and their licenses are there
for package in distributions():
    datas += copy_metadata(package.name)
# The licenses of what conda installed: Python, FFmpeg and the libraries they use
for record in Path(sys.prefix, "conda-meta").glob("*.json"):
    package = json.loads(record.read_text())
    licenses = Path(package["extracted_package_dir"], "info", "licenses")
    if licenses.is_dir():
        datas.append((str(licenses), f"licenses/{package['name']}"))
