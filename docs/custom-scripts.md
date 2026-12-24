# Custom NX Open scripts

When no NXonaut tool fits, Claude can run its own NX Open Python with `nx_run_journal`,
inside the NX session you see (same work part, same loaded parts):

```json
{"tool": "nx_run_journal", "intent": "Add a 20 mm test cube",
 "arguments": {"args": {"size": 20}, "code":
  "b = work_part.Features.CreateBlockFeatureBuilder(None)\ns = str(ARGS['size'])\nb.SetOriginAndLengths(NXOpen.Point3d(0.0, 0.0, 0.0), s, s, s)\nf = b.CommitFeature()\nb.Destroy()\nresult['feature'] = f.JournalIdentifier"}}
```

The script sees `NXOpen`, `session`, `work_part`, `uf`, `ARGS`, `result` (returned as JSON)
and `workspace`. It runs under one undo mark named after the intent: if it raises, times out
(default 120 s, at most 600 s) or is refused by the guard, NX rolls back to that mark and the
answer carries the traceback. The NX panel shows "Custom Script" and the intent. Reusable
code is saved with `nx_save_snippet` to `.nxonaut/snippets/` and found by `nx_find_tools`.

**Built-in recipes.** Common parts come in one call, built from NXonaut's own tools with
fully constrained sketches and named expressions (edit them later like any NX part):

| Snippet | Arguments | Builds |
|---|---|---|
| `shaft` | `sections` `[[diameter, length], ...]` | stepped shaft, half profile revolved about X |
| `plate` | `length`, `width`, `thickness`, optional `holes` (`diameter` or `thread`, `positions` or `grid`, `counterbore`) | plate with a hole pattern |
| `flange` | `outer`, `bore`, `thickness`, optional `bolts` (`count`, `pitch`, `diameter` or `thread`) | round flange with bolt circle |
| `disc` | `sections` `[[diameter, thickness], ...]`, optional `bore`, `bolt_circles` (`count`, `pitch`, `diameter` or `thread`, `at` = x of the face), `chamfer` (0.5) | stepped disc, hub or brake disc revolved about X, rims chamfered |
| `bracket` | `a`, `b`, `thickness`, `width`, optional `holes` (`diameter` or `thread`, `per_leg`, `inset`), `chamfer` (0.5) | L angle with holes in both legs, corners chamfered |

```json
{"tool": "nx_run_journal", "intent": "Shaft 20/30/16",
 "arguments": {"snippet": "shaft", "args": {"sections": [[20, 30], [30, 50], [16, 20]]}}}
```

A snippet you save under the same name replaces the built-in one.

**Safety.** Scripts are on by default. Turn them off with `NXONAUT_ALLOW_SCRIPTS=0` or with
`{"allow_scripts": false}` in `<workspace>/.nxonaut/config.json`. While a script runs, a guard
refuses processes, the network, `ctypes` and files outside the workspace, and every run is
logged with its code and result in `<workspace>/.nxonaut/scripts.log`. The guard catches
mistakes; it is not a sandbox against deliberately hostile code, so only connect agents you
trust to NX.
