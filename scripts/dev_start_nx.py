r"""Start graphical NX detached, optionally with a user directory for startup apps.

Development helper for fully automatic live testing: NX loads applications
from <UGII_USER_DIR>/startup at launch, so no journal has to be played by hand.

    python scripts/dev_start_nx.py --user-dir C:\path\to\nx_user_dir
    python scripts/dev_start_nx.py --wait 120   # wait until NX shows its main window
    python scripts/dev_start_nx.py --nx-root "C:\Program Files\Siemens\NX2406"

Which NX: --nx-root, else UGII_BASE_DIR, else the installations Windows knows
(HKLM\SOFTWARE\Siemens\NX*, Siemens NX uninstall entries, <Program Files>\Siemens\NX*
folders), each a folder with NXBIN\ugraf.exe. With several, the one matching
UGII_VERSION (e.g. v2406) wins, else the newest; the script prints which one it
starts and NX gets UGII_BASE_DIR set to it.

NX inherits this environment: NX_MCP_WORKSPACE if set (else the hosts use
<home>/NX_MCP_WORKSPACE, like the sidecar); --env NX_MCP_WORKSPACE=... overrides it.
Without --user-dir no startup app loads; play nx_app/journals/start.py instead.
NX runs in <workspace>/.nx-mcp/nx-cwd: it writes scratch files to its working directory
(udf_database.txt and dbc_udf_ascii.def when the hole and thread library loads), which
then stay out of the checkout.
"""

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from nx_mcp.nx_launch import (  # noqa: E402  (re-exported: tests/test_dev_start_nx.py)
    Install,
    choose,
    find_installs,
    folder_installs,
    has_ugraf,
    newest,
    registry_installs,
    release_of,
    resolve_nx_root,
)

__all__ = [
    "Install",
    "choose",
    "find_installs",
    "folder_installs",
    "has_ugraf",
    "newest",
    "registry_installs",
    "release_of",
    "resolve_nx_root",
]


def nx_pids() -> list[int]:
    out = subprocess.run(
        ["tasklist", "/FI", "IMAGENAME eq ugraf.exe", "/FO", "CSV", "/NH"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    return [int(line.split(",")[1].strip('"')) for line in out.splitlines() if "ugraf.exe" in line]


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--user-dir", type=Path, help="UGII_USER_DIR for this NX session")
    parser.add_argument("--env", action="append", default=[], help="extra NAME=VALUE")
    parser.add_argument("--wait", type=float, default=90, help="seconds to wait for the NX process")
    parser.add_argument(
        "--nx-root", type=Path, help="NX installation folder (default: found automatically)"
    )
    args = parser.parse_args()
    if nx_pids():
        print(f"NX is already running: {nx_pids()}")
        return 1
    try:
        base, line = resolve_nx_root(args.nx_root, dict(os.environ))
    except LookupError as exc:
        print(exc)
        return 2
    print(line)
    env = dict(os.environ)
    env["UGII_BASE_DIR"] = str(base)  # NX's own files come from the same installation.
    if args.user_dir:
        env["UGII_USER_DIR"] = str(args.user_dir.resolve())
    for item in args.env:
        name, _, value = item.partition("=")
        env[name] = value
    workspace = Path(env.get("NX_MCP_WORKSPACE") or Path.home() / "NX_MCP_WORKSPACE")
    cwd = workspace / ".nx-mcp" / "nx-cwd"
    cwd.mkdir(parents=True, exist_ok=True)
    flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [str(base / "NXBIN" / "ugraf.exe")],
        env=env,
        cwd=cwd,
        creationflags=flags,
        close_fds=True,
    )
    deadline = time.monotonic() + args.wait
    while time.monotonic() < deadline:
        if nx_pids():
            print(
                f"NX started: pid {nx_pids()[0]}"
                + (f", UGII_USER_DIR={env['UGII_USER_DIR']}" if args.user_dir else "")
            )
            return 0
        time.sleep(1)
    print("NX did not start in time")
    return 2


if __name__ == "__main__":
    sys.exit(main())
