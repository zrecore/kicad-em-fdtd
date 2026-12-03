"""An independent check of the solver's copper checks (docs/sanity-checks.md; docs/lessons.md 26): its own walk over the
model's conductor edges, its own point-in-polygon and its own grouping of shapes into pieces, compared with what the
CHECK lines say. Promoted 2026-12-02 from out/overnight-20261129/crosscheck2.py, unchanged but for this text; it
reproduced that night's numbers through the product (166 of 166 bridges, 15 of 15 breaks, 60 of 60 lost pieces on
the TI board at 42 cells per wavelength, growth 1.1).

  emfdtd BOARD.json --cpu --dry-run --json [the run's flags] --set check_lines_per_kind=0 --mesh-edges E.edges > D.json
  python3 -c "import json; print('\\n'.join(json.load(open('D.json'))['notes']))" > D.notes
  python3 -I scripts/crosscheck_copper.py BOARD.json E.edges D.notes [MIN_LENGTH_MM]

MIN_LENGTH_MM is check_piece_wavelengths times the wavelength in air at the top of the band (2.4143 for Bluetooth).
check_lines_per_kind=0 matters: the notes must list every finding, not the first three.

Original description: Cross-checks the CHECK lines against the model's edges, with its own walk, point-in-polygon and grouping of shapes into pieces.
Reads a snapshot, an edge list (edges.cpp) and the notes of a build that does not cut its lists short. Tags an edge with every shape of its layer
its middle lies in. For each shape it finds its own conductors in the model, and compares with what was said."""
import json, re, sys
from bisect import bisect_left
from collections import defaultdict

snap, edges, notes = json.load(open(sys.argv[1])), sys.argv[2], open(sys.argv[3]).read()
minx = float(sys.argv[4]) if len(sys.argv) > 4 else 2.4
layers, E, piece, XS, YS = {}, [], {}, {}, {}
for line in open(edges):
    f = line.split()
    if f[0] in ("#x", "#y"):
        (XS if f[0] == "#x" else YS)[int(f[1])] = float(f[2])
        continue
    if f[0] == "#piece":
        piece[int(f[1])] = int(f[2])
        continue
    if f[0] == "#layer":
        layers[f[1]] = int(f[2])
        continue
    E.append((int(f[0]), int(f[1]), int(f[2]), int(f[3]), float(f[4]), float(f[5])))
adj, xs, ys = defaultdict(list), {}, {}
for a, i, j, k, x, y in E:
    xs[i], ys[j] = x, y
for a, i, j, k, x, y in E:
    adj[(i, j, k)].append((i + (a == 0), j + (a == 1), k + (a == 2)))
    adj[(i + (a == 0), j + (a == 1), k + (a == 2))].append((i, j, k))
assert XS and YS, "the edge list has no grid lines"
xs, ys = XS, YS
conductor, c = {}, 0
for s in list(adj):
    if s in conductor:
        continue
    conductor[s], todo = c, [s]
    while todo:
        n = todo.pop()
        for m in adj[n]:
            if m not in conductor:
                conductor[m] = c
                todo.append(m)
    c += 1


def ring(r, x, y):
    """Even-odd, or within 0.1 um of the border."""
    inside, b = False, r[-1]
    for a in r:
        ex, ey = a[0] - b[0], a[1] - b[1]
        l = ex * ex + ey * ey
        t = min(1, max(0, ((x - b[0]) * ex + (y - b[1]) * ey) / l)) if l else 0
        if abs(x - b[0] - t * ex) < 1e-7 and abs(y - b[1] - t * ey) < 1e-7:
            return True, True
        if (a[1] > y) != (b[1] > y) and x < ex * (y - b[1]) / ey + b[0]:
            inside = not inside
        b = a
    return inside, False


def inside(c, x, y):
    """In the copper of a shape, edges of holes included."""
    r, on = ring(c["polygon"], x, y)
    if not r:
        return False
    for h in c.get("holes", []):
        q, border = ring(h, x, y)
        if q and not border:
            return False
    return True


import numpy as np
from itertools import combinations

