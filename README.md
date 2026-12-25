<h1 align="center"><img src="docs/assets/readme/hero.webp" width="900" alt="NXonaut: tell Claude what you need, it models and draws it in Siemens NX" /></h1>

<p align="center">
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/releases/latest/download/nxonaut.mcpb"><img src="docs/assets/readme/button.webp" width="260" alt="Download NXonaut for Windows" /></a>
  <br /><sub>Free and open source · needs <a href="https://claude.com/download">Claude Desktop</a> and your own Siemens NX</sub>
</p>

<p align="center">
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/releases/latest"><img src="https://img.shields.io/github/v/release/MichaelHaldimann-png/NXonaut?label=release&labelColor=0b1020&color=33468f" alt="Latest release" /></a>
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/graphs/commit-activity"><img src="https://img.shields.io/github/commit-activity/m/MichaelHaldimann-png/NXonaut?label=commits&labelColor=0b1020&color=33468f" alt="Commits per month" /></a>
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/commits/master"><img src="https://img.shields.io/github/last-commit/MichaelHaldimann-png/NXonaut?label=last%20commit&labelColor=0b1020&color=33468f" alt="Last commit" /></a>
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/stargazers"><img src="https://img.shields.io/github/stars/MichaelHaldimann-png/NXonaut?style=flat&label=stars&labelColor=0b1020&color=33468f" alt="Stars" /></a>
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/blob/master/LICENSE"><img src="https://img.shields.io/github/license/MichaelHaldimann-png/NXonaut?label=licence&labelColor=0b1020&color=33468f" alt="MIT licence" /></a>
</p>

<p align="center">Developed and maintained by <a href="https://github.com/MichaelHaldimann-png"><b>Michael Haldimann</b></a></p>

<p align="center">
  <img src="docs/assets/readme/demo-brake-disc.webp" width="720" alt="Animation: a motorcycle brake disc grows feature by feature with its NX feature tree and fully constrained sketches; changing the outer diameter from 320 to 300 mm moves the ring and all 96 holes" />
  <br /><sub>One prompt, a native NX part: 7 fully constrained sketches, 35 named dimensions. Change one value and the part follows.</sub>
</p>

## Install in 5 steps

<p align="center">
  <a href="https://github.com/MichaelHaldimann-png/NXonaut/releases/latest/download/nxonaut.mcpb"><img src="docs/assets/readme/step-1.webp" width="260" alt="Step 1: download the NXonaut file (nxonaut.mcpb)" /></a>
  <img src="docs/assets/readme/step-2.webp" width="260" alt="Step 2: in Claude Desktop, open Settings, then Extensions" />
  <img src="docs/assets/readme/step-3.webp" width="260" alt="Step 3: drag the file into the window and click Install" />
  <img src="docs/assets/readme/step-4.webp" width="260" alt="Step 4: restart Claude and NX; the NXonaut panel in NX says Ready" />
  <img src="docs/assets/readme/step-5.webp" width="524" alt="Step 5: ask Claude, for example: Model a gearbox shaft with a production drawing" />
  <br /><sub>NXonaut then has <b>its own tab in the NX ribbon</b>, next to Home and Assemblies, with a start button.</sub>
</p>

<details>
<summary><b>No panel in NX, or using Claude Code?</b></summary>
<br />

- **No panel in NX:** press **Alt+F8**, type
  `C:\Users\<you>\NX_MCP_WORKSPACE\Start NXonaut.py` and click **Run**.
- **Settings when installing:** leave **Workspace folder** empty. If **Save** stays grey,
  switch **Start with NX** off and on once.
