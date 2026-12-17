"""Keeping nodes from overlapping: pure geometry, no Qt (unit-tested in tests/test_layout.py).

Rectangles are ``(x, y, width, height)`` in scene units, keyed by node id. Functions return
the new top-left corner of each node they move (nodes not in the result stay put).

- ``make_room``: nodes the user just placed stay where they are; nodes under them are pushed
  away (right, left, down or up, whichever is the shortest way out on the side they are on),
  and may push others in turn.
- ``insert_offset``: a node dropped onto a link gets a gap: it is moved just right of the
  link's source if needed, and the link's target with everything after it slides right.
- ``free_offset``: where a block of new nodes (paste, duplicate) can go without covering
  others: moved down step by step until it is clear.
"""

from __future__ import annotations

from collections.abc import Iterable

Rect = tuple[float, float, float, float]
GAP = 24.0  # space kept between nodes
MAX_PUSHES = 6  # times one node may be pushed in one go (stops endless shuffling)


def _overlap(a: Rect, b: Rect, gap: float) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax - gap < bx + bw and bx < ax + aw + gap and ay - gap < by + bh and by < ay + ah + gap


def make_room(
    rects: dict[str, Rect], fixed: Iterable[str], gap: float = GAP
) -> dict[str, tuple[float, float]]:
    """Push nodes out from under the `fixed` ones (which never move)."""
    fixed = [f for f in dict.fromkeys(fixed) if f in rects]
    pinned = set(fixed)
    current = dict(rects)
    pushes: dict[str, int] = {}
    queue = list(fixed)
    while queue:
        a = queue.pop(0)
        ra = current[a]
        ax, ay, aw, ah = ra
        acx, acy = ax + aw / 2, ay + ah / 2
        for b in sorted(current, key=lambda n: (current[n][0], current[n][1], n)):
            if b == a or b in pinned or pushes.get(b, 0) >= MAX_PUSHES:
                continue
            rb = current[b]
            if not _overlap(ra, rb, gap):
                continue
            bx, by, bw, bh = rb
            # the shortest way out, on the side of `a` that `b` is on
            if bx + bw / 2 >= acx:
                dx = ax + aw + gap - bx  # right
            else:
                dx = (ax - gap) - (bx + bw)  # left (negative)
            if by + bh / 2 >= acy:
                dy = ay + ah + gap - by  # down
            else:
                dy = (ay - gap) - (by + bh)  # up (negative)
            if abs(dx) <= abs(dy):
                current[b] = (bx + dx, by, bw, bh)
            else:
                current[b] = (bx, by + dy, bw, bh)
            pushes[b] = pushes.get(b, 0) + 1
            queue.append(b)
    return {n: (r[0], r[1]) for n, r in current.items() if r[:2] != rects[n][:2]}


def insert_offset(
    rects: dict[str, Rect],
    inserted: str,
    source: str,
    target: str,
    downstream: Iterable[str],
    gap: float = GAP,
) -> dict[str, tuple[float, float]]:
    """Room for `inserted`, just put between `source` and `target` (a link). `downstream`:
    the target and every node after it; they slide right together, keeping their layout."""
    sx, _, sw, _ = rects[source]
    ix, iy, iw, ih = rects[inserted]
    out: dict[str, tuple[float, float]] = {}
    if ix < sx + sw + gap:  # dropped over the source: just right of it
        ix = sx + sw + gap
        out[inserted] = (ix, iy)
    tx = rects[target][0]
    shift = ix + iw + gap - tx
    if shift > 0:
        for n in dict.fromkeys(downstream):
            if n in rects and n not in (inserted, source):
                x, y, _, _ = rects[n]
                out[n] = (x + shift, y)
    return out


def free_offset(
    rects: dict[str, Rect], block: Iterable[str], gap: float = GAP, step: float = 40.0, tries: int = 200
) -> float:
    """How far down to move the nodes of `block` so they cover no other node (0: already clear)."""
    block = [b for b in dict.fromkeys(block) if b in rects]
    others = [r for n, r in rects.items() if n not in set(block)]
    for i in range(tries):
        dy = i * step
        moved = [(x, y + dy, w, h) for x, y, w, h in (rects[b] for b in block)]
        if not any(_overlap(m, o, gap) for m in moved for o in others):
            return dy
    return 0.0
