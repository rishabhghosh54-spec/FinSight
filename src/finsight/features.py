"""Compute strictly prior behavioral features from a chronological event stream."""

from collections import deque
from dataclasses import dataclass, field
from itertools import groupby
from math import asin, cos, isfinite, radians, sin, sqrt
from operator import itemgetter

EARTH_RADIUS_KM = 6371.0088


def haversine(lat, lon, merchant_lat, merchant_lon):
    """Return spherical distance in kilometers, or None for unavailable coordinates."""
    coordinates = (lat, lon, merchant_lat, merchant_lon)
    if any(value is None or not -limit <= value <= limit
           for value, limit in zip(coordinates, (90, 180, 90, 180), strict=True)):
        return None
    lat1, lat2 = radians(lat), radians(merchant_lat)
    half_lat = (lat2 - lat1) / 2
    half_lon = radians(merchant_lon - lon) / 2
    a = sin(half_lat)**2 + cos(lat1) * cos(lat2) * sin(half_lon)**2
    return 2 * EARTH_RADIUS_KM * asin(sqrt(min(1.0, max(0.0, a))))


@dataclass
class CardHistory:
    count: int = 0
    amount_count: int = 0
    scale: float = 0.0
    mean: float = 0.0
    m2: float = 0.0
    last_time: int | None = None
    hour: deque = field(default_factory=deque)
    day: deque = field(default_factory=deque)
    merchants: set = field(default_factory=set)
    categories: set = field(default_factory=set)

    def observe(self, timestamp, amount, merchant, category):
        self.count += 1
        self.last_time = timestamp
        self.hour.append(timestamp)
        self.day.append(timestamp)
        if merchant is not None:
            self.merchants.add(merchant)
        if category is not None:
            self.categories.add(category)
        if amount is not None:
            # Keep Welford's running values in units of the largest observed magnitude.
            if abs(amount) > self.scale:
                factor = self.scale / abs(amount)
                self.mean *= factor
                self.m2 *= factor**2
                self.scale = abs(amount)
            scaled_amount = amount / self.scale if self.scale else 0.0
            self.amount_count += 1
            delta = scaled_amount - self.mean
            self.mean += delta / self.amount_count
            self.m2 += delta * (scaled_amount - self.mean)

    def snapshot(self, timestamp, amount, merchant, category):
        for window, duration in ((self.hour, 3600), (self.day, 86400)):
            while window and window[0] < timestamp - duration:
                window.popleft()
        mean = self.mean * self.scale if self.amount_count else None
        stddev = None
        if self.amount_count >= 2:
            stddev = sqrt(max(0.0, self.m2) / (self.amount_count - 1)) * self.scale
            if not isfinite(stddev):
                stddev = None
        ratio = amount / mean if amount is not None and mean else None
        if ratio is not None and not isfinite(ratio):
            ratio = None
        return (
            self.count, mean, stddev, ratio, len(self.hour), len(self.day),
            None if self.last_time is None else timestamp - self.last_time,
            None if merchant is None else merchant in self.merchants,
            None if category is None else category in self.categories,
        )


def score_events(events, minimum_history):
    """Yield split and feature rows, delaying updates through every global time tie."""
    histories = {}
    for timestamp, group in groupby(events, key=itemgetter(5)):
        pending = []
        for split, row, txn, card, displayed, _, amount, merchant, category, *coords in group:
            history = histories.get(card)
            if history is None:
                history = histories[card] = CardHistory()
            prior = history.snapshot(timestamp, amount, merchant, category)
            pending.append((history, amount, merchant, category))
            yield split, (
                row, txn, card, displayed, timestamp, amount, *prior, haversine(*coords),
                history.count == 0, history.count < minimum_history,
            )
        for history, amount, merchant, category in pending:
            history.observe(timestamp, amount, merchant, category)
