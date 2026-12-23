# Examples

## An alloy car rim in two colour schemes

One sentence to Claude, in German:

> *Modelliere eine 18-Zoll-Leichtmetallfelge in zwei Farbvarianten, mit Fertigungszeichnung.*
> (Model an 18-inch alloy car rim in two colour schemes, with a production drawing.)

Claude built an 8J x 18 rim in NX 2512 (offset 45 mm, five holes on a 112 mm bolt circle,
57.1 mm centre bore): a revolved barrel and disc, ten spoke windows with 2° draft, 60°
conical bolt seats, lightening pockets in the hub, a valve hole and cast radii of 3 to
5 mm, with the machined faces left sharp. With A356 cast aluminium assigned it weighs
12.6 kg. Each area has its own finish: bright machined front, black spoke sides and a red
barrel, or bronze spokes with a black barrel. Then an A3 production drawing to Swiss
practice (first-angle projection): front view, section, rim profile and bolt seat details,
datums A and B with position and runout tolerances, a rim data table and a filled-in title
block, exported to PDF.

<p align="center">
  <img src="assets/examples/alloy-rim.png" width="440" alt="Alloy car rim in two colour schemes, silver with a red barrel and bronze with a black barrel, modelled in NX by Claude" />
  <img src="assets/examples/alloy-rim-drawing.png" width="440" alt="A3 production drawing of the rim with section, details, tolerances and rim data table" />
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512.</sub>
</p>

## A red road bike frame

One sentence to Claude, in German:

> *Modelliere einen schnellen roten Fahrradrahmen mit Schweisszeichnung.*
> (Model a fast red bike frame with a welding drawing.)

Claude built a parametric diamond frame in NX 2512: tube centrelines in a fully
constrained sketch driven by expressions (seat and head angle, reach, stack, tube sizes),
11 separate steel tubes and dropouts with coped (fishmouth) ends, checked for 14 weld
seams with no overlap. Then an A2 welding drawing with three views, main dimensions,
ISO 2553 fillet weld symbols, a parts list and a weld table, exported to PDF.
From the prompt to the finished PDF took about 11 minutes: some 8 for the model and
3 for the drawing.

<p align="center">
  <img src="assets/examples/bike-frame.png" width="440" alt="Red road bike frame modelled in NX by Claude" />
  <img src="assets/examples/bike-frame-drawing.png" width="440" alt="Welding drawing of the bike frame with weld symbols, parts list and weld table" />
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512, in about 11 minutes.</sub>
</p>

## A gearbox shaft with a production drawing

One sentence to Claude, in German:

> *Modelliere eine Getriebewelle mit Fertigungszeichnung.*
> (Model a gearbox shaft with a production drawing.)

Claude built a stepped shaft in NX 2512 from one revolved profile: k6 bearing and
coupling seats, an m6 gear seat, keyways for DIN 6885 keys, DIN 471 retaining-ring
grooves, a thread undercut, an M30x1.5 thread, DIN 332 centre holes, shoulder radii and
chamfers, plus the two keys as a small assembly. Then an A3 production drawing to Swiss
practice (first-angle projection): fits on every diameter, chained lengths below the
shaft, keyway sections, groove details, datums A and B with circular runout, surface
finish symbols, notes and a filled-in title block, exported to PDF.

<p align="center">
  <img src="assets/examples/shaft.png" width="440" alt="Stepped gearbox shaft with two keys modelled in NX by Claude" />
  <img src="assets/examples/shaft-drawing.png" width="440" alt="Production drawing of the shaft with fits, runout tolerances, sections and details" />
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512.</sub>
</p>

## A workbench assembly from aluminium slot profiles

One sentence to Claude, in German:

> *Baue eine Werkbank aus Alu-Nutprofilen als Baugruppe, mit Zeichnung und Stückliste.*
> (Build a workbench from aluminium slot profiles as an assembly, with a drawing and parts list.)

Claude modelled a generic 40 x 40 slot-8 profile from its cross-section, with the length
as a parameter, and cut it to 850, 1420 and 670 mm. It added corner brackets, levelling
feet and a 1500 x 750 worktop, then assembled the 27 components in NX 2512 with
59 assembly constraints (touch, align, distance, concentric), all solved. Then an A2
assembly drawing to Swiss practice (first-angle projection): front, side and isometric
views, overall dimensions, balloons, a parts list with the cut lengths and a filled-in
title block, exported to PDF.

<p align="center">
  <img src="assets/examples/workbench.png" width="440" alt="Workbench of aluminium slot profiles with a wooden worktop, modelled in NX by Claude" />
  <img src="assets/examples/workbench-drawing.png" width="440" alt="Assembly drawing of the workbench with views, dimensions and balloons" />
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512.</sub>
</p>

## A spur gearbox assembly with an exploded view

One sentence to Claude, in German:

> *Konstruiere ein einstufiges Stirnradgetriebe als Baugruppe, mit Explosionsansicht und Zusammenbauzeichnung.*
> (Design a single-stage spur gearbox as an assembly, with an exploded view and an assembly drawing.)

Claude modelled a split cast housing (cast radii on every unmachined edge, machined faces left sharp), an input shaft with an integral pinion and an output
shaft with a gear (involute teeth, module 2, 19 and 57 teeth, ratio 3 : 1, centre
distance 76 mm), four ball bearings, two shaft seals, four bearing caps, an inspection
cover and the bolts. It assembled the 42 components in NX 2512 with assembly constraints
and component patterns, ran an interference check (clean apart from the thread engagement
of the bolts) and measured the centre distance at 76.000 mm. Then an exploded view and an
A2 assembly drawing to Swiss practice (first-angle projection): two sections through the
shafts, an exploded isometric view, balloons, a parts list, a gear data table and a
filled-in title block, exported to PDF.

<p align="center">
  <img src="assets/examples/gearbox.png" width="440" alt="Coloured exploded view of a single-stage spur gearbox with a green cast housing, shafts, gears, bearings and bolts, modelled in NX by Claude" />
  <img src="assets/examples/gearbox-drawing.png" width="440" alt="A2 assembly drawing of the gearbox with sections, exploded view, balloons and parts list" />
  <br /><sub>Modelled and drawn by NXonaut with Claude in NX 2512.</sub>
</p>
