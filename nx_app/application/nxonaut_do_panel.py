# nx: threaded
"""The NXonaut ribbon button "Show or Hide Panel": nx_mcp/host/buttons.py, run by journals/button.py."""

import os
import runpy

runpy.run_path(
    os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "journals", "button.py"
    ),
    init_globals={"BUTTON": "panel"},
)
