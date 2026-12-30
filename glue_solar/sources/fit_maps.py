"""
'Fit every spectrum' on the Fit tab of glue's Profile viewer: the viewer's last IRIS fit of a spectrum of a raster
window fitted to every spectrum of the window, or of each scan of a stack, with astropy's ``parallel_fit_dask``,
as irispy's ``maps_from_fit`` maps in one new dataset.
"""

import html
import math
from concurrent.futures import ProcessPoolExecutor
from functools import partial

import numpy as np
from glue.core.component import Component
from glue.core.hub import HubListener
from glue.core.message import ComputationEndedMessage
from glue_qt.utils.decorators import messagebox_on_error
from glue_qt.viewers.profile.profile_tools import ProfileTools
from qtpy import QtCore, QtGui, QtWidgets

import astropy.units as u
from astropy import constants

from glue_solar import describe
from glue_solar.glue_patches import _application
from glue_solar.lines import DopplerConverter, rest_wavelength
from glue_solar.sources import analysis
from glue_solar.sources.loaders.iris import _RUNNING


class _Canceled(Exception):
    pass


class _Progress:
    """
    The tasks done of the fits of ``slabs`` slabs, each slab left taken to have as many as the one starting, for the
    progress dialog, and its Cancel: dask callbacks of each call, as dask swaps its global ones out while it computes,
    which glue's own reads would see.
    """

    def __init__(self, slabs):
        self.left, self.done, self.total, self.canceled, self.ended = slabs, 0, 0, False, False
        self.callbacks = (None, self._start_state, None, self._posttask, None)  # dask's tuple of callbacks

    def _start_state(self, dsk, state):
        tasks = sum(len(state[key]) for key in ("ready", "waiting", "running", "finished"))
        self.total, self.left = self.done + self.left * tasks, self.left - 1

    def _posttask(self, key, result, dsk, state, worker_id):
        self.done += 1
        if self.canceled:
            raise _Canceled

    def cancel(self):
        self.canceled = True


def _to_angstrom(x_unit, rest):
    """
    The ``scale`` and ``shift`` of λ = scale x + shift, in Angstrom, for x in ``x_unit``: a length, or a velocity, the
    optical Doppler from ``rest`` of `glue_solar.lines.DopplerConverter`, λ = rest (1 + x / c); raises a TypeError or
    ValueError for any other x, such as pixels.
    """
    unit = u.Unit(x_unit)
    if unit.is_equivalent(u.AA):
        return unit.to(u.AA), 0
    return rest / constants.c.to_value(unit), rest


def _in_angstrom(model, scale, shift):
    """
    ``model``, fitted against x, against λ = scale x + shift in Angstrom (`_to_angstrom`), exactly, as the map is
    linear: each line's center at scale x + shift and its width times scale, their bounds and the separations of
    their ties (`glue_solar.fitters._tie`) alike, and a linear or polynomial background re-expressed in λ, its terms'
    bounds scaled for a length; raises why for such a background with a bound or a fixed term against a velocity,
    which mixes its terms.
    """
    from astropy.modeling import models

    from glue_solar.fitters import _leaves, _tie, roles

    model, compound = model.copy(), model.n_submodels > 1
    for index, leaf in enumerate(_leaves(model)):
        parameters = [getattr(model, name + (f"_{index}" if compound else "")) for name in leaf.param_names]
        if line := roles(leaf):
            for name, parameter in zip(leaf.param_names, parameters, strict=True):
                if line[name] in ("height", "shape"):  # not along x
                    continue
                offset = shift if line[name] == "center" else 0
                parameter.value = parameter.value * scale + offset
                parameter.bounds = tuple(
                    None if bound is None else bound * scale + offset for bound in parameter.bounds
                )
                if args := getattr(parameter.tied, "args", None):
                    other, factor, separation = args
                    parameter.tied = _tie(other, factor, separation * scale + (1 - factor) * offset)
        elif not isinstance(leaf, models.Const1D):  # p(x) = p(a λ + b), its terms constant first
            terms = parameters[::-1] if isinstance(leaf, models.Linear1D) else parameters
            if shift and any(term.fixed or term.bounds != (None, None) for term in terms):
                raise ValueError(
                    "A linear or polynomial background with a bound or a fixed term takes a fit against a length, "
                    "such as Angstrom: against km / s, each of its terms in Angstrom combines all of them."
                )
            a, b, values = 1 / scale, -shift / scale, [term.value for term in terms]
            for j, term in enumerate(terms):
                term.value = sum(values[i] * math.comb(i, j) * a**j * b ** (i - j) for i in range(j, len(terms)))
                term.bounds = tuple(None if bound is None else bound * a**j for bound in term.bounds)
    return model


