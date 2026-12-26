"""Noise of lines, railways and plants over the cells of the map.

A cell can be a kilometre wide, and a line is loud within some 100 m of it. The
level at the middle of the cell then misses the line, or takes it for the whole
cell. So every cell gets three levels, as powers over thermal noise:

    average   the mean power over the cell: what the map shows and scores
    upper     the loudest spot of the cell, at the upper end of what is known
    middle    at the middle of the cell, for the spots that the map names

Cells beside a source are looked at in many spots, each averaged over its own
width (`_beside_line`, `_point_weights`), so that a line between two spots counts.
All lines of a kind count by the nearest one: mappers split a line into many ways
and draw every track of a railway. Plants and substations add up.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from .linenoise import Source, estimate, same_level

SPOTS = 8  # a cell beside a line or a point is looked at in 8 x 8 spots
OUTLINE_SPOT_M = 50.0  # and one beside a plant with an outline in finer ones,
MAX_SPOTS = 16  # up to 16 x 16
NEAR = 2.5  # half cells: from there on the level hardly bends across a cell
CHUNK = 64  # segments or points at a time: some MB of memory, whatever the area holds
# Levels are looked up by distance: 16 steps per octave from 1 m to 400 km.
STEPS = 16
NODES = np.exp2(np.arange(300) / STEPS)


@dataclass
class LineNoise:
    """Powers over thermal noise (1 = as strong as it), per cell."""

    average: np.ndarray
    upper: np.ndarray
    middle: np.ndarray


@dataclass
class _Grid:
    x: np.ndarray  # metres east of the centre, per column
    y: np.ndarray  # metres north of it, per row
    half: float  # half a cell

    def __post_init__(self):
        self.shape = len(self.y), len(self.x)
        self.cells = len(self.y) * len(self.x)
        self.near = np.float32((NEAR * self.half) ** 2)  # squared, for cells looked at in spots

    def spots(self, cells: np.ndarray, side: int) -> tuple[np.ndarray, np.ndarray]:
        """x and y of side x side spots in each of these cells (flat numbers)."""
        off = ((np.arange(side) + 0.5) / side * 2 - 1) * self.half
        row, col = np.divmod(cells, len(self.x))
        x = self.x[col][:, None] + np.tile(off, side)
        y = self.y[row][:, None] + np.repeat(off, side)
        return x.astype(np.float32), y.astype(np.float32)


# --- levels by distance -------------------------------------------------------


def _beside_line(power: np.ndarray, half: float) -> np.ndarray:
    """Mean power over a strip of 2 x half metres, by the distance of its middle
    from a line: the spot or cell counts what is loud right beside the line."""
    at = np.concatenate([[0.0], NODES])
    p = np.concatenate([power[:1], power])
    total = np.concatenate([[0.0], np.cumsum((p[1:] + p[:-1]) / 2 * np.diff(at))])
    low = NODES - half
    before = np.sign(low) * np.interp(np.abs(low), at, total)
    return (np.interp(NODES + half, at, total) - before) / (2 * half)


def _point_weights(half: float) -> np.ndarray:
    """What each distance from a point counts in the mean over a disc as large as a
    square of 2 x half metres, by the distance of its middle from the point."""
    disc = 2 * half / math.sqrt(math.pi)
    d, r = NODES[:, None], NODES[None, :]
    with np.errstate(invalid="ignore"):
        angle = np.arccos(np.clip((r * r + d * d - disc * disc) / (2 * r * d), -1, 1))
    weights = angle * r * np.gradient(NODES)
    weights /= np.maximum(weights.sum(1, keepdims=True), 1e-30)
    far = NODES / disc > 6  # hardly any bend across the disc
    weights[far] = np.eye(len(NODES))[far]
    return weights


class _Table:
    """A power by distance, ready to be looked up between its nodes."""

    def __init__(self, values: np.ndarray):
        self.values = values.astype(np.float32)
        self.step = np.diff(self.values, append=self.values[-1:])


class _At:
    """Where squared distances lie between the nodes, for any table over them."""

    def __init__(self, squared: np.ndarray):
        at = np.log2(np.maximum(squared, 1.0)) * (STEPS / 2)
        at = np.minimum(at, len(NODES) - 1.001)
        self.low = at.astype(np.int32)
        self.part = (at - self.low).astype(np.float32)

    def __call__(self, table: _Table) -> np.ndarray:
        found = table.step[self.low]
        found *= self.part
        found += table.values[self.low]
        return found


class _Levels:
    """The power of one kind of source at one frequency, by distance."""

    def __init__(self, source: Source, level: np.ndarray, half: float):
        self.power = 10 ** (level / 10)
        most = self.power * 10 ** (source.up / 10)
        self.middle, self.loudest = _Table(self.power), _Table(most)
        # The nearest spot of a far cell is about 1.2 half cells closer than its middle.
        self.upper = _Table(np.interp(np.maximum(NODES - 1.2 * half, 1.0), NODES, most))


def _levels(kind: str, kv: float, freq: float, half: float) -> _Levels | None:
    source, level = estimate(kind, kv, NODES, freq)
    return None if source is None else _Levels(source, level, half)


# --- distances ----------------------------------------------------------------


def _to_segments(x, y, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Squared distance of points from segments; x and y broadcast against the
    first axis of a and b (n, 2), which comes first in the answer."""
    more = (slice(None),) + (None,) * (np.ndim(x) - 1)
    ax, ay = a[:, 0][more], a[:, 1][more]
    dx, dy = (b - a)[:, 0][more], (b - a)[:, 1][more]
    x, y = x - ax, y - ay
    length = np.maximum(dx * dx + dy * dy, 1e-6)
    t = np.clip((x * dx + y * dy) / length, 0, 1)
    x, y = x - t * dx, y - t * dy
    return x * x + y * y


