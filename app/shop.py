"""Boutique : catalogue + réservations + horloge, partagés par tous les modes."""

from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass, field
from pathlib import Path

from app import settings
from app.clock import Clock, SystemClock
from app.tools.catalog import Catalog
from app.tools.pickup import BookingStore

DATA_FILES = ("curated_catalog.json", "bookings.json")


def ensure_data(data_dir: Path, assets_dir: Path | None = None) -> None:
    """Copie les sources de vérité vers data/ au premier lancement (jamais d'écrasement)."""
    assets_dir = assets_dir or settings.ASSETS_DIR
    data_dir.mkdir(parents=True, exist_ok=True)
    for name in DATA_FILES:
        target = data_dir / name
        if target.exists():
            continue
        source = assets_dir / name
        if not source.exists():
            raise FileNotFoundError(
                f"{source} introuvable : placez {name} dans data/ ou définissez CANDY_ASSETS_DIR."
            )
        shutil.copyfile(source, target)


@dataclass
class Shop:
    catalog: Catalog
    bookings: BookingStore
    clock: Clock
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)

    @classmethod
    def load(cls, data_dir: Path, clock: Clock | None = None) -> Shop:
        return cls(
            catalog=Catalog.load(data_dir / "curated_catalog.json"),
            bookings=BookingStore(data_dir / "bookings.json"),
            clock=clock or SystemClock(),
        )
