from datetime import datetime, timezone
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Stop(StrictModel):
    name: str = Field(min_length=1, max_length=200)
    chainage: float = Field(ge=0, le=1)
    arrival: datetime
    departure: datetime

    @field_validator("arrival", "departure")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("time must include timezone")
        return value.astimezone(timezone.utc)

    @model_validator(mode="after")
    def order(self):
        if self.departure < self.arrival:
            raise ValueError("departure before arrival")
        return self


class Route(StrictModel):
    id: str = Field(min_length=1, max_length=120)
    name: str = Field(min_length=1, max_length=200)
    coordinates: list[tuple[float, float]] = Field(min_length=2, max_length=10000)
    geometry_source: str = Field(default="unknown", min_length=1, max_length=200)

    @field_validator("coordinates")
    @classmethod
    def valid_coordinates(cls, value):
        if any(not (-180 <= x <= 180 and -90 <= y <= 90) for x, y in value):
            raise ValueError("invalid coordinate")
        if all(p == value[0] for p in value):
            raise ValueError("zero-length geometry")
        return value


class Trip(StrictModel):
    id: str = Field(min_length=1, max_length=200)
    route_id: str = Field(min_length=1, max_length=120)
    origin_date: str = Field(min_length=10, max_length=10)
    number: str = Field(min_length=1, max_length=120)
    source_id: str = Field(min_length=1, max_length=120)
    stops: list[Stop] = Field(min_length=2, max_length=200)

    @model_validator(mode="after")
    def order(self):
        from datetime import date

        date.fromisoformat(self.origin_date)
        if any(
            a.chainage >= b.chainage or a.departure > b.arrival
            for a, b in zip(self.stops, self.stops[1:])
        ):
            raise ValueError("stops must be ordered")
        return self


class Observation(StrictModel):
    source_id: str = Field(min_length=1, max_length=120)
    event_id: str = Field(min_length=1, max_length=200)
    trip_id: str = Field(min_length=1, max_length=200)
    stop_index: int = Field(ge=0)
    kind: Literal["arrival", "departure"]
    time: datetime

    @field_validator("time")
    @classmethod
    def aware(cls, value):
        if value.tzinfo is None:
            raise ValueError("time must include timezone")
        return value.astimezone(timezone.utc)


class ImportBatch(StrictModel):
    routes: list[Route] = Field(default_factory=list, max_length=1000)
    trips: list[Trip] = Field(default_factory=list, max_length=10000)
    observations: list[Observation] = Field(default_factory=list, max_length=100000)
