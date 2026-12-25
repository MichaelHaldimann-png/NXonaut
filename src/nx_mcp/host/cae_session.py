"""NX's session as every NXonaut call sees it, safe while a FEM or SIM is in front (NX-free).

``Parts.Display`` and ``Parts.Work`` are typed ``Part`` in NXOpen: while the displayed or
work part is a Simcenter ``.fem``/``.sim`` (a ``BasePart`` that is no ``Part``) NX 2512
refuses both reads with 3520028 "Part file is not a .prt file" (German: "Teiledatei ist
keine .prt-Datei."). Every call reads them (gates, marks, status, tools), so one FEM tab
in front made every NXonaut call fail. :func:`wrap` hands out the session with a
``Parts`` whose ``Display``/``Work`` fall back to ``BaseDisplay``/``BaseWork``, which
return any part kind; everything else goes straight to NX. A tool that needs a real
``.prt`` is refused by ``Tx.part`` (``core.tx.is_cae``) with a clear message."""

from __future__ import annotations

from nx_mcp.core.tx import is_cae

__all__ = ["Parts", "Session", "is_cae", "wrap"]


class Parts:
    """``session.Parts`` with ``Display``/``Work`` readable while a CAE part is in front."""

    __slots__ = ("_raw",)

    def __init__(self, raw) -> None:
        object.__setattr__(self, "_raw", raw)

    @property
    def Display(self):  # noqa: N802 - NXOpen's name
        return _read(self._raw, "Display", "BaseDisplay")

    @property
    def Work(self):  # noqa: N802 - NXOpen's name
        return _read(self._raw, "Work", "BaseWork")

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __setattr__(self, name, value) -> None:
        setattr(self._raw, name, value)

    def __iter__(self):
        return iter(self._raw)

    def __len__(self) -> int:
        return len(self._raw)

    def __contains__(self, item) -> bool:
        return item in self._raw


class Session:
    """NX's session with :class:`Parts` in place of ``session.Parts``; all else is NX's."""

    __slots__ = ("_raw",)

    def __init__(self, raw) -> None:
        object.__setattr__(self, "_raw", raw)

    @property
    def Parts(self):  # noqa: N802 - NXOpen's name
        return Parts(self._raw.Parts)

    @property
    def raw(self):
        """NX's own session object, for an NXOpen call that takes the session itself."""
        return self._raw

    def __getattr__(self, name):
        return getattr(self._raw, name)

    def __setattr__(self, name, value) -> None:
        setattr(self._raw, name, value)


def wrap(session):
    """``session`` wrapped once (a wrapped session is returned as it is)."""
    return session if isinstance(session, Session) or session is None else Session(session)


def _read(parts, name: str, base: str):
    try:
        return getattr(parts, name)
    except AttributeError:
        raise
    except Exception:  # noqa: BLE001 - NX 3520028 while a CAE part is displayed or work
        fallback = getattr(parts, base, None)
        if fallback is None:
            raise
        return fallback
