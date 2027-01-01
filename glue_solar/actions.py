"""
The data actions, entries of a dataset's right-click menu: what registers one (`layer_action`), those that take a
dataset (`actions_on`, by their guards, `takes`), and the glue window they act in (`application`).
"""

from functools import partial, wraps

from glue_qt.app.layer_tree_widget import LayerAction
from glue_qt.config import layer_action as glue_layer_action
from qtpy import QtWidgets

from glue_solar.glue_patches import APPLIES_PATCHED


def application(data_collection):
    """The glue window of ``data_collection``, or None, as once it closed, which glue-qt marks by its ``app``."""
    windows = [w for w in QtWidgets.QApplication.topLevelWidgets() if getattr(w, "app", None) is not None]
    return next((window for window in windows if getattr(window, "data_collection", None) is data_collection), None)


def refresh_layer_actions(data_collection):
    """
    Show the right-click entries of the glue window of ``data_collection`` that take its selection now, and hide the
    others: glue-qt does so when the selection changes only, so a run that changes its own guard, as 'IRIS: radiometric
    calibration' does, left its entry offered.
    """
    app = application(data_collection)
    for action in [] if app is None else app.findChildren(LayerAction):
        action.update_enabled()


def takes(check, *args, **kwargs):
    """
    Whether ``check``, the guard an entry's run calls too, takes these arguments, raising no ValueError: also
    true for any other error, so that running the entry shows it in the entry's own error box.
    """
    try:
        check(*args, **kwargs)
    except ValueError:  # the guard's refusal
        return False
    except Exception:  # noqa: BLE001 - a fault, not a refusal
        return True
    return True


def layer_action(label, check, **kwargs):
    """
    glue-qt's ``layer_action``, shown only where ``check``, the action's own guard, takes the selection: the layer, or
    the layers of an action not ``single``; the entries are refreshed for the selection once it returns
    (`refresh_layer_actions`).
    """
    applies = partial(takes, check)

    def adder(func):
        @wraps(func)
        def run(selection, data_collection):
            func(selection, data_collection)
            refresh_layer_actions(data_collection)

        run.applies = applies
        if APPLIES_PATCHED:  # glue-qt's takes no ``applies``
            return glue_layer_action(label, **kwargs)(run)
        return glue_layer_action(label, applies=applies, **kwargs)(run)

    return adder


def actions_on(data):
    """glue-solar's right-click entries of one dataset, as glue-qt keeps them, that take ``data``."""
    ours = (item for item in glue_layer_action if item.single and hasattr(item.callback, "applies"))
    return [item for item in ours if item.callback.applies(data)]