def _inside(x, y, a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """Whether points lie inside the rings made of these segments (even-odd, so
    that holes and several parts need no order). x and y as in _to_segments."""
    more = (slice(None),) + (None,) * (np.ndim(x) - 1)
    ax, ay, bx, by = a[:, 0][more], a[:, 1][more], b[:, 0][more], b[:, 1][more]
    rise = np.where(ay == by, 1.0, by - ay)
    crossed = ((ay > y) != (by > y)) & (x < (bx - ax) * (y - ay) / rise + ax)
    return np.logical_xor.reduce(crossed, axis=0)


# --- the three shapes of source -----------------------------------------------


class _Sum:
    """Adds up powers per frequency."""

    def __init__(self, shape: tuple[int, int], freqs: int):
        self.shape = shape
        self.fields = [np.zeros((3, shape[0] * shape[1])) for _ in range(freqs)]

    def add(self, k: int, average, upper, middle) -> None:
        for total, part in zip(self.fields[k], (average, upper, middle), strict=True):
            total += part

    def result(self) -> list[LineNoise]:
        return [LineNoise(*(f.reshape(self.shape) for f in fields)) for fields in self.fields]


def _chunks(n: int):
    return (slice(i, i + CHUNK) for i in range(0, n, CHUNK))


def _ways(grid: _Grid, a: np.ndarray, b: np.ndarray, levels: list, out: _Sum) -> None:
    """Lines of one kind: every place counts the nearest of them."""
    x, y = grid.x[None, None, :], grid.y[None, :, None]
    middle = np.full(grid.cells, np.inf, np.float32)
    spots = np.full((grid.cells, SPOTS * SPOTS), np.inf, np.float32)
    for part in _chunks(len(a)):
        squared = _to_segments(x, y, a[part], b[part]).reshape(-1, grid.cells)
        np.minimum(middle, squared.min(0), out=middle)
        cell, segment = np.nonzero((squared < grid.near).T)
        if not cell.size:
            continue
        sx, sy = grid.spots(cell, SPOTS)
        found = _to_segments(sx, sy, a[part][segment], b[part][segment])
        first = np.flatnonzero(np.diff(cell, prepend=-1))
        cell = cell[first]
        spots[cell] = np.minimum(spots[cell], np.minimum.reduceat(found, first, axis=0))
    near = np.flatnonzero(middle < grid.near)
    width = grid.half / SPOTS
    at, at_spots = _At(middle), _At(spots[near])
    nearest = _At(_less(spots[near], width))
    for k, lv in enumerate(levels):
        if lv is None:
            continue
        average, upper = at(_Table(_beside_line(lv.power, grid.half))), at(lv.upper)
        average[near] = at_spots(_Table(_beside_line(lv.power, width))).mean(1)
        upper[near] = nearest(lv.loudest)
        out.add(k, average, upper, at(lv.middle))


def _less(spots: np.ndarray, width: float) -> np.ndarray:
    """Squared distance of the nearest edge of the nearest spot."""
    return np.maximum(np.sqrt(spots.min(1, initial=np.inf)) - width, 0) ** 2


def _sites(squared: np.ndarray, near: tuple, spots: np.ndarray, nearest: np.ndarray,
           levels: list, far: list, close: list, out: _Sum) -> None:  # fmt: skip
    """Adds plants, substations or turbines up, a row of squared distances for each.
    near is the (row, cell) of each cell close to one, with its spots and its
    nearest spot. far and close are the tables for a whole cell and for a spot."""
    at, at_spots, at_nearest = _At(squared), _At(spots), _At(nearest)
    for k, lv in enumerate(levels):
        if lv is None:
            continue
        average, upper = at(far[k]), at(lv.upper)
        average[near] = at_spots(close[k]).mean(1)
        upper[near] = at_nearest(lv.loudest)
        out.add(k, average.sum(0), upper.sum(0), at(lv.middle).sum(0))


def _points(grid: _Grid, points: np.ndarray, levels: list, out: _Sum, weights: Callable) -> None:
    """Sites known as a point."""
    far, close = (
        [lv and _Table(weights(half) @ lv.power) for lv in levels]
        for half in (grid.half, grid.half / SPOTS)
    )
    for part in _chunks(len(points)):
        px, py = points[part, 0], points[part, 1]
        dx = np.abs(grid.x[None, :] - px[:, None])
        dy = np.abs(grid.y[None, :] - py[:, None])
        squared = (dx[:, None, :] ** 2 + dy[:, :, None] ** 2).reshape(-1, grid.cells)
        point, cell = near = np.nonzero(squared < grid.near)
        sx, sy = grid.spots(cell, SPOTS)
        spots = (sx - px[point, None]) ** 2 + (sy - py[point, None]) ** 2
        row, col = np.divmod(cell, grid.x.size)
        nearest = sum(np.maximum(d - grid.half, 0) ** 2 for d in (dx[point, col], dy[point, row]))
        _sites(squared, near, spots, nearest, levels, far, close, out)


def _from_outline(grid: _Grid, a: np.ndarray, b: np.ndarray, side: int) -> tuple:
    """Squared distance of every cell from one outline, 0 inside, and for the cells
    close to it: which they are, and the same for their spots."""
    x, y = grid.x, grid.y
    longest = math.sqrt(float(((b - a) ** 2).sum(1).max()))
    # Far away the nearest corner will do.
    squared = ((x[None, None, :] - a[:, 0, None, None]) ** 2
               + (y[None, :, None] - a[:, 1, None, None]) ** 2).min(0).ravel()  # fmt: skip
    to_x = np.maximum(np.maximum(a[:, 0].min() - x, x - a[:, 0].max()), 0)
    to_y = np.maximum(np.maximum(a[:, 1].min() - y, y - a[:, 1].max()), 0)
    close = np.flatnonzero(to_x[None, :] ** 2 + to_y[:, None] ** 2 < max(grid.near, 9 * longest**2))
    cx, cy = x[close % x.size][None], y[close // x.size][None]
    squared[close] = np.where(_inside(cx, cy, a, b), 0, _to_segments(cx, cy, a, b).min(0))
    near = close[squared[close] < grid.near]
    sx, sy = (s[None] for s in grid.spots(near, side))
    return squared, near, np.where(_inside(sx, sy, a, b), 0, _to_segments(sx, sy, a, b).min(0))


def _outlines(grid: _Grid, plants: list, levels: list, out: _Sum) -> None:
    """Sites with an outline: the level counts from the fence, all over the inside."""
    side = min(MAX_SPOTS, max(SPOTS, math.ceil(2 * grid.half / OUTLINE_SPOT_M)))
    far = [lv and _Table(_beside_line(lv.power, grid.half)) for lv in levels]
    close = [lv and lv.middle for lv in levels]
    for part in _chunks(len(plants)):
        found = [_from_outline(grid, *_segments(plant), side) for plant in plants[part]]
        squared, near, spots = zip(*found, strict=True)
        rows = np.repeat(np.arange(len(near)), [len(cells) for cells in near])
        spots = np.concatenate(spots)
        nearest = _less(spots, grid.half / side)
        _sites(np.stack(squared), (rows, np.concatenate(near)), spots, nearest,
               levels, far, close, out)  # fmt: skip


# --- all of them --------------------------------------------------------------


def _segments(parts: list[np.ndarray]) -> tuple[np.ndarray, np.ndarray]:
    """Start and end of every segment of these polylines."""
    return np.concatenate([p[:-1] for p in parts]), np.concatenate([p[1:] for p in parts])


def _by_kind(lines: list[dict], xy: Callable) -> dict[tuple, dict[str, list]]:
    """The lines by what gives them one level, (kind, kV), and by shape, in metres."""

    def metres(points) -> np.ndarray:
        p = np.array(points, float).reshape(-1, 2)
        return np.stack(xy(p[:, 0], p[:, 1]), 1).astype(np.float32)

    kinds: dict[tuple, dict[str, list]] = {}
    for ln in lines:
        key = same_level(ln["kind"], float(ln.get("kv") or 110))
        shapes = kinds.setdefault(key, {"ways": [], "points": [], "outlines": []})
        if ln.get("outline"):
            shapes["outlines"].append([metres(part) for part in ln["outline"]])
        elif len(ln["points"]) == 1:
            shapes["points"].append(metres(ln["points"]))
        else:
            shapes["ways"].append(metres(ln["points"]))
    return kinds


def at_places(lines: list[dict], xy: Callable, x, y, freq: float) -> np.ndarray:
    """The noise of a scene's lines at places instead of over cells: powers over
    thermal noise at x and y, in the metres that xy gives."""
    x, y = (np.asarray(v, np.float32).ravel()[None] for v in (x, y))
    total = np.zeros(x.size)
    for (kind, kv), shapes in _by_kind(lines, xy).items():
        if (lv := _levels(kind, kv, freq, 1.0)) is None:
            continue  # silent
        if shapes["ways"]:  # the nearest of them counts, as in _ways
            a, b = _segments(shapes["ways"])
            nearest = [_to_segments(x, y, a[c], b[c]).min(0) for c in _chunks(len(a))]
            total += _At(np.min(nearest, axis=0))(lv.middle)
        for px, py in np.concatenate(shapes["points"]) if shapes["points"] else ():
            total += _At((x[0] - px) ** 2 + (y[0] - py) ** 2)(lv.middle)
        for a, b in map(_segments, shapes["outlines"]):
            away = np.where(_inside(x, y, a, b), 0, _to_segments(x, y, a, b).min(0))
            total += _At(away)(lv.middle)
    return total


def over_cells(lines: list[dict], xy: Callable, x: np.ndarray, y: np.ndarray, half: float,
               freqs) -> list[LineNoise]:  # fmt: skip
    """The noise of a scene's lines per frequency, over cells with their middles at
    x (columns) and y (rows) and half a side of `half` metres. xy turns
    latitudes and longitudes into the same metres."""
    grid = _Grid(np.asarray(x, np.float32), np.asarray(y, np.float32), float(half))
    out = _Sum(grid.shape, len(freqs))

    weights = lru_cache(maxsize=2)(_point_weights)  # the same for all kinds
    for (kind, kv), shapes in _by_kind(lines, xy).items():
        levels = [_levels(kind, kv, f, grid.half) for f in freqs]
        if not any(levels):
            continue  # silent
        if shapes["ways"]:
            _ways(grid, *_segments(shapes["ways"]), levels, out)
        if shapes["points"]:
            _points(grid, np.concatenate(shapes["points"]), levels, out, weights)
        if shapes["outlines"]:
            _outlines(grid, shapes["outlines"], levels, out)
    return out.result()
