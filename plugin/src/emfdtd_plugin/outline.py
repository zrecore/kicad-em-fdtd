"""Board outline and cutouts from the shapes on Edge.Cuts (pure geometry, kipy shapes converted elsewhere).

Items (coordinates in nm, any consistent unit works): ("line", p0, p1), ("arc", start, mid, end),
("circle", center, radius), ("rect", p0, p1), ("poly", [points]), ("bezier", p0, c1, c2, p1). Open pieces are
chained end to end into closed loops; the loop of largest area is the board and loops inside it are cutouts
(routed slots, openings).
"""

import math

ARC_STEP_DEG = 5.0
BEZIER_STEPS = 12


def _key(p):
    return (
        round(p[0] / 1000.0),
        round(p[1] / 1000.0),
    )  # pieces meeting within 1 micrometre (in nm) are joined


def arc_points(a, m, b):
    """Points along the arc from a through m to b (inclusive), at most ARC_STEP_DEG apart."""
    (x1, y1), (x2, y2), (x3, y3) = a, m, b
    d = 2 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if d == 0:
        return [a, b]
    s1, s2, s3 = x1 * x1 + y1 * y1, x2 * x2 + y2 * y2, x3 * x3 + y3 * y3
    ux = (s1 * (y2 - y3) + s2 * (y3 - y1) + s3 * (y1 - y2)) / d
    uy = (s1 * (x3 - x2) + s2 * (x1 - x3) + s3 * (x2 - x1)) / d
    r = math.hypot(x1 - ux, y1 - uy)
    a1, a2, a3 = (math.atan2(y - uy, x - ux) for x, y in (a, m, b))
    two_pi = 2 * math.pi
    ccw = (a2 - a1) % two_pi < (a3 - a1) % two_pi
    span = (a3 - a1) % two_pi if ccw else -((a1 - a3) % two_pi)
    n = max(2, int(math.ceil(abs(math.degrees(span)) / ARC_STEP_DEG)))
    pts = [(ux + r * math.cos(a1 + span * i / n), uy + r * math.sin(a1 + span * i / n)) for i in range(n + 1)]
    pts[0], pts[-1] = a, b
    return pts


def _pieces(items):
    """(points, closed) for each item."""
    out = []
    for item in items:
        kind = item[0]
        if kind == "line":
            out.append(([item[1], item[2]], False))
        elif kind == "arc":
            out.append((arc_points(item[1], item[2], item[3]), False))
        elif kind == "bezier":
            p0, c1, c2, p1 = item[1:5]
            pts = []
            for i in range(BEZIER_STEPS + 1):
                t = i / BEZIER_STEPS
                w = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
                pts.append(
                    (
                        sum(c * p[0] for c, p in zip(w, (p0, c1, c2, p1))),
                        sum(c * p[1] for c, p in zip(w, (p0, c1, c2, p1))),
                    )
                )
            out.append((pts, False))
        elif kind == "circle":
            (cx, cy), r = item[1], item[2]
            n = int(360 / ARC_STEP_DEG)
            out.append(
                (
                    [
                        (cx + r * math.cos(2 * math.pi * i / n), cy + r * math.sin(2 * math.pi * i / n))
                        for i in range(n)
                    ],
                    True,
                )
            )
        elif kind == "rect":
            (x0, y0), (x1, y1) = item[1], item[2]
            out.append(([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], True))
        elif kind == "poly":
            out.append((list(item[1]), True))
    return out