TOL = 1e-7
segs, boxes = [], []
for sh in snap["copper"]:
    g = []
    for r in [sh["polygon"]] + sh.get("holes", []):
        P = np.array(r)
        g.append(np.hstack([np.roll(P, 1, 0), P]))
    g = np.vstack(g)
    segs.append(g)
    boxes.append((g[:, [0, 2]].min(), g[:, [1, 3]].min(), g[:, [0, 2]].max(), g[:, [1, 3]].max()))


def seg_dist(P, S):
    """Smallest distance from the points P to the segments S."""
    if not len(P) or not len(S):
        return 1e9
    A, D = S[:, :2], S[:, 2:] - S[:, :2]
    L = np.maximum((D * D).sum(1), 1e-30)
    best = 1e9
    for c in range(0, len(P), 400):
        V = P[c:c + 400, None, :] - A[None]
        t = np.clip((V * D[None]).sum(2) / L[None], 0, 1)
        best = min(best, np.sqrt(((V - t[..., None] * D[None]) ** 2).sum(2)).min())
    return best


def crosses(S, T):
    """Whether any segment of S properly crosses one of T."""
    for c in range(0, len(S), 400):
        s1 = S[c:c + 400]
        o = lambda a, b, p: (b[..., 0] - a[..., 0]) * (p[..., 1] - a[..., 1]) - (b[..., 1] - a[..., 1]) * (p[..., 0] - a[..., 0])
        A, B, C, D = s1[:, None, :2], s1[:, None, 2:], T[None, :, :2], T[None, :, 2:]
        if ((o(A, B, C) * o(A, B, D) < 0) & (o(C, D, A) * o(C, D, B) < 0)).any():
            return True
    return False


up = list(range(len(snap["copper"]) + len(snap["vias"])))


def root(n):
    """Union-find."""
    while up[n] != n:
        n = up[n]
    return n


def near_box(S, b):
    """The segments of S whose box meets b."""
    return S[(np.minimum(S[:, 0], S[:, 2]) <= b[2] + 1e-6) & (np.maximum(S[:, 0], S[:, 2]) >= b[0] - 1e-6) & (np.minimum(S[:, 1], S[:, 3]) <= b[3] + 1e-6) & (np.maximum(S[:, 1], S[:, 3]) >= b[1] - 1e-6)]


for m, n in combinations(range(len(snap["copper"])), 2):
    p, q = snap["copper"][m], snap["copper"][n]
    bp, bq = boxes[m], boxes[n]
    if p["layer"] != q["layer"] or bp[0] > bq[2] + TOL or bq[0] > bp[2] + TOL or bp[1] > bq[3] + TOL or bq[1] > bp[3] + TOL:
        continue
    S, T = near_box(segs[m], bq), near_box(segs[n], bp)
    if (len(S) and len(T) and (crosses(S, T) or seg_dist(S[:, :2], T) <= TOL or seg_dist(T[:, :2], S) <= TOL)) or inside(q, *p["polygon"][0]) or inside(p, *q["polygon"][0]):
        up[root(m)] = root(n)
for k, v in enumerate(snap["vias"]):  # through vias: every copper layer
    for n, sh in enumerate(snap["copper"]):
        b, r = boxes[n], v["diameter"] / 2
        if b[0] - r > v["x"] or b[2] + r < v["x"] or b[1] - r > v["y"] or b[3] + r < v["y"]:
            continue
        if inside(sh, v["x"], v["y"]) or seg_dist(np.array([[v["x"], v["y"]]]), segs[n]) <= r + TOL:
            up[root(n)] = root(len(snap["copper"]) + k)
theirs, mine = defaultdict(set), defaultdict(set)
for n in range(len(snap["copper"])):
    theirs[piece[n]].add(n)
    mine[root(n)].add(n)
