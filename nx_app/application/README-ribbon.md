# NXonaut tab in NX

`startup/nxonaut.men` defines the **NXonaut** menu and `startup/nxonaut.rtb` the
**NXonaut** ribbon tab. NX reads both at start from `UGII_USER_DIR`, which the Claude
Desktop extension points at this `nx_app` folder (**Start with NX**).

- **Start NXonaut** plays `application/nxonaut_start.py`, which runs `journals/start.py`:
  it starts the bridge, or reports that it already runs.
- Every other button plays `application/nxonaut_do_<name>.py`, which runs
  `journals/button.py`: it starts the bridge when needed and hands the task to
  `src/nx_mcp/host/buttons.py`. What each button does: `docs/nx-buttons.md`.

A new button needs an entry in `buttons.BUTTONS`, the `.men` and the `.rtb`, its
`nxonaut_do_<name>.py` and its icon (`.bmp`, `.png`, 32 and 16 pixels);
`tests/host/test_buttons.py` checks that they agree.

When a site launcher sets `UGII_USER_DIR` and `UGII_GROUP_DIR` itself, playing
**Start NXonaut.py** once copies these files and a loader (`startup/nxonaut_autostart.py`)
into that launcher's personal `UGII_USER_DIR`; delete the `nxonaut*` files there to undo it.