def loops(items):
    """Closed loops (lists of points, no repeated last point) and the number of pieces left open."""
    closed = [pts for pts, is_closed in _pieces(items) if is_closed]
    open_pieces = [pts for pts, is_closed in _pieces(items) if not is_closed]
    used = [False] * len(open_pieces)
    unclosed = 0
    for i in range(len(open_pieces)):
        if used[i]:
            continue
        used[i] = True
        chain = list(open_pieces[i])
        progress = True
        while progress and _key(chain[0]) != _key(chain[-1]):
            progress = False
            for j in range(len(open_pieces)):
                if used[j]:
                    continue
                piece = open_pieces[j]
                if _key(piece[0]) == _key(chain[-1]):
                    chain += piece[1:]
                elif _key(piece[-1]) == _key(chain[-1]):
                    chain += piece[::-1][1:]
                elif _key(piece[-1]) == _key(chain[0]):
                    chain = piece[:-1] + chain
                elif _key(piece[0]) == _key(chain[0]):
                    chain = piece[::-1][:-1] + chain
                else:
                    continue
                used[j] = True
                progress = True
                break
        if _key(chain[0]) == _key(chain[-1]) and len(chain) > 3:
            closed.append(chain[:-1])
        else:
            unclosed += 1
    return closed, unclosed


def area(ring):
    return (
        abs(
            sum(
                ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
                for i in range(len(ring))
            )
        )
        / 2
    )


def inside(ring, p):
    x, y = p
    hit = False
    for i in range(len(ring)):
        (xa, ya), (xb, yb) = ring[i], ring[(i + 1) % len(ring)]
        if (ya > y) != (yb > y) and x < (xb - xa) * (y - ya) / (yb - ya) + xa:
            hit = not hit
    return hit


def board_and_cutouts(items):
    """(outline ring, [cutout rings], notes). Raises ValueError when there is no closed loop at all."""
    rings, unclosed = loops(items)
    notes = []
    if not rings:
        raise ValueError("Edge.Cuts has no closed outline")
    rings.sort(key=area, reverse=True)
    outer = rings[0]
    cuts = [r for r in rings[1:] if inside(outer, r[0])]
    stray = len(rings) - 1 - len(cuts)
    if stray:
        notes.append(f"{stray} other closed outline(s) outside the board are not modelled")
    if unclosed:
        notes.append(f"{unclosed} Edge.Cuts piece(s) do not close into a loop and are ignored")
    return outer, cuts, notes


# Panel frames and breakaway tabs: the board proper is the face, among the slots' rings and the bridges across
# the tabs, that holds the seed point (see "Excluding breakaway tabs" in docs/PLAN.md). Distances in mm. The
# numbers are fabricators' guidance (slot gaps about 1.2 to 3 mm, tabs 2 to 5 mm, perforation holes 0.5 to 1
# mm at 0.75 to 1 mm pitch), so every result is a detection with a note, never silent.
SLOT_MAX_WIDTH_MM = 3.0
SLOT_MIN_ASPECT = 3.0  # length over width; a real board's grip hole or notch is stubbier (e.g. 3 x 5 mm: 1.7)
TAB_MAX_MM = 6.0  # slot ends farther apart than this are bridged only across a perforation row
PERF_TAB_MAX_MM = 20.0  # the widest tab a perforation row may vouch for
PERF_MAX_RADIUS_MM = 0.6  # perforation holes are at most 1.2 mm across
PERF_PITCH_MM = (0.5, 1.3)  # center spacing of neighboring holes in a row
PERF_LINE_MM = 0.25  # a row's centers lie within this of their own line
PERF_NEAR_LINE_MM = 1.0  # a row vouches for a bridge when both its end holes are this close to it
PERF_MIN_HOLES = 3
CAP_TURN_DEG = 150.0  # a slot's end turns the ring through about 180 degrees within a few widths
BOARD_MIN_SHARE = 0.2  # a face smaller than this share of the outer loop is not taken for the board


def _perimeter(ring):
    """Length of the closed ring (same unit as its points)."""
    return sum(math.dist(ring[i], ring[(i + 1) % len(ring)]) for i in range(len(ring)))


def _signed_area(ring):
    """Shoelace area, positive when the ring runs counterclockwise (y up)."""
    return (
        sum(
            ring[i][0] * ring[(i + 1) % len(ring)][1] - ring[(i + 1) % len(ring)][0] * ring[i][1]
            for i in range(len(ring))
        )
        / 2
    )