def _viewer_fit(tools):
    """
    The data of the last IRIS fit on ``tools``, a Profile viewer's Fit tab (`glue_solar.fitters._fit`), of data in its
    collection, and the fit's model; raises why for none, for data that is not an IRIS raster window or stack, or for a
    Voigt line, of which irispy's ``maps_from_fit`` gives no velocity, width or intensity.
    """
    from astropy.modeling import models

    from glue_solar.fitters import GaussianConstantFitter, _leaves

    collection = tools.viewer.session.data_collection
    fits = [(data, model) for data, model in vars(tools).get("_iris_fits", {}).items() if data in collection]
    if not fits:
        raise ValueError(
            f"This viewer has no IRIS fit: fit a spectrum of a raster window with '{GaussianConstantFitter.label}', or "
            "another line on a constant, first."
        )
    data, model = max(fits, key=lambda fit: fit[1].meta["fitted"])
    analysis.check(data)
    if not model.meta["converged"]:  # its line may lie on noise, where every other spectrum's would then be sought
        raise ValueError(
            f"The last IRIS fit of {data.label} did not converge: fit a spectrum whose line is brighter, or another range."
        )
    if any(isinstance(leaf, models.Voigt1D) for leaf in _leaves(model)):
        raise ValueError(
            "A Voigt line fits single spectra only: fit with 'Moffat + constant', whose wings vary too, to fit every one."
        )
    return data, model


def _last_fit(data, model):
    """
    ``model``, the last IRIS fit of a spectrum of ``data`` (`_viewer_fit`), in Angstrom, the wavelength pixels within
    its range, the unit of the values it fits, whether they are DN / s, and the rest wavelength of ``data``; raises why
    for one the window cannot take.
    """
    from glue_solar.fitters import _leaves, roles

    meta, last = model.meta, f"The last IRIS fit of {data.label}"
    if meta["function"] == "sum":
        raise ValueError(f"{last} is of the sum of its spectra, which scales its amplitudes: fit their Mean or Median.")
    cid = data.main_components[0]
    rate = f"{cid.label} DN / s"
    if meta["attribute"] not in (cid.label, rate):
        raise ValueError(f"{last} is of {meta['attribute']}: fit its values, in DN or DN / s.")
    if meta["rest_wavelength"] is None and meta["x_unit"] == DopplerConverter.VELOCITY:
        raise ValueError(
            f"{last} is against {meta['x_unit']} from the viewer's reference data: make {data.label} the reference "
            "data and fit again."
        )
    try:
        scale, shift = _to_angstrom(meta["x_unit"], meta["rest_wavelength"])
    except (TypeError, ValueError):
        raise ValueError(
            f"{last} is against {meta['x_unit'] or 'pixels'}: fit against its wavelength, in a length such as "
            "Angstrom or in km / s."
        ) from None
    model = _in_angstrom(model, scale, shift)
    rest = rest_wavelength(data)
    if rest is None:
        raise ValueError(f"{data.label} has no rest wavelength: set one with 'Set rest wavelength…'.")
    low, high = np.multiply(meta["x_range"], scale) + shift
    crop, _ = analysis.window(data, (low, high), f"the range of the last IRIS fit, {low:.3f} to {high:.3f} Å")
    low, high = describe.wavelengths(data)[0][crop][[0, -1]]
    for index, leaf in enumerate(_leaves(model)):
        for name in [name for name, role in roles(leaf).items() if role == "center"]:
            center = getattr(model, name + (f"_{index}" if model.n_submodels > 1 else ""))
            # irispy's ``starts_from_model`` takes none, once the run began; one stopped at an end may be out by rounding
            if not low - 1e-6 <= center.value <= high + 1e-6:
                raise ValueError(
                    f"{last} has a line at {center.value:.3f} Å, outside the wavelengths fitted, {low:.3f} to "
                    f"{high:.3f} Å: fit again over a range with the line inside it."
                )
            center.value = np.clip(center.value, low, high)
            if center.bounds == (None, None) and not (center.fixed or center.tied):
                center.bounds = low, high  # else noise is fitted by a line far outside, flagged as good
    per_second = meta["attribute"] == rate
    # shortcut: the y unit is the attribute's own, glue's only choice for IRIS data; convert as x where it has others
    return model, crop, analysis.unit(data, per_second), per_second, rest


