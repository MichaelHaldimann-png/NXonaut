# Changelog

## 1.7.0 (unreleased)

### Added

- The one-call drawing cuts the views a shaft or bush needs, named A-A, B-B: across each keyway
  with its width and the size from its floor to the far side (a fit such as P9 can be given
  with the call), and along the bores of a turned part with their diameters and depths.
  `nx_get_drawing_plan` names them (`sections`) with their sizes and where to cut. Upright
  shafts are drawn lying (`turn` of `nx_create_drawing_view`). `nx_create_drawing_dimension`
  has `far_side`, and gives a bore's diameter in a section view. Grooves with rounded long
  sides are named as slots when their width is missing. Acceptance:
  `drawing/part_drawing_keyway`, `drawing/part_drawing_bush`.
- `nx_run_fem_analysis` also writes a picture of the supports and loads (`<sim>_setup.png`,
  `setup_picture`) with NX's own force arrows and support symbols, and the stress picture
  marks the maximum. Each picture looks from the side that shows what matters in it, and is
  cut to 16:9 with the body beside the legend. Proven live on NX 2512
  (`optimization/fem_symbols`).

### Changed

- Helical, internal and bevel gears of `nx_create_basic_part` take fewer steps: one cut shapes
  bore, hub, outside and all edge breaks on the toothed body, where each step costs seconds.
  One run each on NX 2512: helical gear 9 s, internal gears 7 s (straight) and 13 s (helical),
  bevel gears 7 to 8 s. The previous version took longer (23, 11, 56 and 10 to 11 s), but was
  timed on a busier PC. Nearly flat bevel gears are refused with a clear message.

### Fixed

- **Open parts are protected again.** Sidecar tools (snapshots, uploads, file deletes) overwrote the NX host's list of loaded parts, so `nx_restore_snapshot` with `overwrite` and `nx_delete_file` could replace or delete a part that was open in NX (since 0.2.2). Only NX writes that list now. Overwriting or deleting also checks the parts every running NX has loaded, the engineer's included, and a part file is refused when an NX cannot tell. After such a sidecar call, a host reload also forgot which parts were the agent's, and they were refused as the engineer's (`NX_PART_NOT_GRANTED`). That is fixed as well.
- The one-call drawing plans texts with the widths NX really draws, so a fit whose deviations
  do not fit between the arrows shows its class only, with the deviations in a note.
- `nx_check_drawing` also checks the text of a bore's diameter in a section view against its
  own extension lines.
- `nx_create_drawing_view` drops the centre lines NX adds to a new view by itself when the
  customer defaults say so: a shaft had two on the same axis. `nx_create_centerline` adds them.
- Thread callouts read `6× M6 through` also where the customer defaults of NX write `THRU` for a
  through hole, and their leader no longer runs through their own text.
- Topology optimisation reads masses and units right in an NX that is not English: a German
  NX 2512 names the unit "Kilogramm" (abbreviation "Kg"), which was taken for pounds, so the
  target mass came out 0.45 times too small, and the study then stopped. Units are now read
  by NX's English identifier, and an unknown mass unit is an error, never a guess.
- A second NX that NXonaut refuses (same workspace, other registry) no longer overwrites the first NX's start state (`dev-state.json`) while it starts.
- A sketch tangent on curves drawn tangent that NX solves to its other solution (an arc
  turned over to the other side of the line, or from touching outside to inside) is rolled
  back with the centre it had and the one NX moved it to. Live, a fillet centre jumped from
  (37.5, -21) to (37.5, -31) and the sketch still solved. A tangent the drawing already
  meets is created directly, without NX's relation builder, so it keeps the drawn side.
  Acceptance: `sketch/tangent_side`.
- NX's listing-window output in a result (Nastran's model check writes pages there) is a short
  `NX_NOTE` with its first 300 characters, no longer a long `NX_UPDATE_WARNING`.
- `nx_run_fem_analysis` says why when Nastran stopped without results (for example not
  enough free memory, with the size it asked for) instead of "result file not found".
- `nx_run_fem_analysis` gives Nastran a memory size from the mesh (2 GB up to 200,000 nodes,
  4 GB up to a million, else 8 GB). Without one, Nastran asked for 14 GB on a 32 GB PC and
  stopped.

## 1.6.0 (2026-12-25)

**Machine parts, mechanisms and strength.** Gears and other machine parts come in one call, linkages move as a whole, and NXonaut calculates stresses with Simcenter.

### Highlights

- **Machine parts in one call.** Spur, helical, internal and bevel gears, racks, chain sprockets, V-belt pulleys and bearing blocks. Every size is a named expression, so you can change tooth count, module or bore afterwards.
- **FEM is available.** One part, fixed or pinned faces and forces: you get the highest stress, the deformation, the safety factor and a coloured stress picture. A simple steel bar took 24 s; its stress was 62 MPa, 60 MPa by hand. Needs your own Simcenter licence.
- **Mechanisms move as a whole.** Turn a crank and the linkage follows through a full turn. Every step is checked for collisions between moving parts.
- **O-ring grooves, undercuts and T-slots** in one call each, about 3 s.
- **Drawings that say what is missing.** The check at the end names bores, slots, chamfers and pocket floors that have no dimension yet. Datum triangles stand square and leaders no longer cross.
- **STEP to native features** also for parts that lie at an angle, and for slanted through holes.
- **Works with a FEM or SIM file in front.** Before, every call failed there.

### Tested in real NX

**Passed in NX 2512:** all eight kinds of machine parts, FEM with forces, linkages, O-ring grooves, undercuts and T-slots, the drawing check, turned and slanted STEP parts, and the refusal of a second NX on the same state folder.

**Sketches:** 24 of 27 test scenarios pass. In the other three, NX 2512 answers differently than the test expects: a contradicting sketch is reported as over-constrained instead of inconsistent, a refused constraint is named horizontal instead of vertical, and one free, unconstrained curve moves along when its neighbours are solved. Fully constrained sketches avoid the last one.

**Available, but without a complete check in real NX:** the buttons in the NXonaut tab, and sharing work between several NX windows.

