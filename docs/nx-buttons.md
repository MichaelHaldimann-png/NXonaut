# Buttons in NX

The **NXonaut** tab in NX has a button for whole tasks. They run in NX itself: no Claude,
no tokens. Each acts on the part you see, shows its steps on the NXonaut panel and ends
with a report in NX's Information window.

| Button | What it does |
| --- | --- |
| Start NXonaut | Starts the connection for Claude, or shows that it runs |
| Show or Hide Panel | Shows the NXonaut panel, or hides it |
| Finish Part | Checks the part (an assembly also for clashes), makes the dimensioned drawing when there is none, and exports STEP and PDF into one folder |
| Create Drawing | New sheet with views, a shaded picture, frame, title block and dimensions; sheet size and scale are chosen for the part |
| Dimension and Fill In | Dimensions the views of the open sheet that have none and fills in empty title-block cells |
| Check Part | Lists errors, warnings and sketches that are not fully constrained |
| FEM Analysis | You pick the fixed faces and the loaded faces and enter the force; shows stress, deformation and safety. Needs Simcenter and a material on the part |
| Explode | Explodes the assembly in the picture; click again to put it back together. Constraints and positions stay unchanged |
| Check Clashes | Lists components that overlap |
| Export STEP and PDF | Into a new folder `exports/<part>` in the NXonaut workspace |
| Save All | NX's own Save All |
| Change Log | Opens what NXonaut changed in this part |

Good to know:

- A button only adds. It never changes or deletes dimensions, filled title-block cells or
  drawings that are there, and only Save All saves the part. NX's Undo takes a step back.
- Automatic dimensions are a start, not a release: positions from the left and bottom edge,
  hole, thread and arc sizes, pitch circles, shaft diameters and centre lines. Fits and
  tolerances are yours to add: a button cannot know what a surface is for. Assembly drawings get no dimensions.
- At the end the button checks the finished sheet: it centres its dimension texts, moves the
  ones something lies over, and names in the report what it could not fix. Your own texts stay
  where they are; faults on them are only counted.
- With Claude: ask for a drawing of the part. Claude makes the same drawing in one step and
  adds the fits of the functional surfaces; it asks when a function is unclear.
- FEM Analysis is locked until the FEM tool has passed its first test on live NX.
- For the force, `500` presses against the face; `1.5 kN` and a direction (`500 -Z`) work too.
