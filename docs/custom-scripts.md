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

**Safety.** Scripts are on by default. Turn them off with `NXONAUT_ALLOW_SCRIPTS=0` or with
`{"allow_scripts": false}` in `<workspace>/.nxonaut/config.json`. While a script runs, a guard
refuses processes, the network, `ctypes` and files outside the workspace, and every run is
logged with its code and result in `<workspace>/.nxonaut/scripts.log`. The guard catches
mistakes; it is not a sandbox against deliberately hostile code, so only connect agents you
trust to NX.
