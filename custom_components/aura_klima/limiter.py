"""Schreibratenbegrenzung je Gerät (min. 30 s Abstand, Änderung >= 0,5 K)."""

from __future__ import annotations

from datetime import datetime

from .const import MIN_WRITE_DELTA_K, MIN_WRITE_INTERVAL_S


class WriteLimiter:
    """Entscheidet, ob ein Wert an ein Gerät geschrieben werden darf.

    Schlüssel ist z. B. ``("climate.x", "temp")`` oder ``("climate.x", "mode")``.
    Zahlen werden nur geschrieben, wenn sie sich um mindestens ``MIN_WRITE_DELTA_K`` vom
    zuletzt geschriebenen Wert unterscheiden; Texte (Modi) bei jeder Änderung.
    Zwischen zwei Schreibvorgängen liegen immer mindestens ``MIN_WRITE_INTERVAL_S`` Sekunden.
    """

    def __init__(self, interval_s: float = MIN_WRITE_INTERVAL_S, delta: float = MIN_WRITE_DELTA_K) -> None:
        self.interval_s = interval_s
        self.delta = delta
        self._last: dict[tuple, tuple[datetime, float | str]] = {}

    def should_write(self, key: tuple, value: float | str, now: datetime, actual: float | str | None = None) -> bool:
        """``actual`` ist der aktuell am Gerät gemeldete Wert (spart unnötige Schreibvorgänge)."""
        if actual is not None and self._same(actual, value, tolerance=self.delta / 2):
            return False
        prev = self._last.get(key)
        if prev is None:
            return True
        when, old = prev
        if (now - when).total_seconds() < self.interval_s:
            return False
        return not self._same(old, value, tolerance=self.delta - 1e-9)

    def commit(self, key: tuple, value: float | str, now: datetime) -> None:
        self._last[key] = (now, value)

    def forget(self, entity_id: str) -> None:
        for key in [k for k in self._last if k[0] == entity_id]:
            del self._last[key]

    @staticmethod
    def _same(a: float | str, b: float | str, tolerance: float) -> bool:
        if isinstance(a, str) or isinstance(b, str):
            return a == b
        return abs(float(a) - float(b)) < tolerance
