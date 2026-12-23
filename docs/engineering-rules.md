# Designed to standards from the start

NXonaut brings engineering rules with it, so Claude designs the way a careful engineer
would: fits for bearing seats, keys, undercuts, chamfers and thread runouts on shafts,
and drawings with the right projection method, general tolerances, a filled title block
and nothing overlapping. It also thinks about how the part is made: a cast housing gets
draft and radii, a sheet-metal part proper bend radii, and every part is checked against
its process before Claude calls it done. You pick the standard once when you install: **ISO**, **CH**,
**DE** or **US** (ASME, third-angle).

Your own way of working comes on top. When you correct Claude ("our shafts are always
42CrMo4"), it suggests a rule and, once you agree, saves it to `nxonaut-rules.json` in
your workspace. The shipped standards stay untouched.

The rules get better with every report: if Claude got a standard wrong or a rule is
missing, [open an issue](https://github.com/MichaelHaldimann-png/NXonaut/issues/new/choose)
and it goes into the next release for everyone.
