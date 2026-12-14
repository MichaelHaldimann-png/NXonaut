# Settings

Set these in the client's server entry (`claude mcp add ... -e NAME=value`, or `env` in
Codex), and for NX where noted.

| Variable | Use |
| --- | --- |
| `NX_MCP_WORKSPACE` | Another workspace folder. Set the same value for NX and the client |
| `NX_MCP_SURFACE` | `full` shows every NX tool to the client directly (more context, fewer steps); default `agent` |
| `NXONAUT_RULES_PROFILE` | Engineering standards Claude follows: `ISO` (default), `CH`, `DE` or `US`. `"profile"` in `<workspace>/nxonaut-rules.json` wins, and that file's own rules come on top |
| `NX_MCP_AUTOSAVE` | For NX: minutes between automatic saves of the parts NXonaut created itself (default `2`; `0` or `off`: never). Your own parts are never saved automatically. Undo goes back to the last autosave, not past it |
| `NX_MCP_DRAWING_REFRESH` | For NX: `each` updates a part's drawing views, parts lists and callouts after every model step again. By default they update at the next drawing call, batch, save or export (on a large assembly drawing the update took about a minute per step) |
| `NXONAUT_ERROR_REPORTS` | `on` or `off`: anonymous error reports (see [Error reports](error-reports.md)); off by default |
| `NXONAUT_ALLOW_SCRIPTS` | `0` turns off `nx_run_journal` (Claude's own NX Open scripts; on by default). Set it for the client and NX, or put `{"allow_scripts": false}` in `<workspace>/.nxonaut/config.json`, which both read |
| `NXONAUT_UPDATE_CHECK` | `off`: no daily look at GitHub for a newer NXonaut release (one anonymous request; the panel shows a line when there is one) |
| `NX_MCP_BRIDGE_DESCRIPTOR` | Only for a non-standard setup: the bridge file NX writes (for NX, `NX_MCP_UI_DESCRIPTOR` sets where it writes it) |