- **Claude Code:** `/plugin install nxonaut --marketplace MichaelHaldimann-png/nxonaut`
  (needs [uv](https://docs.astral.sh/uv/)).
- **Codex, Cursor and others:** [manual install](docs/install.md#manual-install).
- Whole tasks with one click in NX, without Claude: [buttons in NX](docs/nx-buttons.md).
- Anything else: [troubleshooting](docs/troubleshooting.md).

</details>

## Made with one sentence each

<p align="center">
  <a href="docs/examples.md#an-alloy-car-rim-in-two-colour-schemes"><img src="docs/assets/readme/tile-alloy-rim.webp" width="392" alt="Alloy car rim and its production drawing" /></a>
  <a href="docs/examples.md#a-spur-gearbox-assembly-with-an-exploded-view"><img src="docs/assets/readme/tile-gearbox.webp" width="392" alt="Exploded spur gearbox and its assembly drawing" /></a>
  <a href="docs/examples.md#a-red-road-bike-frame"><img src="docs/assets/readme/tile-bike-frame.webp" width="392" alt="Red road bike frame and its welding drawing" /></a>
  <a href="docs/examples.md#a-gearbox-shaft-with-a-production-drawing"><img src="docs/assets/readme/tile-shaft.webp" width="392" alt="Gearbox shaft and its production drawing" /></a>
  <a href="docs/examples.md#a-workbench-assembly-from-aluminium-slot-profiles"><img src="docs/assets/readme/tile-workbench.webp" width="392" alt="Workbench and its assembly drawing" /></a>
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512. Click a picture for the prompt and the drawing.</sub>
</p>

## Features

About 290 tools; *(experimental)* = built, not yet confirmed on live NX.

- **Assemblies with constraints:** components, touch/align/distance/concentric constraints, patterns, mirrors, reference sets, WAVE links, arrangements, explosions and animation, clearance checks, assembly cut
- **Production drawings:** sheets, base/projected/section/detail/broken views, dimensions, fits, GD&T, surface finish and weld symbols, hatching, centre lines, balloons, parts lists, title block, PDF/DXF/DWG export
- **Standards built in:** ISO, CH, DE, US rule profiles; fits, general tolerances, manufacturing-process checks; own rule file
- **Several NX windows at once:** routing between NX sessions
- **Safety:** undo per call, checkpoints, preview; refuses the engineer's parts unless allowed; workspace-only files
- **Topology optimisation**
- **Gears and machine parts in one call:** spur, helical, internal and bevel gears, racks, sprockets, V-belt pulleys, bearing blocks
- **FEM:** Simcenter/Nastran analysis of one part under forces, with a stress picture (needs your own Simcenter licence)
- **FreeCAD import and export:** `.FCStd` files with their feature tree, both ways *(experimental)*
- **Reverse engineering:** STEP file or body to native NX features
- **Per-part change log** *(experimental)*
- **Custom NX Open scripts** with undo and guard

<details>
<summary><b>All features</b></summary>
<br />

- **Sketches:** lines, arcs, splines, constraints, dimensions, projection, fully-constrained check
- **Part modelling:** extrude (offset, draft), revolve, sweep, loft, hole, thread, blend, chamfer, shell, draft, rib, pattern, mirror, boolean, datums, expressions, materials, feature edit and order
- **Freeform surfaces:** bridge, mesh, N-sided, offset, sew, trim, thicken, law and conic curves
- **Sheet metal:** flanges, unbend/rebend, flat pattern, bend list, defaults
- **Motion:** motion sweep on assembly constraints; joints *(experimental)*
- **Inspection:** distance, angle, mass, inertia, wall thickness, interference, continuity, surface analysis, reports
- **Rendering:** true shading, visual materials, lighting, camera, screenshots, decals
- **Files:** STEP, Parasolid, IGES, JT, STL export; import; whole folders converted in one call, FreeCAD files too *(experimental)*; part families, attributes, Knowledge Fusion rules
- **Session:** batches of calls, NX panel with Auto / Ask-me-first mode
- **Experimental:** part variants from a table of values (CSV) with size and mass comparison, bill of materials, standard parts (ISO screws, nuts, washers), snapshots, mesh measuring, auto-dimensioned views, licence borrowing

Full list: [tools](docs/tools.md), [test status](docs/capability-matrix.md).

Keywords: Siemens NX, NX Open, NXOpen Python, MCP server, Model Context Protocol, Claude,
Claude Desktop, Claude Code, AI CAD automation, CAD agent, parametric modelling,
technical drawings.

</details>

**Your parts stay yours:** Claude only changes parts it made, or parts you allow on the
panel, and only uses files in the workspace folder.

**More:** [working together in NX](docs/working-in-nx.md) ·
[engineering rules](docs/engineering-rules.md) · [custom scripts](docs/custom-scripts.md) ·
[settings](docs/settings.md) · [NX versions](docs/nx-versions.md)

## Roadmap

| ✅ Just shipped | 🛠️ In progress |
| :-- | :-- |
| **Gears, racks, sprockets, pulleys and bearing blocks in one call** | FreeCAD to NX and back, with the feature tree |
| FEM with Simcenter/Nastran: forces, stress picture | Part variants from parameters |
| Linkages that move as a whole, with collision check | FEM with pressure and gravity |
| O-ring grooves, undercuts, T-slots | Section views for keyways in drawings |
| Whole parts, assemblies and drawings in one step | |
| One-click buttons in the NXonaut tab *(experimental)* | |

## Bugs and feedback

I build NXonaut alongside my own work in NX, and I can only test it on the NX I have.
So if something breaks on your setup, I want to hear about it.

- Open an [issue](https://github.com/MichaelHaldimann-png/NXonaut/issues/new/choose)
  and tell me what you tried and what NX did. A short note is fine.
- If you like, turn on anonymous error reports (`python -m nx_mcp.error_reports ask`).
  They are off until you say yes, and they never contain part names, paths or geometry.
  [What gets sent](docs/error-reports.md).

Reports and issues end up on the list for the weekly build. Once a fix is in, it ships
with the next release, so what you report really does come back to you fixed.

Ideas, questions and "this would help me" are just as welcome as bug reports. That includes the
engineering rules: a wrong value, a missing standard or a convention from your country.

## Credits

NXonaut is developed and maintained by
[Michael Haldimann](https://github.com/MichaelHaldimann-png).

Built on [skyf0l/siemens-nx-mcp](https://github.com/skyf0l/siemens-nx-mcp), with parts of
[DreamEnding/NX_MCP](https://github.com/DreamEnding/NX_MCP),
[xuio/NX_MCP](https://github.com/xuio/NX_MCP) and
[LT60/nx-agent](https://github.com/LT60/nx-agent) (all MIT).
[What comes from where](docs/credits.md).

MIT licence, see [LICENSE](LICENSE) and [licenses/](licenses/). **Not affiliated with or
endorsed by Siemens**; Siemens, NX and NXOpen are trademarks of Siemens. You need your
own licensed NX.
