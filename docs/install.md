# Install

## Claude Desktop (easiest)

1. **Download** [nxonaut.mcpb](https://github.com/MichaelHaldimann-png/NXonaut/releases/latest/download/nxonaut.mcpb).
2. In Claude Desktop, open **Settings > Extensions**.
3. **Drag the file into the window** (a double-click on the file works too) and click
   **Install**. Leave **Workspace folder** empty: NXonaut then uses
   `C:\Users\<you>\NX_MCP_WORKSPACE`. If **Save** stays grey, switch **Start with NX**
   off and on once.
4. **Restart Claude Desktop and NX.** The small **NX MCP** panel appears in NX and says
   *Ready*. If it does not, press **Alt+F8** in NX, type the full path
   `C:\Users\<you>\NX_MCP_WORKSPACE\Start NXonaut.py` and click **Run**.
5. **Ask Claude.**

If dragging does nothing: **Settings > Extensions > Advanced settings > Install
Extension…** and pick the file.

For example: *"Create a 100 x 60 x 10 mm plate with four 6.6 mm holes
10 mm from the edges, and show me a picture."*

## Claude Code (plugin)

Needs [uv](https://docs.astral.sh/uv/) (`winget install astral-sh.uv`). In Claude Code:

```text
/plugin install nxonaut --marketplace MichaelHaldimann-png/nxonaut
```

On older Claude Code versions: `/plugin marketplace add MichaelHaldimann-png/NXonaut`,
then `/plugin install nxonaut@nxonaut`. In NX, press **Alt+F8** and play
`Start NXonaut.py` from your workspace folder (written when the server first starts).
Some NX calls take a minute or more: set the `MCP_TOOL_TIMEOUT` environment variable to
`300000` if Claude Code gives up too early.

## Manual install

For other MCP clients (Codex, Cursor and others) and for development.

You need Git and Python 3.10 or newer:

```powershell
git clone https://github.com/MichaelHaldimann-png/NXonaut.git
cd NXonaut
python -m venv .venv
.venv\Scripts\pip install -e .
```

Point your MCP client at `.venv\Scripts\nx-mcp.exe`, for example in Codex:
`codex mcp add nx -- "C:\path\to\NXonaut\.venv\Scripts\nx-mcp.exe"`, or in
`claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "nx": { "command": "C:\\path\\to\\NXonaut\\.venv\\Scripts\\nx-mcp.exe" }
  }
}
```

In NX, play `nx_app\journals\start.py` with **Alt+F8**, or let NX start it by itself:
`setx UGII_USER_DIR "C:\path\to\NXonaut\nx_app"` (if you already use
`UGII_USER_DIR`, add the `nx_app` folder to `custom_dirs.dat` instead).
