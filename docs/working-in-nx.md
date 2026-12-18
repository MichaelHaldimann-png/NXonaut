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
  `<workspace>/.nxonaut/config.json` (see [Settings](settings.md)).

More about the panel: [INTERACTIVE-NX.md](https://github.com/MichaelHaldimann-png/NXonaut/blob/master/INTERACTIVE-NX.md).