def slot_size(ring):
    """(length, width) of a thin cutout from its area and perimeter, or None when the ring is not thin.

    A strip of width w along a center line of length L (straight, bent or curved) has area about L*w and
    perimeter about 2*(L + w), so L and w are the roots of t^2 - (P/2) t + A = 0. A compact shape (a circle, a
    square) has no real roots, or two nearly equal ones. This is why a slot that turns a corner still reads as
    narrow, where its bounding box or covariance does not."""
    a, half = area(ring), _perimeter(ring) / 2
    disc = half * half - 4 * a
    if disc < 0:
        return None
    root = math.sqrt(disc)
    return (half + root) / 2, (half - root) / 2


def _turns(ring):
    """Left-turn angle (radians) at each vertex of a counterclockwise ring."""
    n = len(ring)
    out = []
    for i in range(n):
        a, b, c = ring[i - 1], ring[i], ring[(i + 1) % n]
        h1 = math.atan2(b[1] - a[1], b[0] - a[0])
        h2 = math.atan2(c[1] - b[1], c[0] - b[0])
        out.append((h2 - h1 + math.pi) % (2 * math.pi) - math.pi)
    return out


def _caps(ring, width):
    """The two end caps of a thin counterclockwise ring as [(first corner index, last corner index)] x 2, or
    None.

    Along a slot's sides the turns cancel (a bend turns one side left and the other right, far apart along the
    ring); only at an end does the ring turn through about 180 degrees within a couple of widths. A vertex is
    "hot" when the turns within 1.5 widths of it along the ring add up to CAP_TURN_DEG or more; hot vertices
    within 1.5 widths of each other along the ring form one cap, whose first and last vertices are its corners
    (a square end's two corners, a round end's tangent points)."""
    n = len(ring)
    turn = _turns(ring)
    pos = [0.0]
    for i in range(n - 1):
        pos.append(pos[-1] + math.dist(ring[i], ring[i + 1]))
    total = pos[-1] + math.dist(ring[-1], ring[0])
    reach = 1.5 * width

    def ahead(i, j):
        """Distance along the ring going forward from vertex i to vertex j."""
        return (pos[j] - pos[i]) % total

    def gap(i, j):
        """Shortest distance along the ring between vertices i and j."""
        return min(ahead(i, j), ahead(j, i))

    hot = [
        i
        for i in range(n)
        if sum(turn[j] for j in range(n) if gap(i, j) <= reach) >= math.radians(CAP_TURN_DEG)
    ]
    if not hot:
        return None
    # a cap starts at a hot vertex whose previous hot vertex is more than `reach` behind it
    starts = [k for k in range(len(hot)) if ahead(hot[k - 1], hot[k]) > reach or len(hot) == 1]
    if len(starts) != 2:
        return None
    caps = []
    for a, b in ((starts[0], starts[1]), (starts[1], starts[0] + len(hot))):
        members = [hot[k % len(hot)] for k in range(a, b)]
        caps.append((members[0], members[-1]))
    return caps


def _chain(n, a, b):
    """Vertex indices from a to b going forward around a ring of n vertices (both included)."""
    out = [a]
    while out[-1] != b:
        out.append((out[-1] + 1) % n)
    return out


