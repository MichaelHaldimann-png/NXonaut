<p align="center"><img src="assets/readme/hero.webp" alt="NXonaut" /></p>

## Install in 5 steps

<p align="center">
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/releases/latest/download/nxonaut.mcpb"><img src="assets/readme/step-1.webp" width="260" alt="Step 1: download the NXonaut file (nxonaut.mcpb)" /></a>
  <img src="assets/readme/step-2.webp" width="260" alt="Step 2: in Claude Desktop, open Settings, then Extensions" />
  <img src="assets/readme/step-3.webp" width="260" alt="Step 3: drag the file into the window and click Install" />
  <img src="assets/readme/step-4.webp" width="260" alt="Step 4: restart Claude and NX; the NXonaut panel in NX says Ready" />
  <img src="assets/readme/step-5.webp" width="524" alt="Step 5: ask Claude, for example: Model a gearbox shaft with a production drawing" />
</p>

No panel in NX, Claude Code or another client: [Install](install.md).

## Made with one sentence each

<p align="center">
  <a href="examples/#an-alloy-car-rim-in-two-colour-schemes"><img src="assets/readme/tile-alloy-rim.webp" width="392" alt="Alloy car rim and its production drawing" /></a>
  <a href="examples/#a-spur-gearbox-assembly-with-an-exploded-view"><img src="assets/readme/tile-gearbox.webp" width="392" alt="Exploded spur gearbox and its assembly drawing" /></a>
  <a href="examples/#a-red-road-bike-frame"><img src="assets/readme/tile-bike-frame.webp" width="392" alt="Red road bike frame and its welding drawing" /></a>
  <a href="examples/#a-gearbox-shaft-with-a-production-drawing"><img src="assets/readme/tile-shaft.webp" width="392" alt="Gearbox shaft and its production drawing" /></a>
  <a href="examples/#a-workbench-assembly-from-aluminium-slot-profiles"><img src="assets/readme/tile-workbench.webp" width="392" alt="Workbench and its assembly drawing" /></a>
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512. Click a picture for the prompt and the drawing.</sub>
</p>

## About NXonaut

Community MCP server for Siemens NX, built first for Claude (Claude Desktop and Claude
Code) and open to any MCP client (Codex, Cursor and others): let an AI assistant model, inspect and draw in NX on Windows: parts, sketches, curves, features,
synchronous edits and body repair, freeform surfaces, sheet metal, assemblies
(arrangements, clearance sets, weight and centre of gravity), motion, topology
optimization and strength checks, measurements and surface analysis, drawings, part
families, Knowledge Fusion rules, render materials and decals, and exports (STEP, PDF,
DXF/DWG and more). You keep working in NX while the agent works next to you.

> NXonaut is a community project. It is **not affiliated with or endorsed by Siemens**
> and contains no Siemens software; Siemens, NX and NXOpen are trademarks of Siemens.
> You need your own licensed NX installation.

NXonaut is developed and maintained by
**[Michael Haldimann](https://github.com/MichaelHaldimann-png)**. It is built on
[skyf0l/siemens-nx-mcp](https://github.com/skyf0l/siemens-nx-mcp) and other MIT projects,
see [Credits](credits.md).

**Updated weekly.** Once a week, new open-source NX MCP work on GitHub is reviewed; what is
useful and under a compatible licence (MIT, BSD, Apache 2.0) is merged in, with its
licence kept in [licenses/](https://github.com/MichaelHaldimann-png/NXonaut/blob/master/licenses/) and its authors added to the credits.

The Python package and program keep the upstream name
`nx-mcp` so that upstream changes can still be merged.

Tested on NX 2406; NX 2412 to 2606 are expected to work (see
[Supported NX versions](nx-versions.md)). The full list of tools is in
[Tools](tools.md).
