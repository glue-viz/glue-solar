"""A private name stays in its module: no module of glue_solar imports another's, but for those listed here."""

import ast
from pathlib import Path

# "importing module:source module:name" of each import of a private name from another module of glue_solar that is
# left: a line goes as its import does, and none is added
ALLOWED = {
    "glue_solar.describe:glue_solar.sources.dkist:_SlitAt",
    "glue_solar.describe:glue_solar.sources.dkist:_frame_axis",
    "glue_solar.describe:glue_solar.sources.dkist:_slit",
    "glue_solar.describe:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.describe:glue_solar.sources.loaders.iris:_axes_of",
    "glue_solar.describe:glue_solar.sources.loaders.scan:_observation",
    "glue_solar.fitters:glue_solar.glue_patches:_get_fitter",
    "glue_solar.fitters:glue_solar.lines:_doppler_rest",
    "glue_solar.glue_patches:glue_solar.sources.loaders.iris:_HeldWCS",
    "glue_solar.glue_patches:glue_solar.sources.loaders.iris:_LockedWCS",
    "glue_solar.paths:glue_solar.lines:_icon",
    "glue_solar.paths:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.paths:glue_solar.sources.loaders.iris:_axes_of",
    "glue_solar.quicklook:glue_solar.sources.dkist:_SlitAt",
    "glue_solar.quicklook:glue_solar.sources.dkist:_SlitPlace",
    "glue_solar.quicklook:glue_solar.sources.dkist:_context_imager",
    "glue_solar.quicklook:glue_solar.sources.dkist:_held_axes",
    "glue_solar.quicklook:glue_solar.sources.dkist:_held_names",
    "glue_solar.quicklook:glue_solar.sources.dkist:_slit",
    "glue_solar.quicklook:glue_solar.sources.dkist:_time_axes",
    "glue_solar.quicklook:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.quicklook:glue_solar.sources.loaders.iris:_axes_of",
    "glue_solar.regrid:glue_solar.glue_patches:_application",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_BroadcastComponent",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_GlueWCS",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_SJI_POINTING",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_add_exposure",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_add_time",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_dataset",
    "glue_solar.regrid:glue_solar.sources.loaders.iris:_per_frame",
    "glue_solar.sources.analysis:glue_solar.glue_patches:_application",
    "glue_solar.sources.analysis:glue_solar.quicklook:_show",
    "glue_solar.sources.analysis:glue_solar.sources.loaders.iris:_GlueWCS",
    "glue_solar.sources.analysis:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.sources.analysis:glue_solar.sources.loaders.iris:_RUNNING",
    "glue_solar.sources.bursts:glue_solar.sources.loaders.iris:_GlueWCS",
    "glue_solar.sources.bursts:glue_solar.sources.loaders.iris:_add_time",
    "glue_solar.sources.bursts:glue_solar.sources.loaders.iris:_irispy_meta",
    "glue_solar.sources.calibration:glue_solar.sources.loaders.iris:_BroadcastComponent",
    "glue_solar.sources.calibration:glue_solar.sources.loaders.iris:_add_exposure",
    "glue_solar.sources.calibration:glue_solar.sources.loaders.iris:_add_time",
    "glue_solar.sources.calibration:glue_solar.sources.loaders.iris:_dataset",
    "glue_solar.sources.calibration:glue_solar.sources.loaders.iris:_irispy_meta",
    "glue_solar.sources.dkist:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.sources.dkist:glue_solar.sources.loaders.iris:_ScanAt",
    "glue_solar.sources.dkist:glue_solar.sources.loaders.iris:_add_exposure",
    "glue_solar.sources.dkist:glue_solar.sources.loaders.iris:_add_time",
    "glue_solar.sources.dkist:glue_solar.sources.loaders.iris:_axes_of",
    "glue_solar.sources.dkist_actions:glue_solar.glue_patches:_application",
    "glue_solar.sources.dkist_actions:glue_solar.sources.dkist:_ARRIVING",
    "glue_solar.sources.dkist_actions:glue_solar.sources.dkist:_frame_axis",
    "glue_solar.sources.dkist_actions:glue_solar.sources.dkist:_note_missing",
    "glue_solar.sources.dkist_actions:glue_solar.sources.dkist:_time_axes",
    "glue_solar.sources.fit_maps:glue_solar.fitters:_leaves",
    "glue_solar.sources.fit_maps:glue_solar.fitters:_tie",
    "glue_solar.sources.fit_maps:glue_solar.glue_patches:_application",
    "glue_solar.sources.fit_maps:glue_solar.sources.loaders.iris:_RUNNING",
    "glue_solar.sources.iris:glue_solar.glue_patches:_application",
    "glue_solar.sources.iris:glue_solar.quicklook:_pick_sjis",
    "glue_solar.sources.iris:glue_solar.quicklook:_pick_windows",
    "glue_solar.sources.iris:glue_solar.regrid:_NorthUp",
    "glue_solar.sources.iris:glue_solar.sources.bursts:_shift_events",
    "glue_solar.sources.iris:glue_solar.sources.loaders.iris:_GlueWCS",
    "glue_solar.sources.iris:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.sources.iris:glue_solar.sources.loaders.scan:_is_supported_file",
    "glue_solar.sources.iris:glue_solar.sources.loaders.scan:_primary_header",
    "glue_solar.sources.loaders.iris:glue_solar.regrid:_Broadcast",
    "glue_solar.sources.loaders.iris:glue_solar.regrid:_NorthUp",
    "glue_solar.sources.loaders.iris:glue_solar.regrid:_Regridded",
    "glue_solar.sources.loaders.iris:glue_solar.sources.dkist:_SlitAt",
    "glue_solar.sources.loaders.iris:glue_solar.sources.dkist:_SlitPlace",
    "glue_solar.sources.loaders.iris:glue_solar.sources.dkist:_frame_axis",
    "glue_solar.sources.loaders.iris:glue_solar.sources.dkist:_frame_times",
    "glue_solar.sources.loaders.iris:glue_solar.sources.dkist:_held_axes",
    "glue_solar.sources.loaders.iris:glue_solar.sources.dkist:_slit",
    "glue_solar.sources.loaders.iris:glue_solar.sources.loaders.scan:_observation",
    "glue_solar.sources.loaders.iris:glue_solar.sources.loaders.scan:_primary_header",
    "glue_solar.sources.loaders.iris:glue_solar.sources.maps:_Style",
    "glue_solar.sources.loaders.iris:glue_solar.sources.loaders.stack_spectrograms:_RasterWCS",
    "glue_solar.sources.loaders.iris:glue_solar.sources.sst:_LockedTabularWCS",
    "glue_solar.sources.loaders.iris:glue_solar.sources.sst:_TabularWCS",
    "glue_solar.sources.loaders.stack_spectrograms:glue_solar.sources.dkist:_SlitAt",
    "glue_solar.sources.moments:glue_solar.glue_patches:_application",
    "glue_solar.sources.moments:glue_solar.lines:_wavelength",
    "glue_solar.sources.moments:glue_solar.sources.loaders.iris:_BroadcastComponent",
    "glue_solar.sources.moments:glue_solar.sources.loaders.iris:_RUNNING",
    "glue_solar.sources.sst:glue_solar.sources.loaders.iris:_HeldWCS",
    "glue_solar.sources.sst:glue_solar.sources.loaders.iris:_LockedWCS",
    "glue_solar.sources.sst:glue_solar.sources.loaders.iris:_logged",
    "glue_solar.sources.sst:glue_solar.sources.loaders.iris:_wcs_from_state",
    "glue_solar.sources.sst:glue_solar.sources.loaders.iris:_wcs_state",
    "glue_solar.sources.sst:glue_solar.sources.loaders.scan:_is_sst",
    "glue_solar.sources.sst:glue_solar.sources.loaders.scan:_primary_header",
    "glue_solar.tools:glue_solar.glue_patches:_takes",
    "glue_solar.tools:glue_solar.lines:_icon",
    "glue_solar.tools:glue_solar.quicklook:_across",
    "glue_solar.tools:glue_solar.quicklook:_check_cut",
    "glue_solar.tools:glue_solar.quicklook:_curve_sources",
    "glue_solar.tools:glue_solar.quicklook:_cut",
    "glue_solar.tools:glue_solar.quicklook:_frame_index",
    "glue_solar.tools:glue_solar.quicklook:_off",
    "glue_solar.tools:glue_solar.quicklook:_place",
    "glue_solar.tools:glue_solar.quicklook:_point_curves",
    "glue_solar.tools:glue_solar.quicklook:_seconds_text",
    "glue_solar.tools:glue_solar.quicklook:_shown",
    "glue_solar.tools:glue_solar.quicklook:_switch",
    "glue_solar.tools:glue_solar.quicklook:_sync_text",
    "glue_solar.tools:glue_solar.quicklook:_time_text",
    "glue_solar.tools:glue_solar.quicklook:_value_text",
    "glue_solar.tools:glue_solar.quicklook:_wing",
    "glue_solar.tools:glue_solar.quicklook:_world_text",
    "glue_solar.tools:glue_solar.sources.dkist:_SlitPlace",
    "glue_solar.tools:glue_solar.sources.dkist:_frame_axis",
    "glue_solar.tools:glue_solar.sources.dkist:_held_axes",
    "glue_solar.tools:glue_solar.sources.dkist:_slit",
    "glue_solar.tools:glue_solar.sources.dkist:_time_axes",
    "glue_solar.tools:glue_solar.sources.iris:_write_ecsv",
    "glue_solar.tools:glue_solar.sources.loaders.iris:_HPC",
    "glue_solar.tools:glue_solar.sources.loaders.iris:_axes_of",
    "glue_solar:glue_solar.sources.maps:_add_colormap",
}


def test_no_new_import_of_a_private_name_from_another_module():
    root = Path(__file__).parents[1]  # glue_solar
    found = set()
    for path in root.rglob("*.py"):
        parts = path.relative_to(root.parent).with_suffix("").parts
        if "tests" in parts or parts[-1] == "conftest":
            continue
        module = ".".join(parts).removesuffix(".__init__")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom):  # a relative import's module is under the importing one's package
                package = parts[: len(parts) - node.level] if node.level else ()
                source = ".".join([*package, node.module or ""]).rstrip(".")
                private = [alias.name for alias in node.names if alias.name.startswith("_") and alias.name[1:2] != "_"]
                if source.split(".")[0] == "glue_solar":
                    found |= {f"{module}:{source}:{name}" for name in private}
    new, gone = found - ALLOWED, ALLOWED - found
    assert not new, f"Make the name public in its module, or move it, rather than import it as private: {sorted(new)}"
    assert not gone, f"No longer imported, so remove it from ALLOWED: {sorted(gone)}"
