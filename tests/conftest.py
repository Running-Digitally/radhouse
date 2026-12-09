"""Shared non-PostgreSQL pytest fixtures for Radhouse."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest


class FixedClock:
    def __init__(self, start: datetime | None = None):
        self.now = start or datetime(2026, 9, 12, 12, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock()
