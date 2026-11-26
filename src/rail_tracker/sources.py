"""Explicit local sources for normalized imports and synthetic demonstrations."""

from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Protocol
from .models import ImportBatch


class Source(Protocol):
    def collect(self) -> ImportBatch: ...


class JsonFileSource:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def collect(self) -> ImportBatch:
        with self.path.open("rb") as f:
            raw = f.read(10_000_001)
        if len(raw) > 10_000_000:
            raise ValueError("import exceeds 10 MB")
        return ImportBatch.model_validate_json(raw)


def demo():
    now = datetime.now(timezone.utc).replace(hour=12, minute=0, second=0, microsecond=0)
    return ImportBatch.model_validate(
        {
            "routes": [
                {
                    "id": "demo-route",
                    "name": "Демонстрационный маршрут",
                    "coordinates": [[37.62, 55.75], [38.0, 55.9], [39.0, 56.0]],
                    "geometry_source": "synthetic",
                }
            ],
            "trips": [
                {
                    "id": "synthetic-001-" + now.date().isoformat(),
                    "route_id": "demo-route",
                    "origin_date": now.date().isoformat(),
                    "number": "001",
                    "source_id": "synthetic",
                    "stops": [
                        {
                            "name": "А",
                            "chainage": 0,
                            "arrival": now.isoformat(),
                            "departure": now.isoformat(),
                        },
                        {
                            "name": "Б",
                            "chainage": 1,
                            "arrival": (now + timedelta(hours=2)).isoformat(),
                            "departure": (now + timedelta(hours=2)).isoformat(),
                        },
                    ],
                }
            ],
        }
    )


class SyntheticSource:
    def collect(self) -> ImportBatch:
        return demo()
