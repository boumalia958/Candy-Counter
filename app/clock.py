"""Horloge injectable : le code ne lit jamais la date système en direct (tests déterministes)."""

from __future__ import annotations

from datetime import date
from typing import Protocol


class Clock(Protocol):
    def today(self) -> date: ...


class SystemClock:
    def today(self) -> date:
        return date.today()


class FixedClock:
    """Horloge figée ; `set()` simule le passage du temps."""

    def __init__(self, today: date) -> None:
        self._today = today

    def today(self) -> date:
        return self._today

    def set(self, day: date) -> None:
        self._today = day
