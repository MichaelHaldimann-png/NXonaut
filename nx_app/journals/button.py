# nx: threaded
"""Run by the task buttons of the NXonaut ribbon tab (nx_app/application/nxonaut_do_*.py).

``BUTTON`` (set by the button's file) names the task in nx_mcp/host/buttons.py. Starts the
bridge first when it is not running. Line 1 keeps the code in NX's main Python interpreter,
where the running host is (see start.py).
"""

import importlib.util
import sys
from pathlib import Path

NAME = "nx_mcp_startup"  # The bootstrap registers itself under this name.
BOOTSTRAP = Path(__file__).resolve().parents[1] / "startup" / "nx_mcp_startup.py"


def bootstrap():
    """The bootstrap already loaded in this NX, else a fresh one from this installation."""
    module = sys.modules.get(NAME)
    if module is None:
        spec = importlib.util.spec_from_file_location(NAME, BOOTSTRAP)
        module = importlib.util.module_from_spec(spec)
        sys.modules[NAME] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[NAME]
            raise
    return module


def main(button):
    press = getattr(bootstrap(), "press", None)
    if press is None:  # NX loaded the bootstrap before NXonaut was updated
        raise RuntimeError("This NX still runs an older NXonaut: restart NX to use its buttons.")
    print(press(button))


main(globals()["BUTTON"])