def _model_text(model):
    """``model``, a sum, as astropy prints each of its terms, and its fixed, tied and bounded parameters."""
    from glue_solar.fitters import _leaves

    parts = [" + ".join(map(repr, _leaves(model)))]
    for name in model.param_names:
        parameter = getattr(model, name)
        if parameter.fixed:
            parts.append(f"{name} fixed")
        elif parameter.tied:
            other, factor, offset = parameter.tied.args  # `glue_solar.fitters._tie`'s
            parts.append(f"{name} = {other} * {factor:.9g} + {offset:.9g}")
        else:
            bounds = zip((">=", "<="), parameter.bounds)
            parts += [f"{name} {side} {bound:.9g}" for side, bound in bounds if bound is not None]
    return "; ".join(parts)


def _fit_maps(data, model, crop, unit, per_second, rest, progress):
    """
    ``model`` fitted from irispy's ``starts_from_model`` to every spectrum of ``data`` at ``crop``, in ``unit``, with a
    usable sample per free parameter, as `glue_solar.fitters.GaussianConstantFitter.fit` needs, a slab of steps, or of
    a stack's whole scans, at a time (`~glue_solar.sources.analysis.slab_rows`), on dask's processes, and irispy's
    ``maps_from_fit`` of it about ``rest``, without the residual cube: a dataset of its maps, with ``<name> error``
    where irispy gives one, or None once ``progress`` is canceled; on any thread.
    """
    import dask.multiprocessing
    from irispy.utils.fitting import maps_from_fit, starts_from_model

    from astropy.modeling.fitting import TRFLSQFitter, parallel_fit_dask

    wavelengths = describe.wavelengths(data)[0][crop]
    free = sum(not (model.fixed[name] or model.tied[name]) for name in model.param_names)
    # processes, as the fits on threads hold the GIL, slower than on one; one pool a run, as one takes 1.4 s to start;
    # a chunk a task, as dask's default of six a task leaves all but a sixth of a call's chunks' processes idle
    pool = ProcessPoolExecutor(mp_context=dask.multiprocessing.get_context())
    scheduler = partial(dask.multiprocessing.get, callbacks=[progress.callbacks], pool=pool, chunksize=1)
    maps = {}
    try:
        # a slab at a time, as the moments: a whole scan's starts, fits and maps took 4 GB on a Si IV window; a stack's
        # scans together where a slab holds several, as a call of one small scan has too few chunks for the processes
        for rows in analysis.slab_rows(data, crop, scans=True):
            values, _, saturated = analysis.read(data, rows, crop, per_second)
            cube = analysis.cube(data, values, rows, crop, unit, saturated)
            cube.mask[(~cube.mask).sum(-1) < free] = True  # as the Profile fit refuses them
            # masked samples, missing or saturated, a lower bound only, left out as NaN by filter_non_finite
            spectra = np.where(cube.mask, np.nan, values)
            fitter = TRFLSQFitter(calc_uncertainties=True)
            # astropy sends each chunk the slab's starts whole (ParameterContainer); chunks over its 500 fits idle processes
            fitted = parallel_fit_dask(
                model=starts_from_model(model, cube),  # in Angstrom and unit, as `_last_fit` gives it
                fitter=fitter,
                data=spectra,
                data_unit=unit,
                fitting_axes=values.ndim - 1,
                world=(wavelengths * u.AA,),
                # irispy's errors and quality, its bounds active included; all of it, a C II window took 6.5 GB
                fit_info=("param_cov", "success", "active_mask"),
                scheduler=scheduler,
                fitter_kwargs={"filter_non_finite": True},
            )
            parts = maps_from_fit(fitted, cube, fitter=fitter, rest_wavelength=rest * u.AA, residual=False)
            for name, part in parts.items():
                error = None if part.uncertainty is None else part.uncertainty.array
                maps.setdefault(name, []).append((part.data, error, part.unit))
    except _Canceled:
        return None
    finally:
        pool.shutdown(cancel_futures=True)
        progress.ended = True
    if progress.canceled:
        return None
    fit = analysis.dataset(data, f"{data.label} fit {rest}")
    fit.meta.update(
        fit_rest_wavelength=rest,
        fit_range=(float(wavelengths[0]), float(wavelengths[-1])),
        fit_model=_model_text(model),
    )
    # each line's maps first, as glue shows a dataset's first, then irispy's quality, then the parameters
    for name in sorted(maps, key=lambda name: name in model.param_names):
        values, errors, units = zip(*maps[name], strict=True)
        units = str(units[0])
        fit.add_component(Component(np.concatenate(values).reshape(data.shape[:-1]), units=units), name)
        if any(error is not None for error in errors):  # irispy gives none to a slab of missing spectra only
            errors = [np.full(np.shape(v), np.nan) if e is None else e for v, e in zip(values, errors, strict=True)]
            fit.add_component(Component(np.concatenate(errors).reshape(data.shape[:-1]), units=units), f"{name} error")
    return analysis.with_times(fit, data)


