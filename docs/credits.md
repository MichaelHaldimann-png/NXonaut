# Credits

NXonaut is developed and maintained by
**[Michael Haldimann](https://github.com/MichaelHaldimann-png)**. Added in NXonaut, among
others: the design rules, several NX windows at once, the per-part change log, native
features from a STEP body, FEM analysis, the Claude Desktop extension and Claude Code
plugin, automatic start in NX, error reports and this website.

## Built on

NXonaut started from these MIT-licensed projects. Their licence texts are in
[licenses/](https://github.com/MichaelHaldimann-png/NXonaut/blob/master/licenses/), and their commits are kept in this repository's history.

| Project | Author | What NXonaut takes from it |
| --- | --- | --- |
| [skyf0l/siemens-nx-mcp](https://github.com/skyf0l/siemens-nx-mcp) | skyf0l and the NX MCP contributors | The base: the server, the in-NX host and panel, most catalogue tools, tests and acceptance scenarios |
| [DreamEnding/NX_MCP](https://github.com/DreamEnding/NX_MCP) | DreamEnding and the NX MCP contributors | The original NX MCP; the independent STEP check (`scripts/validate_step.py`) |
| [xuio/NX_MCP](https://github.com/xuio/NX_MCP) | xuio | Fork of DreamEnding/NX_MCP, also part of the base |
| [LT60/nx-agent](https://github.com/LT60/nx-agent) | Liu Tang | The idea and design of `.prt` snapshots and rollback (`nx_create_snapshot`, `nx_restore_snapshot`) |

Thank you to all of them.

## License

MIT, see [LICENSE](https://github.com/MichaelHaldimann-png/NXonaut/blob/master/LICENSE). The original copyright notices are kept there and in
[licenses/](https://github.com/MichaelHaldimann-png/NXonaut/blob/master/licenses/).