same = sorted(map(sorted, theirs.values())) == sorted(map(sorted, mine.values()))
print("pieces of the board: theirs %d, mine %d, the same grouping: %s" % (len(theirs), len(mine), same))
piece = {n: root(n) for n in range(len(snap["copper"]))}
by_z = defaultdict(list)
zs = sorted(set(layers.values()))
for n, sh in enumerate(snap["copper"]):
    if sh["layer"] in layers:
        by_z[layers[sh["layer"]]].append((n, sh, min(p[0] for p in sh["polygon"]), max(p[0] for p in sh["polygon"]), min(p[1] for p in sh["polygon"]), max(p[1] for p in sh["polygon"])))
mine_edges = defaultdict(list)
parts = defaultdict(dict)  # shape -> conductor -> bounding box of its edges
for a, i, j, k, x, y in E:
    near = min(zs, key=lambda z: abs(z - k))
    if abs(near - k) > 1:
        continue
    if a == 2 and min(zs, key=lambda z: abs(z - k - 1)) != near:
        continue  # a vertical edge counts only inside the solid copper of one layer, not in a via's column between layers
    X = (x + (xs.get(i + 1, x) if a == 0 else x)) / 2e3
    Y = (y + (ys.get(j + 1, y) if a == 1 else y)) / 2e3
    for n, sh, x0, x1, y0, y1 in by_z[near]:
        if x0 - 1e-6 <= X <= x1 + 1e-6 and y0 - 1e-6 <= Y <= y1 + 1e-6 and inside(sh, X, Y):
            q = conductor[(i, j, k)]
            mine_edges[n].append(((i, j, k), (i + (a == 0), j + (a == 1), k + (a == 2))))
            b = parts[n].setdefault(q, [1e9, 1e9, -1e9, -1e9])
            X0, Y0, X1, Y1 = x, y, (xs.get(i + 1, x) if a == 0 else x), (ys.get(j + 1, y) if a == 1 else y)
            b[0], b[1], b[2], b[3] = min(b[0], X0), min(b[1], Y0), max(b[2], X1), max(b[3], Y1)
big = lambda b: max(b[2] - b[0], b[3] - b[1]) >= minx
bad = 0
said_bridge = re.findall(r"CHECK bridge: (?:shape (\d+)|net '([^']*)') on (\S+?) is joined in the model to (?:shape (\d+)|net '([^']*)') on (\S+?),", notes)
said_break = set(int(m) for m in re.findall(r"CHECK break: copper of shape (\d+) on \S+ is one conductor", notes))
ok_b = unknown = 0
for a, _, _, b, _, _ in said_bridge:
    if a == "" or b == "":
        continue
    if set(parts[int(a)]) & set(parts[int(b)]):
        ok_b += 1
    elif not parts[int(a)] or not parts[int(b)]:
        unknown += 1  # this script tags no edge with one of them: nothing is confirmed
        print("CANNOT SAY: shapes %s and %s" % (a, b))
    else:
        bad += 1
        print("FALSE BRIDGE: shapes %s and %s share no conductor" % (a, b))
whole = defaultdict(dict)  # piece -> conductor -> box
for n, q in parts.items():
    for c2, b in q.items():
        w = whole[piece[n]].setdefault(c2, [1e9, 1e9, -1e9, -1e9])
        w[0], w[1], w[2], w[3] = min(w[0], b[0]), min(w[1], b[1]), max(w[2], b[2]), max(w[3], b[3])
true_break = {k for k, q in whole.items() if sum(big(b) for b in q.values()) > 1}
said_break = {piece[n] for n in said_break}
miss = sorted(true_break - said_break)
shown = {k: [n for n in piece if piece[n] == k] for k in miss + sorted(said_break - true_break)}
print("%s: bridges said %d, confirmed %d, wrong %d, cannot say %d; pieces of the board in several conductors (each at least %.3f mm): %d, named in a break: %d" % (edges.split("/")[-1], len(said_bridge), ok_b, bad, unknown, minx, len(true_break), len(true_break & said_break)))
for k in shown:
    print("   piece %d, shapes %s: parts %s %s" % (k, shown[k][:4], sorted("%.2f x %.2f" % (b[2] - b[0], b[3] - b[1]) for b in whole[k].values() if big(b)), "NOT NAMED" if k in miss else "NAMED BUT WHOLE"))

