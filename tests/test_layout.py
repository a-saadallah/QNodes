"""Keeping nodes from overlapping (core/layout.py)."""

from qnodes.core.layout import GAP, _overlap, free_offset, insert_offset, make_room


def no_overlaps(rects, fixed=()):
    """No two nodes closer than GAP, except among the fixed ones (placed by the user)."""
    ids = list(rects)
    return all(
        not _overlap(rects[a], rects[b], GAP - 0.01)
        for i, a in enumerate(ids)
        for b in ids[i + 1 :]
        if not (a in fixed and b in fixed)
    )


def apply(rects, moves):
    return {n: (*moves.get(n, r[:2]), r[2], r[3]) for n, r in rects.items()}


def test_dropped_node_stays_and_the_one_under_it_moves_out():
    rects = {"new": (100, 100, 200, 100), "old": (250, 120, 200, 100)}
    moves = make_room(rects, ["new"])
    assert "new" not in moves
    assert moves["old"] == (100 + 200 + GAP, 120)  # right: the shortest way, on its side
    assert no_overlaps(apply(rects, moves))


def test_pushes_down_when_that_is_shorter():
    rects = {"new": (0, 0, 200, 100), "old": (20, 80, 200, 100)}
    assert make_room(rects, ["new"])["old"] == (20, 100 + GAP)


def test_pushed_nodes_push_others():
    rects = {
        "new": (0, 0, 200, 100),
        "a": (150, 0, 200, 100),
        "b": (380, 0, 200, 100),  # clear of `a` now, not after `a` moves right
    }
    moves = make_room(rects, ["new"])
    assert set(moves) == {"a", "b"}
    assert no_overlaps(apply(rects, moves))


def test_nothing_moves_when_nothing_overlaps():
    rects = {"new": (0, 0, 100, 50), "far": (500, 500, 100, 50)}
    assert make_room(rects, ["new"]) == {}


def test_a_moved_selection_stays_together():
    rects = {"s1": (0, 0, 100, 50), "s2": (0, 70, 100, 50), "x": (50, 30, 100, 50)}
    moves = make_room(rects, ["s1", "s2"])
    assert set(moves) == {"x"} and no_overlaps(apply(rects, moves), {"s1", "s2"})


def test_insert_makes_a_gap_and_downstream_slides_together():
    rects = {
        "src": (0, 0, 200, 100),
        "dst": (260, 0, 200, 100),  # only 60 between them
        "after": (520, 40, 200, 100),
        "other": (0, 400, 200, 100),
        "ins": (150, 50, 180, 80),  # dropped over the link, overlapping src
    }
    moves = insert_offset(rects, "ins", "src", "dst", ["dst", "after"])
    assert moves["ins"] == (200 + GAP, 50)
    shift = 200 + GAP + 180 + GAP - 260
    assert moves["dst"] == (260 + shift, 0) and moves["after"] == (520 + shift, 40)
    assert "other" not in moves and "src" not in moves


def test_insert_with_room_to_spare_moves_nothing():
    rects = {"src": (0, 0, 100, 50), "dst": (600, 0, 100, 50), "ins": (250, 0, 100, 50)}
    assert insert_offset(rects, "ins", "src", "dst", ["dst"]) == {}


def test_free_offset_for_pasted_nodes():
    rects = {"a": (0, 0, 200, 100), "copy": (30, 30, 200, 100)}
    dy = free_offset(rects, ["copy"])
    assert dy > 0 and not _overlap((30, 30 + dy, 200, 100), rects["a"], GAP)
    assert free_offset({"a": (0, 0, 10, 10), "b": (500, 0, 10, 10)}, ["b"]) == 0