def _shown(dialog, progress):
    """Show ``progress`` on ``dialog`` until its run ends."""
    if progress.ended:
        dialog.deleteLater()
    elif progress.total and not dialog.wasCanceled():
        dialog.setMaximum(progress.total)
        dialog.setValue(progress.done)


def _check_running(data):
    """Raise why ``data`` has its line fit maps being computed: one run a dataset, each with its process pool."""
    if any(worker.func is _fit_maps and worker.args[0] is data for worker in _RUNNING):
        raise ValueError(f"The line fit maps of {data.label} are being computed.")


@messagebox_on_error("Could not fit the line maps")
def _fit_every_spectrum(tools, *_):
    """
    Add `_fit_maps` of the last IRIS fit on ``tools`` (`_viewer_fit`), fitted in the background (`analysis.start`) while
    a progress dialog shows the tasks done, its Cancel stopping the run, and open the first line's intensity, velocity
    and width.
    """
    from glue_solar.fitters import _leaves, roles

    data, model = _viewer_fit(tools)
    _check_running(data)
    model, crop, unit, per_second, rest = _last_fit(data, model)
    data_collection = tools.viewer.session.data_collection
    progress = _Progress(len(analysis.slab_rows(data, crop, scans=True)))
    text = f"Fitting every spectrum of {data.label}…"
    dialog = QtWidgets.QProgressDialog(text, "Cancel", 0, 0, _application(data_collection))
    dialog.canceled.connect(progress.cancel)
    tools.viewer.session.application.destroyed.connect(progress.cancel)  # its window closed, or another session's opened
    timer = QtCore.QTimer(dialog, interval=100)
    timer.timeout.connect(partial(_shown, dialog, progress))
    timer.start()
    dialog.show()  # at once
    title = "Could not fit the line maps"
    line = next((index for index, leaf in enumerate(_leaves(model)) if roles(leaf)), None)
    names = [f"{name}_{line}" for name in ("integrated_intensity", "velocity", "fwhm_velocity")]
    view = True if line is None else names  # irispy's names; of a background alone its first map
    analysis.start(
        data_collection, text, title, _fit_maps, data, model, crop, unit, per_second, rest, progress, view=view
    )