def _board_side_ends(ring, width, seed):
    """The slot's two board-side corners (one per end), or None when its ends cannot be found.

    The ring is split at its two caps into two long sides; the board side is the one nearer the seed on
    average along its length (for a slot that wraps around a board corner that is the inner, shorter side).
    Weighted by length, not per vertex: an outer edge drawn as many short pieces near one end (a hooked or
    notched end, an imported router path) outvoted the inner side per vertex and gave the outer corners on a
    real panel."""
    ring = ring if _signed_area(ring) > 0 else ring[::-1]
    caps = _caps(ring, width)
    if caps is None:
        return None
    (b1, f1), (b2, f2) = caps
    n = len(ring)
    sides = [_chain(n, f1, b2), _chain(n, f2, b1)]

    def mean_dist(side):
        """Length-weighted average distance from the side to the seed (segment midpoints)."""
        segs = [(ring[side[k]], ring[side[k + 1]]) for k in range(len(side) - 1)]
        length = sum(math.dist(a, b) for a, b in segs)
        if length == 0:
            return math.dist(ring[side[0]], seed)
        mid = lambda a, b: ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)  # noqa: E731
        return sum(math.dist(a, b) * math.dist(mid(a, b), seed) for a, b in segs) / length

    side = min(sides, key=mean_dist)
    return [ring[side[0]], ring[side[-1]]]


def perforation_rows(holes, mm=1e6):
    """Rows of perforation holes: [(first center, last center, number of holes)] from [(center, radius)].

    Small holes whose centers are PERF_PITCH_MM apart chain into groups; a group of PERF_MIN_HOLES or more
    whose centers all lie within PERF_LINE_MM of the line through its two farthest centers is a row (a mouse
    bite)."""
    small = [c for c, r in holes if r <= PERF_MAX_RADIUS_MM * mm]
    lo, hi = PERF_PITCH_MM[0] * mm, PERF_PITCH_MM[1] * mm
    group = list(range(len(small)))

    def find(i):
        """Union-find root of hole i."""
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for i in range(len(small)):
        for j in range(i + 1, len(small)):
            if lo <= math.dist(small[i], small[j]) <= hi:
                group[find(i)] = find(j)
    rows = []
    for root in {find(i) for i in range(len(small))}:
        pts = [small[i] for i in range(len(small)) if find(i) == root]
        if len(pts) < PERF_MIN_HOLES:
            continue
        a, b = max(((p, q) for p in pts for q in pts), key=lambda pq: math.dist(*pq))
        if all(_seg_dist(p, a, b) <= PERF_LINE_MM * mm for p in pts):
            rows.append((a, b, len(pts)))
    return rows