inc = defaultdict(dict)
for k, q in whole.items():
    for c2, b in q.items():
        inc[c2][k] = b
said = defaultdict(int)
for a, _, _, _, _, _ in said_bridge:
    if a:
        said[piece[int(a)]] += 1
expect = defaultdict(int)
lost = 0
for c2, ks in inc.items():
    if len(ks) < 2:
        continue
    area = lambda k: max(abs(sum(P[i - 1][0] * P[i][1] - P[i][0] * P[i - 1][1] for i in range(len(P)))) for n in range(len(snap["copper"])) if piece[n] == k and c2 in parts[n] for P in [snap["copper"][n]["polygon"]])
    anchor = max(ks, key=area)
    for k, b in ks.items():
        if k != anchor and big(b):
            expect[k] += 1
missed = {k: (expect[k], said[k]) for k in expect if said[k] < expect[k]}
extra = {k: (expect[k], said[k]) for k in said if said[k] > expect[k]}
print("RECALL: parts that share a conductor with a larger piece: %d, reported %d; pieces reported too few times: %d, too many: %d" % (sum(expect.values()), sum(said.values()), len(missed), len(extra)))
for k in list(missed)[:8]:
    print("   MISSED shapes %s expected %d said %d, extents %s" % ([n for n in piece if piece[n] == k][:3], *missed[k], sorted("%.3f" % max(b[2] - b[0], b[3] - b[1]) for b in whole[k].values())[-3:]))
for k in list(extra)[:8]:
    print("   EXTRA shapes %s expected %d said %d, extents %s" % ([n for n in piece if piece[n] == k][:3], *extra[k], sorted("%.3f" % max(b[2] - b[0], b[3] - b[1]) for b in whole[k].values())[-3:]))

places = {}  # piece -> the place its break was said to be at, and the gap
for m in re.finditer(r"CHECK break: copper of shape (\d+) on \S+ is one conductor.*?near \(([-\d.]+), ([-\d.]+)\) mm: the grid loses ([\d.]+) mm", notes):
    places[piece[int(m[1])]] = (float(m[2]), float(m[3]), float(m[4]))
lost = set()
for n, sh in enumerate(snap["copper"]):
    X, Y = [1e3 * p[0] for p in sh["polygon"]], [1e3 * p[1] for p in sh["polygon"]]
    w, h = max(X) - min(X), max(Y) - min(Y)
    if max(w, h) < minx:
        continue
    g = defaultdict(list)
    for u, v in mine_edges[n]:
        g[u].append(v)
        g[v].append(u)
    seen, most = set(), 0.0
    for s0 in g:
        if s0 in seen:
            continue
        seen.add(s0)
        todo, pts = [s0], []
        while todo:
            u = todo.pop()
            pts.append(u)
            for v in g[u]:
                if v not in seen:
                    seen.add(v)
                    todo.append(v)
        most = max(most, max(max(xs[u[0]] for u in pts) - min(xs[u[0]] for u in pts), max(ys[u[1]] for u in pts) - min(ys[u[1]] for u in pts)))
    L, lo, hi = (xs, min(X), max(X)) if w >= h else (ys, min(Y), max(Y))
    cell = max(L[i + 1] - L[i] for i in L if i + 1 in L and L[i + 1] >= lo and L[i] <= hi)
    if most > 0 and max(w, h) - most < minx + 2 * cell:
        continue
    if piece[n] in places:
        px, py, gap = places[piece[n]]
        if max(min(X) - px, 0, px - max(X)) ** 2 + max(min(Y) - py, 0, py - max(Y)) ** 2 <= (gap + 0.02) ** 2:
            continue
    lost.add(n)
said_lost = set(int(m) for m in re.findall(r"CHECK break: copper of shape (\d+) on \S+, [\d.]+ x", notes))
print("LOST: expected %d, said %d; missed %s, surplus %s" % (len(lost), len(said_lost), sorted(lost - said_lost)[:10], sorted(said_lost - lost)[:10]))
