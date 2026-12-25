# Working together in NX

- The agent works in parts it created or opened. It never closes your parts, and
  changes or saves one only after you tick **Allow agent to change <part>** on the
  panel.
- It does not take over the part you are looking at: while your part is on screen,
  its parts open in the background or in a tab behind yours.
- The **NX MCP** panel shows what the agent is doing and lists its parts
  (**Show part** brings one up).
  - **Auto** (default): the agent's steps run while you work. A step that changes
    something waits while you are in an NX command or dialog (at most 2 minutes);
    reads run at once.
  - **Ask me first**: every agent step waits for your OK.
- Several agents can work in the same NX at once, each in its own parts; one agent
  does not close or bring up another's parts.
- Files go in the workspace folder `C:\Users\<you>\NX_MCP_WORKSPACE`; the agent reads
  and writes files only there. Its `.nx-mcp` subfolder holds the activity log and NX
  MCP's own state.
- Every change the agent makes to a part is written to that part's change log,
  `nxonaut-changelog\<part>.md` in the workspace: time, the agent's note, what it asked
  NX to do, the objects it created, changed or deleted, and every expression value
  before -> after (feature dimensions included), so even a small edit is visible.
  **Change log** on the panel opens the selected part's log (else the work part's);
  the agent reads it with `nx_get_change_log`. Your own edits in NX are not logged.

## Several NX windows at once

One NX runs one agent step at a time. For real parallel work, open more NX windows
(each needs an NX licence) and start NXonaut in each, or let Claude do it:
`nx_instances` with `start` opens more NX (like the one already running: same program,
licence server and NX settings). Every NX gets a number, shown in its panel title
(**NX MCP · NX 2**), and its own state folder `.nx-mcp\nx-2`; all share the workspace.

- Each agent session works in one NX (its own). New sessions go to the least busy NX,
  so parallel agents spread over the windows by themselves.
- A step that names a part, or passes objects (faces, features) Claude got from one NX,
  goes to the NX that has them, so a part is never open in two NX at once.
- Claude can switch (`nx_instances` with `use`) or send one step elsewhere with
  `"instance": "2"` in its arguments. `nx_instances` lists every NX: busy or idle, the
  running step, the loaded parts.
- At most 4 NX by default: set `NXONAUT_MAX_INSTANCES` or `"max_nx_instances"` in
  `<workspace>/.nxonaut/config.json` (see [Settings](settings.md)). A new NX starts only
  while about 3.5 GB of memory are free for it (`NXONAUT_NX_MEMORY_GB`).
- NX windows that share a workspace share one registry: an NX started with another
  `NX_MCP_BRIDGE_DESCRIPTOR` but the same workspace does not start NXonaut and says why
  (give it its own `NX_MCP_WORKSPACE` instead).
- An NX you work in (your own parts are open there, or you used it in the last 10
  minutes) is never picked for new agents or parallel jobs.

### Many jobs in one call

The fastest way is one call for many jobs: Claude hands `nx_instances` a list of
independent jobs (a whole part per `nx_run_batch` or script, a drawing, a conversion),
and every free NX takes the next one until all are done; the answer has each job's
result and start and end time. One NX can do the assembly: a job with `after` starts
when the jobs it waits for are done, so that NX inserts and constrains each part as
soon as it is finished (built, saved and closed in another NX), while the others go on.

```json
{"start": 2, "jobs": [
  {"name": "asm", "tool": "nx_create_part", "arguments": {"path": "run1/ass_demo.prt"},
   "instance": "1"},
  {"name": "disc", "steps": [
    {"tool": "nx_create_part", "arguments": {"path": "run1/disc.prt"}},
    {"tool": "nx_run_journal", "arguments": {"snippet": "flange", "args": {"...": "..."}}},
    {"tool": "nx_capture_view", "arguments": {"fit": true, "path": "run1/disc.png"}},
    {"tool": "nx_save_part"}, {"tool": "nx_close_part", "arguments": {"part": "run1/disc.prt"}}]},
  {"tool": "nx_create_assembly", "arguments": {"components": [{"path": "run1/disc.prt"}]},
   "instance": "1", "part": "run1/ass_demo.prt", "after": ["asm", "disc"]}
]}
```

- Pin only the assembly job (`instance`); part jobs go to whichever NX is free first.
- `part` on a job is the part of every step that names none (except the step that
  creates or opens that file): the assembling NX holds the assembly and its components,
  so steps there must say which part they mean.
- A step can use an earlier step's answer of the same job, as in `nx_run_batch`:
  `"$0.data.result.c0"` is that field of step 0's answer (list items by number).
- Files the jobs would create must not exist yet: a repeated list is refused before
  anything runs. Use a fresh folder per try (`run2/`).
- Pictures of new parts need `"fit": true`, else the camera keeps NX's default zoom.
- An NX that `start` opens leaves the MCP client's process group, so it stays open when
  the client ends. Where Windows does not allow that, the answer warns: save after each
  job, because that NX closes with the client.

More about the panel: [The panel in detail](panel.md).