def _refresh(tools):
    """'Fit every spectrum' on ``tools``, enabled where `_viewer_fit` takes the viewer's fit, else saying why."""
    try:
        data, _ = _viewer_fit(tools)
        enabled, tip = True, f"Fit every spectrum of {data.label} with this viewer's last IRIS fit"
    except ValueError as exc:
        enabled, tip = False, str(exc)
    tools.button_fit_every.setEnabled(enabled)
    tools.button_fit_every.setToolTip(tip)


class _Outdated(HubListener):
    """
    Takes the curve of the fit on ``tools`` away once a spectrum it took (`glue_solar.fitters._fit`) changes, as where
    the point moves, and says so over its report, which stays to be copied.
    """

    NOTE = "The spectrum has changed since this fit:"

    def __init__(self, tools):
        self.tools, hub = tools, tools.viewer.session.hub
        hub.subscribe(self, ComputationEndedMessage, handler=self.check, filter=self._of_fit)
        tools.viewer.window_closed.connect(lambda: hub.unsubscribe_all(self))

    def _of_fit(self, message):
        return message.sender in self.tools._fitted

    def check(self, message=None):
        fitted = self.tools._fitted
        for layer in self.tools.viewer.layers:
            if layer not in fitted or not layer.state.visible:
                continue
            now = layer.state._profile_cache
            if now is None and message is None:  # emptied by glue as the point moved: this comes back once computed
                layer._worker.work_queue.put(False)
            elif now is not None and not all(map(partial(np.array_equal, equal_nan=True), fitted[layer], now)):
                break
        else:
            return
        self.tools._clear_fit()
        self.tools.canvas.draw_idle()
        log = self.tools.ui.text_log
        if log.toPlainText() and not log.toPlainText().startswith(self.NOTE):
            QtGui.QTextCursor(log.document()).insertHtml(f"<i>{self.NOTE}</i><br>")


_original_enable = ProfileTools.enable


def _enable(self):
    """glue-qt's Fit tab, with 'Fit every spectrum' beside Fit, as glue-qt has no hook for a fitter's actions."""
    _original_enable(self)
    button = self.button_fit_every = QtWidgets.QToolButton(text="Fit every spectrum")
    button.clicked.connect(partial(_fit_every_spectrum, self))
    row = next(row for row in self.ui.findChildren(QtWidgets.QHBoxLayout) if row.indexOf(self.ui.button_fit) >= 0)
    row.insertWidget(row.indexOf(self.ui.button_fit) + 1, button)
    self._fitted, self._outdated = {}, _Outdated(self)  # the hub holds its listeners weakly
    _refresh(self)


_original_report_fit = ProfileTools._report_fit


def _report_fit(self, report):
    """
    glue-qt's report of a fit, on the main thread once it ends, a failed one's reason alone, wrapped, not the traceback,
    which glue-qt gives on one long line, and no curve of the fit before; then 'Fit every spectrum' following it.
    """
    failed = report.startswith("Error during fitting:")
    if failed:
        kind, _, reason = report.strip().rpartition("\n\n")[2].partition(": ")  # the last entry of the traceback
        report = f"Error during fitting: {html.escape(reason or kind)}"
        self._clear_fit()
    self.ui.text_log.setLineWrapMode(QtWidgets.QTextEdit.WidgetWidth if failed else QtWidgets.QTextEdit.NoWrap)
    _original_report_fit(self, report)
    QtCore.QTimer.singleShot(0, self._outdated.check)  # once drawn: a spectrum may have changed as it was fitted
    _refresh(self)


ProfileTools.enable = _enable
ProfileTools._report_fit = _report_fit