**Not available yet:** FreeCAD import and export, part variants, joints, bills of materials, snapshots and a few smaller tools are built, but stay switched off until they have passed in real NX. The full list is in the [test status](https://github.com/MichaelHaldimann-png/NXonaut/blob/master/docs/capability-matrix.md).

### Good to know

- **FEM takes forces only.** Pressure and gravity are refused for now.
- **T-slot sizes** were found complete in one published table only. Compare them with DIN 650 for critical parts.
- **Sprocket teeth:** only the largest tip diameter could be checked against a published source.
- **Speed:** machine parts take from 2 s (rack) to about 20 s; internal helical gears up to 56 s. NXonaut now asks NX for the state of a sketch less often; how much time that saves has not been measured.

### Update

Download `nxonaut.mcpb` below, drag it into Claude Desktop (Settings, then Extensions), then restart Claude and NX.

### All changes

Tools whose acceptance scenarios have not run on live NX stay hidden until they have.

**Added**
- O-ring grooves, undercuts and T-slots in one call each. `nx_create_grooves` takes `o_ring`
  with the ring's section (`cord`, `dynamic` for a sliding seal) and rounds the groove floor;
  `nx_create_undercuts` finds the shoulder of a shaft or bore and cuts DIN 509 form E or F by
  the diameter; `nx_create_t_slots` cuts one DIN 650 T-slot or a row through a body. Fully
  constrained, every size a named expression; about 3 s a call on NX 2512. The T-slot sizes
  were found complete in one published table only: compare them with the standard for
  critical parts. Acceptance: `modeling/grooves_o_ring`, `modeling/undercuts`,
  `modeling/t_slots`.
- Mechanisms move as a whole: in `nx_run_motion_sweep` everything the assembly constraints
  tie to a turning or sliding part follows, closed loops included, so a crank drives its
  linkage through a full turn. Every step is watched for collisions between moving parts (with
  the value they start at), and positions and angles come back without naming points first.
- The drawing check names what the sheet leaves open from the part's own faces: bores, slots,
  chamfers and pocket floors no dimension gives (`undimensioned`), also where no view shows them,
  and the one-call drawing lists them in its report. Eyes split by slots get their diameter.
  The symbols of a view are placed together, so their leaders keep apart and do not cross.
  Acceptance: `drawing/undimensioned_sizes`.
- `nx_run_fem_analysis` also makes a stress picture beside the SIM (`<sim>_stress.png`): von Mises
  colours on the deformed body with NX's legend, isometric, white background (`picture`).
- `nx_create_basic_part`: a spur gear, roller chain sprocket (ISO 606), V-belt pulley
  (SPZ to SPC) or bearing block in one call, as native features on fully constrained
  sketches. Every size is a named expression, so tooth count, module, bore or centre height
  can be changed afterwards; chamfers and fillets are included and the answer names the fits
  for the drawing. The finished solid is compared with the volume worked out beforehand.
  Shafts, flanges, plates, discs and brackets stay with the `nx_run_journal` examples.
  Acceptance: `modeling/basic_part_*`.
- `nx_create_basic_part` also builds helical gears, internal gears (straight or helical),
  bevel gears (straight or helical, any shaft angle from 30 to 120 degrees) and racks. NX's own gear
  features make the teeth, driven by the named expressions; bore, hub and edge breaks are
  added. The answer gives pitch, tip and root diameters, the centre or mounting distance and
  what the mating gear needs. Acceptance: `modeling/basic_part_helical_gear`,
  `_internal_gear`, `_bevel_gear`, `_rack`.
- Reverse engineering of parts turned away from the main axes (as they often arrive from
  other CAD): the part is recognised in its own axes and each sketch goes on a datum plane
  through the part. Slanted through holes are cut from a datum plane across their axis.

**Fixed**
- Faster fully constrained sketches: a horizontal, vertical or point-on-curve constraint that
  the drawn geometry already meets is created without a drag and solve of its own; one solve
  after all items, and every item is still checked. Live, such items cost 0.7-0.9 s each.
- A one-call sketch asks NX for its solver status once per change instead of three times:
  the dimension pre-check and the finish reuse the status an earlier step computed for the
  same constraints and geometry (0.23 s each, live NX 2512).
- `scripts/dev_python.py` runs with a FEM or SIM in front (it read the work part's bodies,
  which a SIM has not), and the acceptance cleanup also closes the FEM and SIM that
  `nx_run_fem_analysis` made for the run's own part, so the next scenario is not blocked.
- The design rules' DIN 509 table named too large undercuts for alternating load; it now
  also lists the width and form F's depth.
- `nx_create_explosion` with `auto`: a plate under several parts only goes down, also when one
  of them leaves sideways.
- `nx_run_fem_analysis` solves on NX 2512: the SIM template, the faces in the SIM, the force's
  property names, the solve manager and Nastran's output requests are the ones NX takes;
  node and element counts and where the peaks sit are read back. Pressure and gravity loads
  are refused before NX for now (NX did not take any name tried for them).
  Stresses are read at the element corners and NX's automatic element size is capped at
  half the body's smallest extent: a coarse mesh read only half the stress at a clamped root.
  Proven on live NX 2512 (`optimization/fem`, 33 checks), so the tool is now visible:
  a 100 x 20 x 10 mm steel bar under 200 N gives 0.19 mm and 62 MPa (hand 60) in 24 s.
- NXonaut works while a Simcenter `.fem` or `.sim` is displayed: NX refuses the usual
  display and work part reads there ("Part file is not a .prt file"), which failed every
  call, even `nx_list_parts`. Tools that need a `.prt` now say so and name the part to
  activate instead, and a `.fem` or `.sim` loaded beside the `.prt` is never
  picked as a modelling call's part.
- Two NX windows started on the same workspace with different registries no longer share one
  state folder (`refs.json`, part owners, reload marker): the second is refused with a plain
  message in `resident-error.txt` that says what to do. Folders of refused NX that have
  ended are removed.

## 1.5.0 (2026-12-24)

**Whole jobs in one step.** Claude now builds a part, an assembly or a drawing in one call instead of dozens, and checks the result itself.

### Highlights

- **Whole parts and sketches in one step.** Sketches come fully constrained with named dimensions, so you can keep editing the part. Slots included.
- **Keyways and grooves in one step.** Parallel keys (DIN 6885-1), circlip grooves (DIN 471, DIN 472) and your own turned grooves, sized from the shaft or bore diameter.
- **Whole assemblies in one step.** All components and constraints together; NX solves once. Contradicting constraints are named.
- **Exploded views by themselves.** Screws leave along their axes, parts in the reverse order of assembly, with a picture if you want one.
- **Workshop drawings in one step.** Views, dimensions, threads, pitch circles, centre lines and title block. Roughness, datums and form and position tolerances for the functional surfaces come along when you or Claude name them. At the end NXonaut looks at the finished sheet and moves texts that are covered.
- **Buttons in the NXonaut tab.** Finish Part, Create Drawing, Check Part, Explode, Check Clashes, Export STEP and PDF and more. They run in NX, without Claude and without tokens.
- **STEP to native features.** Turned and milled parts are rebuilt with sketches, pockets, holes, slots, keyways, chamfers and fillets, pocket floors included, and checked against the original.
- **Screws, washers and nuts** picked from the hole, placed and constrained.
- **Rolling bearings** chosen from the shaft or bore: 138 deep groove, needle and drawn cup sizes, with recommended fits. Outside dimensions follow the standards, the inside is simplified.
- **Cables** between two connectors, with bend radius, cut length and collision check.
- **Realistic materials and studio pictures**, several views in one call.
- **Convert CAD files in batches**, whole folders at once.
- **Several NX windows** can share the work: one builds the assembly, the others the parts.

### Tested in real NX

**Passed in NX 2512:** whole assemblies, exploded views, screws and nuts, bearings, cables, keyways and grooves, one-call drawings with surfaces, tolerances and self-check, sections through a point, STEP to features, materials and studio pictures, file conversion (without FreeCAD files), scripts for whole parts, view fitting.

**Available, but without a complete check in real NX:** the buttons in the NXonaut tab, and sharing work between several NX windows.

**Not available yet:** FEM. The first runs in real NX still fail, so the tool and its button stay locked. FreeCAD import and export and part variants are built, but stay switched off until they have passed in real NX.

### Update

Download `nxonaut.mcpb` below, drag it into Claude Desktop (Settings, then Extensions), then restart Claude and NX.

### All changes

Tools whose acceptance scenarios have not run on live NX stay hidden until they have.

**Added**
- Keyways and circlip grooves in one call: `nx_create_grooves` takes the cylindrical face of
  a shaft or bore and picks the size from its diameter: parallel keys DIN 6885-1, retaining
  rings DIN 471 and DIN 472, or your own width and depth for any turned groove. Turned
  grooves on one axis share one sketch and one revolve; the sketches are fully constrained
  and every size is a named expression. A hub keyway runs through the bore and stops at a
  solid bottom. Acceptance: `modeling/grooves`.
- `nx_create_sketch` lines take `construction: true`: a centreline or reference line in the
  one-call sketch.
- Exploded views by themselves: `nx_create_explosion` with `auto` takes any assembly apart in
  one call. Screws leave along their axes, parts in the reverse order of assembly (returned),
  shafts with their bearings stay in line, the fixed or largest part stays put. `picture`
  writes the isometric view as a PNG.
- `nx_create_assembly` closes linkages that tie back to the frame (four-bar linkages, slider
  cranks) and leaves their joints free to move (hinges: `align` on the axes plus `touch`;
  `align_lock` also locks the turn).
- Drawings a workshop can make the part from: `nx_create_part_drawing` takes the functional
  surfaces along (`surfaces`): roughness Ra with the process (ground, honed), datum letters,
  and form and position tolerances, also to a common datum A-B; `general_roughness` puts the
  surface of everything else above the title block. Symbols stand at free places beside the
  view with their arrows on the surface; what has no place or no datum is named, nothing is
  guessed. Acceptance: `drawing/part_drawing_surfaces`, `drawing/surface_symbols`.
- Leaders to a shaft's face or a hole end on the drawn outline nearest to the text instead of
  in the middle of the part; datum symbols end in the filled triangle of ISO 5459.
  `nx_create_drawing_symbol` takes `process` and places a general symbol without a leader,
  `leader_at` names the point a leader ends at, `nx_create_gdt` takes datums by their letters (`A`, common: `A-B`), and
  `nx_list_view_edges` tells how a view shows given `faces`.
- Drawings of parts with fillets and drafts stay readable: edges where a fillet runs out
  smoothly get no dimension (they gave sizes like 0.055 or R25.739), positions closer than
  1 mm become one, and a view with more than 15 sizes on such a shape falls back to bores,
  the eyes around them, their distances and the overall sizes, and says so. `nx_list_view_edges` marks
  those edges. Equal deviations are written as one value, 110 ±0,02. `nx_check_drawing` also names
  leaders that run through a text, and tolerance frames can show a decimal comma (`comma`).
- Fixed: surface symbols showed no Ra value in parts with a newer drafting standard (each
  standard draws other fields); `standard` sets ISO 21920, which the one-call drawing uses; setting a tolerance
  no longer fails because NX moved the text.
- A section view can cut through a model point (`center`): the part's arc centre or edge end
  there sets the cut; none there names the nearest such points.
- A slot in `nx_create_sketch` with `names: {centers, diameter}` comes fully parametric in
  the same call: parallel sides, equal ends, and named dimensions of the end diameter and
  the distance between the end centres (a slot held by one fixed constraint read "fully
  constrained" with no dimension at all). Position and angle stay the caller's.
- `nx_run_journal` refuses a script that calls `nx.<tool>` for a tool that cannot run in a
  script (or does not exist) before NX runs anything, instead of rolling back after the work.
- An angle dimension more than 60 degrees from the angle the lines are drawn at is refused
  before NX solves, with the drawn value and the supplement to ask for (seen live: drawn 45,
  asked 135; the shape flipped silently and the build failed two features later, 180 s lost).
  It replaces the note added for this earlier.
- A failing `nx_run_journal` script names the `nx.*` call that failed and its line, the ids
  the calls just before it made, and passes on that call's hint (`details.steps` lists the
  last six calls). Seen live: a pattern failed on a parent two steps back and nothing said which.
- `nx_find_geometry` that matches nothing now says what the owner has (`available`: count,
  faces or edges by type, the radii of round ones) and notes it, so an empty edge list no
  longer reaches a blend or chamfer without a reason (seen live in a whole-part script).
- Every drawing is checked at the end, as NX really drew it: `nx_create_part_drawing` and the
  drawing buttons read the text positions back, centre dimension texts on their lines, move
  texts that lie over a line, another text, the part, the frame or a table, add sizes nobody
  gave, look once more and name what is left. `nx_check_drawing` does the same look for
  drawings made by hand or step by step and gives the moves to make.
  Acceptance: `drawing/check_drawing`.
- Fixed: NX could die (access violation) after `nx_run_journal` built a second part while
  another part was displayed. The check for loose sketches opened a sketch of a part NX did
  not display; the part is now displayed for the run, else the check is skipped with a note.
- Two more one-call part recipes for `nx_run_journal`: `disc` (stepped disc, hub or brake
  disc: sections, bore, bolt circles on any face) and `bracket` (L angle with holes in both
  legs). Both use the one-call sketch: fully constrained, with named dimensions and broken
  edges (0.5 mm chamfer unless `chamfer: 0`).
- Shorter guidance for unfamiliar parts: the agent instructions point to one whole-part
  script, and the design rule `workflow/whole_part_script` teaches the one-call sketch
  (`'$0'` curves, fixed point, named dimensions, `finish`), then features and chamfers. The
  recipes are examples of that pattern, not a parts list to start from.
- Faster sketch dimensions: `nx_create_sketch_dimensions` (and the one-call
  `nx_create_sketch`) create every dimension first and solve the sketch once, instead of a
  local and a full sketch update per dimension (about 0.1 s each on NX 2512). A failure
  still names its item.
- Realistic materials in one call: `nx_set_looks` gives a part or a whole assembly looks such
  as chrome, brushed steel, cast iron, rubber or red paint, by ref or by component name
  (`SCREW*`), with one look for the `rest`. The materials come from the library of the
  installed NX; components take them in the assembly, so their files stay unmodified.
  `nx_set_true_shading` says when it hides them.
  `nx_set_visual_material` understands the same everyday words.
- Studio pictures from several directions in one call: `nx_capture_studio_views` renders up to
  12 views (named directions, own directions, close-ups on components) in the Studio style, without
  edge lines and view triad, lit from all sides and with fine facets, on a plain
  colour, a gradient or an own PNG image, and puts the engineer's camera and style back.
- Reverse engineering builds each sketch in one `nx_create_sketch` call (curves,
  constraints, dimensions and finish) instead of four.
- Fewer failed first tries on live NX: sketch constraint and dimension calls get 3 s of time
  budget per item on top of the light 30 s (35 constraints took 45 s and were cancelled), and
  a slot takes `rotation` (degrees about its center), which agents kept asking for.
- Sketch conflicts are clearer: a dimension NX cannot build on existing curves is reported as
  a conflict (`NX_SKETCH_OVERCONSTRAINED`, solver_failed) with the constraints to relieve,
  instead of a geometry failure, and a relation NX refuses at once names the constraints the
  curves already carry (such as "vertical" when horizontal was asked).
- The modal-dialog watcher walks only dialog windows (`FindWindowExW`) instead of calling
  back into Python for every window on the desktop: a scan takes 0.12 ms instead of 0.41 ms
  and holds Python's lock less. Calls are not measurably faster; dialogs are still reported
  at once.
- Reverse engineering of pocket floor fillets: the rounded edge between a pocket's floor
  and its walls (also around rounded pocket corners) is rebuilt sharp and blended after the
  corner rounds.
- Reverse engineering of chained edges: fillets on the end-face edges that run around
  rounded corners are rebuilt after the corner rounds (one blend over the whole chain), and
  a block chamfered on every edge gets one chamfer on its sharp edges, corners included.
  Grooves on turned parts (circlip grooves, undercuts) are covered by the revolved profile.
- Reverse engineering of shafts with keyways and flats: the turned part is revolved, then
  each keyway or flat is cut from its floor out past the shaft. Rounded top edges of milled
  parts (a fillet between an end face and a wall) are rebuilt sharp and blended.
- Reverse engineering of slots: round slot ends (through slots, slot pockets, slots along
  any sketch axis) stay arcs in the fully constrained sketch.
- Reverse engineering straight from a STEP file: `nx_create_features_from_body` `path`
  reads the file in Python and NX only builds the features, without importing the file
  first (NX's STEP translator took 17 to 21 s for a small part). Each rebuild is checked
  against the file's surfaces (`matches`). A cross hole that cuts a pocket floor or recess
  in two no longer splits its outline.
- Reverse engineering: drilled holes with their point, countersinks and counterbores (one
  revolved cut each), parts milled from both sides (cuts from the top and from the base)
  and chamfers between an end face and a wall (rebuilt sharp, then chamfered) are now
  rebuilt by `nx_create_features_from_body` as well; the sketch goes on the part's largest
  face.
- Reverse engineering of milled parts: `nx_create_features_from_body` now also rebuilds
  parts machined from one side with pockets, steps, islands and flat-bottomed holes (a base
  extrude, then one cut per floor level) and round cross holes in milled and turned parts
  (circle cuts along their axis); pocket corner radii are blended.
- `nx_create_assembly`: a whole assembly in one call, components and constraints together.
  Before, every component, every face lookup and every constraint was a call of its own, and
  NX updated and solved after each. Now all components go in first, NXonaut works out their
  poses from the constraints, and NX solves everything once. Faces are named in the part's
  own coordinates, such as `COVER/-z` or `COVER/d9@20,0,0`, so nothing has to be looked up.
  At the end every constraint must report solved and its geometry must really meet, else
  nothing is kept and the constraints that contradict each other are named. Calling it again
  adds more components to the same assembly. Acceptance: `assembly/create_assembly`.
- Built-in recipes for `nx_run_journal`: `snippet` `shaft`, `plate` (hole grid or positions,
  threads, counterbores) and `flange` (bolt circle) build a whole part in one call, where it
  took 30 to 60 single calls before. Sketches are fully constrained with named expressions.
  `nx_find_tools` lists them; a saved snippet of the same name replaces one.
- `nx_run_batch` also runs NX reads (find geometry, list, measure) between its steps: the
  lookups for several components or faces are one call, and a later step can use a lookup's
  result. In real use, about 900 of 6,700 calls were the same lookup repeated one after the
  other.
- `nx_capture_view` without `path` (a look for Claude) is always the window export, under a
  second: `width` and `height` no longer start a scale-down (drawing sheets, about 16 s) or a
  Studio render (shaded views, about 20 s) for it. A capture saved to `path` keeps its size.
- Fewer failed calls to retry: a component rotation with rounded entries (0.7071) is made
  exactly orthonormal instead of refused, `nx_list_objects` lists in full when `compact`
  does not apply instead of refusing, and `nx_create_primitive` runs in `nx_run_batch`.
- `nx_run_journal` checks every sketch a script made: `loose_sketches` and a note name those
  that are not fully constrained, so a fast script keeps the rule that sketches are fully
  constrained and parametric.
- `nx_create_sketch` takes `constraints` and `dimensions` (the items of the sketch tools;
  `"$2"` names the third curve the call made) besides `curves` and `finish`: a fully
  constrained, dimensioned profile in one call instead of four.
- `nx_create_sketch_dimensions` asks NX's solver for the sketch status once per call
  instead of once per dimension (live: 0.13 s per dimension of 0.46 s).
- `nx_set_expression` takes `value` as well as `formula` (the name sketch dimensions use).
- An angle dimension that turns its line more than 45 degrees says so and names the value
  that keeps the shape (the angle is between start->end directions, so swapped line ends
  measure 180 - a).
- Undo history: a view call (a capture) during which NX dropped its undo marks no longer
  ends the part's undo as if it had been saved; the undo reaches back by deletion, and a
  temporary-geometry undo skips a mark NX already dropped.
- `nx_import_freecad`: a FreeCAD `.FCStd` file comes into the work part with its feature
  tree. Sketches keep their constraints, dimensions and dimension names; pads, pockets,
  extrusions, revolutions, grooves, holes, fillets, chamfers, linear and polar patterns,
  mirrors, primitives and booleans become NX features, and so do shells, drafts, lofts,
  pipes, tapered pads and part turns. Spreadsheet values and formulas stay NX expressions
  where NX gives FreeCAD's value, so changing one changes the part. A feature without an
  NX form here (a helix, a pipe with a turning section) comes in as its exact solid,
  united or subtracted at its place in the tree, and is listed with the reason. Each
  rebuilt body is compared with FreeCAD's; one that differs, or that NX refuses, comes in
  as exact geometry instead. Links, imported shapes and hidden objects are handled;
  threads, colours and assembly structure are not. FreeCAD is not needed: the file
  (checked with 0.21, 1.0 and 26.3) is read directly, nothing in it is executed.
  Acceptance: `parts_files/import_freecad*`.
- `nx_export_freecad`: the work part as a native FreeCAD `.FCStd` file with its feature
  tree, no STEP in between. Sketches keep their constraints, driving dimensions and own
  dimension names; extrudes (also tapered), revolves, holes, blends, symmetric chamfers,
  shells, drafts, lofts, sweeps along a guide, linear and circular patterns, feature
  mirrors and booleans stay editable. NXonaut writes the file itself. An installed FreeCAD
  (found on its own, or named by `NXONAUT_FREECAD`) is then run without a window to find
  the edges of blends and chamfers and the faces of shells and drafts, to add bodies NX
  built with features FreeCAD has no form of here (surfaces, variable blends) as exact
  geometry, and to compare every body with NX's; a body that differs gets NX's exact one
  beside it. Without FreeCAD those are left out and listed. Expressions that drive
  features and sketch dimensions go into a spreadsheet and keep driving them. Threads,
  colours and components are not carried over. Files written this way were opened and
  computed in FreeCAD 0.21, 1.0 and 26.3; reading from a real NX part is untested.
  Acceptance: `parts_files/export_freecad*`.
- `nx_convert_files`: converts CAD files, or a whole folder with its subfolders, to one
  format in one call. Reads .prt, STEP, IGES, Parasolid, CATIA V5 (own NX licence),
  FreeCAD, STL and DXF/DWG; writes STEP, IGES, Parasolid, STL, JT, DXF, DWG, FreeCAD and
  .prt (STL and DXF/DWG sources only become .prt). FreeCAD to .prt keeps the feature tree;
  bodies without features need an installed FreeCAD to become a .FCStd. Originals are never
  changed or overwritten, an output that exists is skipped, and a file that fails is listed
  with its error while the others go on.
  Run on live NX 2512, FreeCAD files apart.
- Task buttons on the NXonaut tab in NX. They run in NX itself, without an agent and
  without tokens: Finish Part (check, drawing with dimensions, STEP and PDF in one
  folder), Create Drawing, Dimension and Fill In, Check Part, FEM Analysis, Explode
  (click again to put the assembly back together), Check Clashes, Export STEP and PDF,
  Save All, Change Log, Show or Hide Panel. A button only adds: existing drawings,
  dimensions, filled title-block cells and the engineer's own explosions stay as they
  are. FEM Analysis stays refused until the FEM tool has passed its test on live NX.
- `nx_create_part_variants`: several new parts from one parametric part and a list or CSV
  table of expression values. Each variant is a copy of the saved file, updated, checked
  and saved; the source part stays unchanged. The result compares size, volume and mass
  with the source, also as a CSV file. A variant NX cannot build is listed with its error
  and leaves no file. Acceptance: `parts_files/part_variants`.
- `nx_create_part_drawing`: the whole dimensioned drawing in one call, the same as the
  Create Drawing button makes: sheet, views, picture, frame, title block and dimensions.
  The agent passes the fits and tolerances of the functional surfaces along with the call;
  the rest follows the general tolerance. Acceptance: `drawing/part_drawing`.
- Diameters of shafts and other turned parts seen from the side: `nx_create_drawing_dimension`
  kind `diameter` takes the circular end edge of a step, `nx_list_view_edges` names the
  step's diameter, and the drawing buttons use both.
- The one-click and one-call drawing: dimension texts, lines, views and frame keep clear of
  each other and the views stand in the middle of the free sheet; holes on a pitch circle get
  its diameter instead of positions; threaded holes get their thread size; centre marks,
  pitch circles and shaft axes are drawn; the picture shows no hidden edges.
- `nx_create_centerline` `between_edges` takes the two end circles of a shaft seen from the
  side; `nx_list_view_edges` marks the rims of threaded holes (`threaded`).
- Design rule `workflow/recipe_drawing`: fits come from what a surface is for; the agent
  asks when that is unclear.
- `nx_create_fasteners`: bolts parts together in one call. From one hole face it follows the
  holes in line through the assembly, reads the size (M3-M20, ISO 273 or tap drill), picks
  screw (ISO 4762 or ISO 4017), washers (ISO 7089), nut (ISO 4032) and length, models
  missing parts parametrically beside the assembly, places and constrains them.
  `equal_holes` fills a whole hole pattern; `insert: false` only shows the choice. Threads
  are not modelled. A standard part made once and saved is
  copied into the next assembly instead of being modelled again. Acceptance:
  `assembly/fasteners`, run on live NX 2512.
- `nx_create_bearings`: puts rolling bearings on shafts or in housing bores in one call. It
  reads the seat's diameter and shoulder, chooses the bearing (deep groove 60, 62, 63, 618,
  619 and small sizes; needle NA49; drawn cup HK) or takes a designation such as `6204-2RS`,
  models it beside the assembly, places and constrains it, and names the recommended fits,
  shoulder heights, fillet and alternatives. Up to 20 seats a call; `insert: false` only shows
  the choice. Outside dimensions are the standard's (ISO 15, 1206, 3245); the inside is
  simplified. Saved bearings are reused in the next assembly. Live NX 2512: three new
  bearings in 15.6 s, one already modelled in 1.0 s. Acceptance: `assembly/bearings`.
- `nx_run_batch` and scripts can now run `nx_set_expression` and `nx_create_reference_set`.
  A later step may build in a part an earlier step created (it was refused as the
  engineer's part).
- `nx_create_cable`: routes a round cable between two connectors (points and the direction
  the cable leaves them), around way points and straight through clips. Straight runs with
  bends of one radius, so the smallest bend the cable allows is kept; when there is no room
  it says where and which radius would fit. Gives the cut length and every
  solid of the assembly the cable touches, runs through or passes nearer than `clearance`.
  Plain modelling, no NX Routing licence. Acceptance: `modeling/cable`,
  run on live NX 2512.

**Fixed**
- A second tangent on a slot's end arc is refused before NX: it opened NX's blocking "Update
  Sketch" dialog (arcs turned into closed curves). The hint gives the constraints that hold a
  slot.
- An angle dimension NX measured on the other side of the crossing point (210 for a drawn 30)
  is made again with its two lines swapped.
- A sketch on a face or datum plane with `x_direction` along global Z no longer fails in NX
  ("the horizontal reference is the sketch plane's normal").
- A sketch `x_direction` along the plane's normal is refused with the normal and a
  direction that works; one slightly out of the plane is projected onto it, with a note.
- A sketch constraint that already exists, or that the geometry and the constraints on its
  curves imply (a tangent a slot already has), is a note and the item is kept, instead of
  rolling back the whole call or script.
- A sketch curve without any constraint that a constraint or dimension call moved anyway is
  named in a note with where it was and where it is now.
- After an NX crash, a new NX no longer becomes "NX 2" because Windows gave the crashed
  NX's process number to another program: a process that started after the slot was taken
  does not hold it.
- An NX crash box ("Error handling failed", General Fault Exception) is reported at once
  instead of a call hanging for minutes; NX MCP never presses it.
- After a feature consumed an edge or face, NX MCP no longer asks it for its body (NX
  logged "Invalid operation on a suppressed edge" for each).
- A fitted view or capture cut off models that fill their box unevenly (a tall gearbox behind
  a flat motor plate): NX's own fit was right and was then moved to the box's centre. The
  fit now stays where NX puts it. Acceptance: `display/camera_fit_uneven`.
- `nx_check_interference` and `nx_export_inspection_report` refused assemblies with more than
  100 close body pairs unless `max_pairs` was raised. The default is now 2000 (live: 222
  pairs in 4.5 s).
- Undoing a call by deletion was refused in parts whose template carries NX's automatic mass
  properties: NX replaces its own `MassProp*` expressions whenever a solid changes.
- `nx_run_journal` failed on every call in NX 2512, whose embedded Python has no
  `os.__file__`. The script tools (`nx_run_journal`, `nx_save_snippet`) have now passed on
  live NX 2512 and are offered; turn scripts off with `NXONAUT_ALLOW_SCRIPTS=0`.
- An NX build counts as tested only once most tools have run on it. Until then it keeps the
  undo self-test and the read-only mode, also for the few tools already tested there.

## 1.4.0 (2026-12-21)

Not yet run on live NX: tested on the simulated NX only.

**Added**
- Several NX windows at once. Every NX that runs NXonaut gets a number (panel title
  "NX MCP · NX 2") and its own state folder (`.nx-mcp\nx-2`); NX 1 keeps `.nx-mcp` and
  the classic bridge file, so one NX works as before. Each NX still runs one step at a
  time; parallel agents work in different NX.
- `nx_instances`: lists the NX windows (idle or busy, running step, loaded parts, which is
  yours), switches yours (`use`) and starts more NX (`start`, `wait`) the way the running
  one was started (same program, licence server, NX settings), else the NX installation
  found with NXonaut's startup folder, or `NXONAUT_NX_LAUNCHER`. At most 4 by default
  (`NXONAUT_MAX_INSTANCES` or `max_nx_instances` in `.nxonaut/config.json`).
- Calls are routed automatically: `"instance": "2"` in a call's arguments, else the NX
  that made the passed objects, else the NX that has the named part loaded (a part is
  never open in two NX), else the agent's own NX, else the least busy one.

## 1.3.0 (2026-12-18)

Not yet run on live NX. Everything here is tested on the simulated NX only; new tools stay
hidden until their acceptance scenarios have run on live NX. (1.2.0 was never released:
the FEM tool planned for it ships here.)

**Added**
- `nx_run_fem_analysis`: linear static FEM with Simcenter (NX Nastran SOL 101) in one
  call. Makes FEM and SIM files of a solid body (the part itself is only read),
  tet-meshes it (CTETRA(10), NX's automatic size or `element_size`), applies fixed or
  pinned supports and force, pressure or gravity loads, solves and returns max von
  Mises stress, max displacement, their locations and the safety factor against the
  material's yield strength. Needs a Simcenter licence and a material on the body.
  Listed once its acceptance scenario (`optimization/fem`) has run on live NX.
- `nx_create_features_from_body` (reverse engineering): an imported solid without history
  (STEP, Parasolid) is rebuilt as native features beside it. A turned part becomes one
  fully constrained half-profile revolved once, a prismatic part one fully constrained
  profile (outline, cut-outs, holes) extruded; the volumes are compared. Fillets come
  back as sharp corners and are listed with radius and corner for `nx_create_blend`;
  other shapes (cross holes, pockets, steps, freeform) are refused with the faces that
  do not fit. `build: false` returns the plan (`nx_run_batch` steps). Hidden until its
  acceptance scenario has run on live NX.
- `nx_create_extrude`: `offset` (one distance grows or shrinks the profile; `[a, b]` makes
  a wall between two offsets, symmetric when `a = -b`) and `draft` (side-face taper from
  the sketch plane), also in `nx_run_batch` steps. A V-groove engraving is one extrude:
  open path, `offset [-w/2, w/2]`, `draft`, subtract. Not yet run on live NX
  (`acceptance/modeling/extrude_offset_draft.json`).
- Change log per part: every committed agent change (also undos) is written to
  `<workspace>/nxonaut-changelog/<part>.md` with time, tool, the agent's note, created,
  changed and deleted objects and each expression value before and after. A Change log
  button on the panel opens it; `nx_get_change_log` reads it (hidden until its acceptance
  scenario has run on live NX).
- Whole parts in one call: an `nx_run_journal` script gets `nx`, NXonaut's own tools as
  Python calls (`s = nx.create_sketch(...)`, `nx.create_extrude(sketch=s["sketch"], ...)`):
  batchable tools and NX reads, with their checks, under the script's one undo mark, so a
  part or a series (rivets, hole rows) is one call with loops and maths while sketches stay
  parametric and fully constrained. A failing tool rolls the whole script back. New
  `workflow` rule `whole_part_script`.
- `NX_WORKSPACE_MISMATCH`: when NX and the MCP server use two workspace folders,
  `nx_get_status` says so (`workspace.mismatch`, `server_root`) and tools with paths are
  refused with both folders named, instead of a misleading `NX_PATH_OUTSIDE_WORKSPACE`.

**Changed**
- Layers: every new sketch (with its curves) goes on layer 21 and every datum plane,
  axis, point and coordinate system on layer 61, apart from the bodies on layer 1
  (design-rule topic `layers`; the engineer sets other numbers or `off`). Drawing views
  first move the part's sketches, curves (41) and datums off the body layer, then hide
  those layers per view, so drawings show no sketches, datums or coordinate systems
  (also components' datums on those layers). Not yet run on live NX.
- Drawings: views, dimension texts, notes, labels, symbols and GD&T that NXonaut places
  itself snap to NX's drawing grid (`NX_MCP_DRAWING_GRID=off` or a step in mm overrides).
- `nx_get_status` also reports a newer NXonaut release (`workspace.update`, the same
  line the panel shows; checked once a day, anonymous, silent when offline).
- Panel: clean repaint after resizing; clicking the selected line in "Parts in use"
  unselects it.

**Fixed**
- Assembly: a touch between a planar and a cylindrical face (a seat on round tubes,
  NX 2512) or a touch with `alignment="same"` is no longer rolled back. NX reads a
  co-aligned touch as align, and the read-back refused it as the wrong type.

## 1.1.0 (2026-12-14)

From the improvement list collected while building a six-part sheet-metal housing with
about 130 holes on NX 2512.

**Added**
- `nx_run_journal` (custom NX Open scripts, on by default; off with
  `NXONAUT_ALLOW_SCRIPTS=0`), saved snippets, `nx_save_all`.
- `nx_create_hole`: several faces in one feature (`faces`), or no face ids at all
  (`face_normal`: each `[x, y, z]` position finds its planar face); depth `until_next` /
  `through_thickness` drills one wall of a hollow or sheet-metal part without a
  break-through warning.
- `nx_measure_mesh`: planes (normal, offset, area) and round holes (centre, axis,
  diameter, depth) of a workspace STL, measured without NX.
- `nx_open_part`: `on_update_error` (default `accept`, so NX's update failure dialog does
  not block an unattended NX) and `search_folders` for moved assemblies.
- Sheet metal: `material_direction` for tab and contour flange (the side is verified);
  `flat_pattern` without face and edge takes the largest planar face and its longest
  straight edge.
- Sketch polylines with corner `radius` / `radii` (tangent arcs in one call).
- `nx_list_objects` / `nx_find_geometry`: `owner` also takes a feature, body or component
  name such as `EXTRUDE(2)`.
- The new tools `nx_run_journal`, `nx_save_snippet`, `nx_save_all` and `nx_measure_mesh` stay
  hidden until their acceptance scenarios have run on live NX; the new options of
  existing tools are available now (not yet run on live NX either).

**Changed**
- Saves name other parts that only NX's update on load modified (`modified_by_load`);
  `nx_save_all` leaves them unsaved.
- `nx_capture_view` also hides the components' datums and datum CSYS in assemblies.
- Clear errors: a sketch outside the work part, a component whose name is already loaded
  from another folder (`loaded_from`, `NX_NAME_CONFLICT` instead of NX status 3520001 or
  640006), why a reused part is not the work part.
- Notes on nearly straight arcs and polyline vertices (flanges need straight edges) and
  on DXF exports clearing NX's undo marks.

**Also in 1.1.0 (#69): faster, cheaper co-modelling**

Faster, cheaper co-modelling: fewer calls per step and less lost work. Passes the fake-NX
tests and CI; items marked *live* still need a run on real NX.

*Faster on parts with drawings* (measured on the 763 calls of a real assembly session,
2026-12-13): after every model step NXonaut updated all drawing views of the part. On an
assembly with 8 views that took 61-87 s per call, 63 % of all NX time that day: 54 rivets
cost about an hour. Model steps now leave views, parts lists and callouts to the part's
next drawing call, batch, save or export (an `NX_NOTE` says so once), so such a step takes
2-4 s. `NX_MCP_DRAWING_REFRESH=each` brings back the old update after every step. A
capture of a sheet whose views wait says so. *live*

- The agent is told to send repeated steps (components, holes, constraints) as one
  `nx_run_batch` instead of many single calls (one of the 763 calls was a batch), and to
  capture without `width`/`height` (Studio re-render: 30-200 s instead of 1-3 s). New
  `workflow` rules: `repeated_steps`, `drawing_last`, `captures`.

*Added in #69*
- Autosave: the parts NXonaut made itself are saved after model steps, at most every
  `NX_MCP_AUTOSAVE` minutes (default 2, `0` or `off`: never), so a dropped connection or
  a crashed NX loses at most the last minutes. Parts the engineer made or only allowed on
  the panel are never saved automatically. Undo goes back to the last autosave. *live*
- `nx_run_batch` also runs extrude, revolve, hole, blend, chamfer, tube, sweep, pattern,
  mirror, boolean, spline, datums, materials, component patterns and assembly constraints:
  a sketch and its features, or all constraints of an assembly, are one call. *live* (not yet run in a batch on real NX)
- Design rule topic `workflow`: how to work in few calls, recipes for shafts, plates,
  brackets, assemblies and frame-and-wheel products (real key dimensions, bent tubes,
  detailed wheels, colours), a fast mode (purchased parts as STEP, built in parallel outside
  NX, own parts always native), and one final check before a part counts as done.
- `nx_find_tools` takes `schemas` (1-3): the top hits' schemas come in the same answer,
  one call less per new tool.

## 1.0.5 (2026-12-13)

**Changed**
- Auto mode answers harmless NX dialogs with OK by itself instead of waiting for the
  engineer: NX's update event list ("Ereignisliste aktualisieren", for example when an
  opened part's inter-part expressions point to a part NX cannot find) whatever else it
  offers (OK only accepts the listed events; Delete and Suppress are never pressed), and
  any message box an agent step opened whose only button is OK. The result names each
  answered dialog (`NX_DIALOG_ANSWERED`) and the panel history logs it. Dialogs with a
  real choice, dialogs NXonaut knows (update errors, licence alerts) and everything in
  Ask me first still wait for the engineer.
- The NX panel no longer shows an "untested NX build" badge; it only says so when the
  agent may only read.

## 1.0.3 (2026-11-23)

**Fixed**
- Co-modelling: NXonaut no longer deletes the engineer's own work. Every call compares the
  part with the state its previous call left; objects the engineer made in NX in between
  are theirs. The call says the part changed, and `nx_delete_objects` refuses and rolls
  back a delete that would remove any of them, even as a dependent (`NX_ENGINEER_WORK`),
  unless the engineer agreed.

**Changed**
- Modelling design rules: sketches fully constrained and symmetric where the part is,
  shafts as revolved profiles; finishing a sketch reports its free curves.

## 1.0.2 (2026-11-23)

**Fixed**
- NX started through a site launcher that sets both `UGII_USER_DIR` and `UGII_GROUP_DIR`
  (live: a university install) never started NXonaut by itself and showed no NXonaut tab,
  so every session needed Alt+F8 > Start NXonaut.py. Playing it once now adds a small
  loader and the NXonaut menu and ribbon files to that launcher's own `UGII_USER_DIR`
  (only when it is the engineer's personal folder): from the next NX start NXonaut starts
  with NX and has its tab. They are removed again when NX finds `nx_app` itself. *live*

## 1.0.1 (2026-11-22)

Licence borrowing, and fixes from the live NX 2512 acceptance run (German NX, a university
site install). They pass the fake-NX tests and CI; the items marked *live* still need a
run on real NX.

**New**
- License borrowing: `nx_set_license_borrowing` borrows NX's floating licenses (FlexNet
  `lmborrow`) for a number of days or until a date, so NX works without the VPN;
  `nx_get_license_borrowing` lists borrowed features and their expiry, and
  `nx_finish_license_borrowing` ends the borrow period and can return licenses early.
  The license file decides how long borrowing is allowed. Experimental until the live
  acceptance run.

**Fixed**
- Bill of materials: rows follow the assembly navigator's order (the plate added first
  is item 1), not NX's internal child list, which put a pin first. *live*
- Material: reading several bodies at once reported the first body's material for the
  second (an aluminium part read as steel).
- NX in German: block, cylinder, tube and shell parameters (`length`, `width`, `height`,
  `diameter`, `outer_diameter`, `thickness`) are found although NX names them «Länge»,
  «Breite», «Höhe», «Stärke»; threaded-hole parameters read their German names too. *live*
- NX in German: drawing compare reads the German report (counts of additions, changes
  and deletions, sheets, views and «Beschriftungen» as annotations). *live*
- NX in German: re-importing an expression file with a measured mass («Kilogramm») is
  no longer refused as a unit clash.
- New part in units the site's templates do not offer (no inch template): a clear
  `NX_UNSUPPORTED_OPTION` on `units` before NX, instead of a failed save.
- The small «made with NXonaut» note on a sheet no longer counts as a drawing annotation
  in listings.
- Windows: writing operation records, references and evidence retries for a moment when
  a virus scanner or indexer holds the file (`PermissionError`, WinError 5), so sheet
  borders and `fold` no longer fail on it.

## 1.0.0 (2026-11-21)

First 1.0 release. The new tools below passed the fake-NX tests and CI; the live NX 2512
acceptance run was interrupted before it finished, so they stay Experimental until it
completes.

**New**
- Bill of materials: `nx_get_bill_of_materials` lists the parts of an assembly with item
  number, quantity, material and part attributes (parts only, top level or indented
  with 1.1 numbering), and `nx_export_bill_of_materials` writes it as a CSV Excel opens.
  Experimental until the live acceptance run.
- `nx_list_assembly_constraints` lists an assembly's constraints and says for every
  component whether it is fixed, constrained, broken (a constraint fails) or free.
- Panel: a progress bar for longer jobs (the agent starts its step note with `[3/7]`),
  and a refused step shows what was wrong (`/height must be more than 0`) instead of
  «invalid argument».
- Joints: `nx_create_joint` joins two components as a revolute, cylindrical, slider or
  fixed joint made of assembly constraints (no NX Motion licence needed); drive it with
  `nx_run_motion_sweep`.
- Drawings: a small shaded 3D view top right (drawing rule `pictorial`), and PDF exports
  keep shaded views shaded.
- Drawings: `nx_get_drawing_plan` suggests the views (front = most informative, turned
  parts one view, plates two, others three, plus the shaded 3D view), the sheet size and
  an ISO 5455 scale before a drawing is made.
- Rules: a `naming` topic with selectable schemes for part and file names
  (descriptive, number, number_description or your own pattern); pick one in your rule
  file. Part number and description attributes keep BOM and title block in step.

**Fixed**
- NX in German (2512): expressions in «Millimeter» or «Grad» are lengths and angles
  again, so sizes, heights, sketch dimensions and drafts bind to parameters without the
  `name+0` workaround, and expression imports no longer report a unit clash.
- NX in German: feature parameters (`distance`, `start`, `end`, `angle`, `radius`) are
  found on extrudes, revolves, blends and chamfers although NX names them in German.
- New parts on NX sites with their own templates (falls back to the site's model
  template) and the NXonaut tab with a site launcher that sets its own user folder.
- A base drawing view of a part with several bodies is drawn (all bodies, with a note)
  instead of refused, so multi-body parts need no wrapper assembly.

## 0.2.3 (2026-11-20)

- NXonaut button in NX: an **NXonaut** ribbon tab and an **NXonaut** menu with
  **Start NXonaut**. One click starts the bridge (or says it already runs). It appears
  after an NX restart, when **Start with NX** is on.

## 0.2.2 (2026-11-20)

**New**
- The panel shows the NXonaut version and a line when a newer release is on GitHub
  (checked at most once a day, anonymous; `NXONAUT_UPDATE_CHECK=off` turns it off).
- New drawing sheets get a small «made with NXonaut» note top right, as one named note
  (NXONAUT_MARK) you can delete in one step; `nxonaut_mark: false` leaves it out.
- Engineering rules built in: Claude reads them before it designs shafts, fits, threads
  or drawings (`nx_get_design_rules`). Profiles ISO, CH, DE and US, chosen at install
  (**Engineering standards**). Drawing rules include: nothing overlaps.
- Your own rules in `nxonaut-rules.json` in the workspace win over the profile. Claude
  proposes a rule when you correct it and saves it only after you agree
  (`nx_save_design_rule`).
- Manufacturing rules: Claude decides first how a part is made (casting, machining,
  sheet metal, thermoforming, welding, 3D printing) and models to it, e.g. draft and
  radii on cast parts. Each process has a check step that Claude runs before a part is
  done (draft, wall thickness, radii, bend radii, overhangs).
- Hatching: small cut areas are hatched denser than large ones (ISO 128-50); without a
  given spacing `nx_create_hatch` picks it from the region's size.

**Fixed**
- Pictures of assemblies no longer show the constraint symbols, and `nx_set_visibility`
  hides or shows them (`ac:` refs, or `types: ["constraint"]`).
- Hiding datums, sketches, curves and points in a whole assembly no longer fails when
  NX keeps a sketch curve shown (it follows its sketch); the result counts them.
- A revolve that subtracts from two or more bodies now cuts every body, not only the
  first.
- Saving a component no longer reports a failed save because NX marks the assembly
  that shows it as modified; a note says so instead.
- `align` on two cylinders of different size now makes them coaxial instead of tangent.
- Drawings: a tolerance frame, surface finish symbol, weld symbol or note now starts its
  leader on the side that faces the edge it points to. Before, NX always put it on the
  left, so a leader to an edge on the right ran under the frame.
- Drawings: notes, symbols, tolerance frames and dimensions warn when they lie over
  another annotation or cross a dimension's lines.

## 0.2.1 (2026-11-20)

Same content as the published 0.2.0. A new number because an earlier test build was
also called 0.2.0; with 0.2.1 Claude Desktop clearly sees the update.

- Several Claude chats on one NX take turns, and NX gets a short pause after heavy
  steps such as large drawing views.
- Pure NX information dialogs such as «Ereignisliste aktualisieren» are closed with OK
  and noted in the panel. Every other dialog is only reported, as before.

## 0.2.0 (2026-11-20)

First release after trying NXonaut on a real NX 2512 with Claude Desktop.

**New**
- Install in five steps: download the `.mcpb`, double-click, restart Claude, start NX, ask.
- The NX MCP panel in NX got the NXonaut look: dark night sky, the astronaut, and a
  status pill that says Ready, Working, Waiting for you or NX dialog open. Its step
  history stays short: grouped by part, latest steps only, the rest in Open log.
- Opt-in, anonymous error reports. Off until you say yes; never part names, paths or
  geometry. Reports end up as GitHub issues and feed the weekly build.
- Documentation site with install, settings, troubleshooting and credits, and a short
  README.
- Showcase example: a red bicycle frame modelled by Claude.

**Fixed**
- The workspace field showed `${HOME}` literally (it is now empty, which means
  `C:\Users\<you>\NX_MCP_WORKSPACE`), and a stale `NX_MCP_WORKSPACE` user
  variable could point NX somewhere else. Both are repaired at start now.

**Tested**
- NX 2512.6002: parts, changing a dimension, sketch and extrude, an assembly with fix,
  concentric and touch constraints, STEP export. See
  [Supported NX versions](nx-versions.md).

**Known issues on NX 2512**
- Creating a new part can miss NX's blank template; Claude falls back to another way
  of creating it.
- A feature height cannot yet be bound directly to your own expression; set the value,
  then edit the expression.

## 0.1 (2026-11-20)

First public version, built on skyf0l/siemens-nx-mcp with parts of DreamEnding/NX_MCP,
xuio/NX_MCP and LT60/nx-agent (file snapshots). Claude Desktop extension, Claude Code
plugin, STEP check script.