def _seg_dist(p, a, b):
    """Distance from point p to the segment ab."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    ll = dx * dx + dy * dy
    t = 0.0 if ll == 0 else max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / ll))
    return math.dist(p, (a[0] + t * dx, a[1] + t * dy))


def _vouched(p, q, rows, mm):
    """True when a perforation row lies along the segment pq (each end of the row near it, inside its
    span)."""
    return any(
        _seg_dist(a, p, q) <= PERF_NEAR_LINE_MM * mm and _seg_dist(b, p, q) <= PERF_NEAR_LINE_MM * mm
        for a, b, _ in rows
    )


def _bridges(ends, rows, mm):
    """Mutually nearest pairs of slot ends that a tab joins: within TAB_MAX_MM, or up to PERF_TAB_MAX_MM when
    a perforation row runs between them. `ends` is [(slot index, end index, corner)]; returns {(a, b)}
    indices."""

    def reach_ok(a, b):
        """Whether ends a and b may be joined by one tab."""
        (ka, ja, pa), (kb, jb, pb) = ends[a], ends[b]
        if (ka, ja) == (kb, jb) or ka == kb:
            return False
        d = math.dist(pa, pb)
        return d <= TAB_MAX_MM * mm or (d <= PERF_TAB_MAX_MM * mm and _vouched(pa, pb, rows, mm))

    def nearest(a):
        """The closest end that a tab can join to end a, or None."""
        best = None
        for b in range(len(ends)):
            if reach_ok(a, b):
                d = math.dist(ends[a][2], ends[b][2])
                if best is None or d < best[0]:
                    best = (d, b)
        return best[1] if best else None

    near = [nearest(a) for a in range(len(ends))]
    return {(a, b) for a, b in enumerate(near) if b is not None and a < b and near[b] == a}


def _graph(rings, segments):
    """(points, adjacency) of the planar graph of the rings' edges plus `segments` (points within one unit
    merge into one node)."""
    index, pts, adj = {}, [], {}

    def node(p):
        """Graph node for point p."""
        key = (round(p[0]), round(p[1]))
        if key not in index:
            index[key] = len(pts)
            pts.append(p)
            adj[index[key]] = set()
        return index[key]

    edges = [(r[i], r[(i + 1) % len(r)]) for r in rings for i in range(len(r))] + list(segments)
    for p, q in edges:
        u, v = node(p), node(q)
        if u != v:
            adj[u].add(v)
            adj[v].add(u)
    return pts, adj


def _ray_hit(pts, adj, seed):
    """The first edge (u, v) the +x ray from `seed` crosses, oriented upward, so the seed's face is on its
    left; None when the ray meets no edge."""
    hit = None
    for u in adj:
        for v in adj[u]:
            (xa, ya), (xb, yb) = pts[u], pts[v]
            if ya < yb and ya <= seed[1] < yb:
                x = xa + (seed[1] - ya) * (xb - xa) / (yb - ya)
                if x > seed[0] and (hit is None or x < hit[0]):
                    hit = (x, u, v)
    return None if hit is None else (hit[1], hit[2])


def _seed_face(rings, segments, seed):
    """The ring of the face that holds `seed` in the planar graph of the rings' edges plus `segments`, or
    None. The walk starts on the first edge right of the seed and at each node takes the sharpest left turn,
    which traces the face on its left."""
    pts, adj = _graph(rings, segments)
    start = _ray_hit(pts, adj, seed)
    if start is None:
        return None
    walk, edge = [], start
    for _ in range(2 * sum(len(v) for v in adj.values()) + 2):
        walk.append(edge[0])
        u, v = edge
        back = math.atan2(pts[u][1] - pts[v][1], pts[u][0] - pts[v][0])

        def turn(w, v=v, back=back, u=u):
            """Clockwise angle from the way back to w: the walk takes the smallest (the face on its left)."""
            if w == u:
                return 2 * math.pi
            ang = math.atan2(pts[w][1] - pts[v][1], pts[w][0] - pts[v][0])
            return (back - ang) % (2 * math.pi) or 2 * math.pi

        edge = (v, min(adj[v], key=turn))
        if edge == start:
            return [pts[i] for i in walk]
    return None


def _surrounds(slots, seed):
    """True when the slots' points cover at least half a turn around `seed`: a panel's slots ring the board,
    while a board's own isolation slots sit to one side of its middle."""
    angles = sorted(math.atan2(p[1] - seed[1], p[0] - seed[0]) for ring in slots if ring for p in ring)
    if len(angles) < 2:
        return False
    gaps = [b - a for a, b in zip(angles, angles[1:])] + [angles[0] + 2 * math.pi - angles[-1]]
    return 2 * math.pi - max(gaps) >= math.pi


def _miss(notes, slots, rows, why, seed):
    """Adds the note for a panel that looks likely but was not found: a perforation row, or elongated cutouts
    (`slots`, slots or not) that ring the board's middle (ones to one side are a board's own isolation slots:
    no note). Returns None."""
    if notes is None or not (rows or _surrounds(slots, seed)):
        return None
    found = []
    if slots:
        found.append(f"{len(slots)} slot-like cutout(s)")  # elongated cutouts, slots or not
    if rows:
        found.append(f"{len(rows)} perforation row(s)")
    notes.append(
        f"panel frame not found: {' and '.join(found)} but {why}; the whole Edge.Cuts outline is modeled. "
        "If the board sits in a frame, delete the frame from Edge.Cuts on a copy of the board and export that"
    )
    return None


