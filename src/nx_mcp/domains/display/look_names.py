"""Everyday material words ('chrome', 'black rubber') for NX's visual material library.

NX-free. The library's names differ between NX versions, so a look is not one fixed name
but alternatives of words, best first: the first alternative with a library material whose
name and category hold all its words decides, and among those the name with the fewest
other words wins ('Chrome' before 'Chrome Scratched Blue'). Exact library names never
come here: ``visual.resolve_material`` tries them first.
"""

from __future__ import annotations

import re

Words = tuple[str, ...]
# Finishes that change what the word promises: only taken when the look asks for them.
UNASKED = frozenset(
    [
        "brushed",
        "satin",
        "matte",
        "rough",
        "scratched",
        "rusty",
        "rusted",
        "painted",
        "paint",
        "printed",
        "coated",
        "clearcoat",
        "corroded",
        "worn",
        "hammered",
        "knurled",
        "perforated",
        "mesh",
        "plastic",
        "glass",
        "wood",
        "fabric",
        "leather",
        "oiled",
        "wrinkled",
        "textured",
        "cast",
        "anodized",
    ]
)
SPELLINGS = {
    "aluminium": "aluminum",
    "grey": "gray",
    "colour": "color",
    "polish": "polished",
    "metalic": "metallic",
    "matt": "matte",
    "anodised": "anodized",
    "tyre": "tire",
}
LOOKS: dict[str, tuple[Words, ...]] = {
    "chrome": (("chrome",), ("chromium",), ("steel", "polished")),
    "brushed chrome": (("chrome", "brushed"), ("chrome", "satin"), ("steel", "brushed")),
    "steel": (("steel",), ("stainless",)),
    "polished steel": (("steel", "polished"), ("stainless", "polished"), ("chrome",)),
    "brushed steel": (("steel", "brushed"), ("stainless", "brushed"), ("metal", "brushed")),
    "stainless steel": (("stainless", "steel"), ("stainless",), ("steel",)),
    # NX 2512 has no black oxide: a satin black paint looks like it (live: Iron is light grey)
    "black steel": (("steel", "black"), ("oxide", "black"), ("paint", "satin", "black")),
    "aluminum": (("aluminum",),),
    "polished aluminum": (("aluminum", "polished"), ("aluminum",)),
    "brushed aluminum": (("aluminum", "brushed"), ("aluminum", "satin"), ("metal", "brushed")),
    "cast aluminum": (("aluminum", "cast"), ("aluminum", "sandblasted"), ("aluminum",)),
    "cast iron": (("iron", "cast"), ("iron",), ("metal", "cast"), ("metal", "rough")),
    "titanium": (("titanium",),),
    "brass": (("brass",),),
    "bronze": (("bronze",), ("brass",)),
    "copper": (("copper",),),
    "gold": (("gold",),),
    "silver": (("silver",),),
    "rubber": (("rubber", "black"), ("rubber",), ("tire",)),
    "plastic": (("plastic", "gray"), ("abs", "gray"), ("plastic",)),
    "glass": (("glass", "clear"), ("glass",)),
    "wood": (("oak",), ("wood",)),
    "carbon": (("carbon", "fiber"), ("carbon", "fibre"), ("carbon",)),
}
COLORS = ("black", "white", "gray", "red", "blue", "green", "yellow", "orange", "silver")
for _color in COLORS:
    LOOKS[f"{_color} paint"] = (
        ("paint", "gloss", _color),
        ("paint", "glossy", _color),
        ("car", "paint", _color),
        ("paint", "metallic", _color),
        ("paint", _color),
        ("painted", _color),
    )
    LOOKS[f"{_color} plastic"] = (
        ("plastic", _color),
        ("abs", _color),
        ("polypropylene", _color),
    )
    LOOKS[f"{_color} rubber"] = (("rubber", _color),)


def words(text) -> list[str]:
    """Lower-case words of a name, spellings unified."""
    split = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(text)).casefold()
    return [SPELLINGS.get(w, w) for w in re.findall(r"[a-z0-9]+", split)]


def _is(word: str, other: str) -> bool:
    """Same word, singular or plural ('paint' and the category 'Paints')."""
    return word == other or word + "s" == other or word + "es" == other


def look_of(text) -> str | None:
    """The look ``text`` names, its words in any order ('paint red'); None: not a look."""
    given = sorted(words(text))
    return next((name for name in LOOKS if sorted(name.split()) == given), None)


def find(text, entries) -> tuple[str, str] | None:
    """``(name, category)`` of the ``[(category, name)]`` library entry that shows the
    look ``text`` best; None when it is no look or the library has nothing for it."""
    look = look_of(text)
    if look is None:
        return None
    split = [(name, category, words(name), words(category)) for category, name in entries]
    asked = set(look.split())
    for wanted in LOOKS[look]:
        ranked = []
        for name, category, own, group in split:
            if not all(any(_is(w, o) for o in own + group) for w in wanted):
                continue
            extra = [o for o in own if not any(_is(w, o) for w in wanted)]
            if any(o in UNASKED and o not in asked for o in extra):
                continue
            by_name = sum(1 for w in wanted if any(_is(w, o) for o in own))
            ranked.append((-by_name, len(extra), len(name), name, category))
        if ranked:
            best = min(ranked)
            return best[3], best[4]
    return None