def board_proper(outer, cuts, seed, mm=1e6, holes=(), notes=None):
    """Remove a panel frame: (board ring, remaining cutouts, notes) or None when the loops form no panel.

    A slot is a thin cutout (slot_size: width up to SLOT_MAX_WIDTH_MM, length SLOT_MIN_ASPECT widths or more,
    straight, bent or curved). Each slot end is bridged to the mutually nearest end of another slot within a
    tab's reach, by the segment between their corners on the board's side; a perforation row (`holes`,
    [(center, radius)], plus small circles among `cuts`) lets a bridge span a wider tab. The board is the face
    of the slots' edges and these bridges that holds `seed` (coordinates in the unit where 1 mm is `mm`). When
    slots or rows exist but no board is found, a note saying why is added to `notes` (a list), so a miss is
    never silent."""
    circles = []
    for ring in cuts:
        size = slot_size(ring)
        r = math.sqrt(area(ring) / math.pi)
        if size is None and r <= PERF_MAX_RADIUS_MM * mm:  # a small round cutout: a perforation hole
            circles.append(((sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)), r))
    rows = perforation_rows(list(holes) + circles, mm)
    # `likely`: every elongated cutout, slot or not. A ring of them around the board's middle makes a missed
    # frame worth a note even when they fail the slot test (too wide, no clear ends): the bug this fixed was a
    # frame slot that failed the test and left no trace (docs/PLAN.md, "Excluding breakaway tabs").
    slots, ends, likely, wide, capless = [], [], [], 0, 0
    for ring in cuts:
        size = slot_size(ring)
        if size is None or size[0] < SLOT_MIN_ASPECT * size[1]:
            continue
        likely.append(ring)
        if size[1] > SLOT_MAX_WIDTH_MM * mm:
            wide += 1
            continue
        corners = _board_side_ends(ring, size[1], seed)
        if corners is None:
            capless += 1
            continue
        for j, corner in enumerate(corners):
            ends.append((len(slots), j, corner))
        slots.append(ring)
    if len(slots) < 2:
        reasons = [f"{wide} wider than {SLOT_MAX_WIDTH_MM:g} mm"] * bool(wide)
        reasons += [f"{capless} without two clear ends"] * bool(capless)
        why = (
            "fewer than two of the cutouts are slots" + (f" ({', '.join(reasons)})" if reasons else "")
            if likely
            else "no slots were found"
        )
        return _miss(notes, likely, rows, why, seed)
    bridges = _bridges(ends, rows, mm)
    if len(bridges) < 2:
        why = (
            f"only {len(bridges)} tab(s) could be bridged (slot ends more than {TAB_MAX_MM:g} mm apart "
            "need a perforation row between them)"
        )
        return _miss(notes, likely, rows, why, seed)
    ring = _seed_face(slots, [(ends[a][2], ends[b][2]) for a, b in bridges], seed)
    if ring is None or not inside(ring, seed):
        return _miss(notes, likely, rows, "the slots and tabs do not close around the board's center", seed)
    if area(ring) < BOARD_MIN_SHARE * area(outer):
        return _miss(
            notes,
            likely,
            rows,
            f"the closed area around the board's center is under {BOARD_MIN_SHARE:.0%} of the outline",
            seed,
        )
    slot_ids = {id(s) for s in slots}
    rest = [c for c in cuts if id(c) not in slot_ids and inside(ring, c[0])]
    how = "slot-end bridging" + (f", {len(rows)} perforation row(s)" if rows else "")
    note = (
        f"panel frame found: board proper {area(ring) / mm**2:.0f} mm2 of the "
        f"{area(outer) / mm**2:.0f} mm2 drawn, {len(slots)} slots and {len(bridges)} tabs bridged "
        f"({how}); the window's Board outline setting picks which is modeled"
    )
    return ring, rest, [note]


def keeps(ring, polygon):
    """True when the polygon is on the board: a vertex of it is inside the ring, or the ring is inside it."""
    return any(inside(ring, p) for p in polygon) or inside(polygon, ring[0])
