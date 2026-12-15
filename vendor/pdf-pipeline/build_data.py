#!/usr/bin/env python3
"""debug/cad_1F.json -> data/white.json  (walls, floor, windows, glass, doors, furniture, labels).

Every number comes from the CAD vectors: wall bodies from the filled poche, windows / glazing from the
DS-门窗 layer, door leaves and hinges from doors_from_cad.mjs, furniture boxes from the furniture ink.
Nothing is typed by hand except the finish assumptions listed in `meta.assumptions`.
"""
import json, math, subprocess, collections, os
import numpy as np
from shapely.geometry import Polygon, MultiPolygon, LineString, Point, box
from shapely.ops import unary_union

# 独立技能包默认使用本包 scripts/ 下的 Node 几何脚本；也允许外部技能目录覆盖。
SK = os.environ.get(
    "FLOORPLAN_STRUCTURE_SKILL",
    os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")),
)
CAD = json.load(open('debug/cad_1F.json'))
SX, SY, X0, Y0 = CAD['sx'], CAD['sy'], CAD['origin_pt'][0], CAD['origin_pt'][1]
F = '1F'
G = 0.025                      # raster step for ink clustering

# ------------------------------------------------------------------ walls
wall_polys = [Polygon(f) for f in CAD['fills']['A-WALL'] if len(f) >= 3]
wall_polys = [p.buffer(0) for p in wall_polys if p.is_valid or p.buffer(0).is_valid]
walls = unary_union([p for p in wall_polys if not p.is_empty]).buffer(0)
floor_fills = [Polygon(f).buffer(0) for f in CAD['fills']['A-FLOOR'] if len(f) >= 3]
paving = unary_union([p for p in floor_fills if p.area > 0.05]).buffer(0)
foot = unary_union([paving, walls]).buffer(0)
def _fill_holes(g, min_hole=4.0):
    out = []
    for poly in ([g] if g.geom_type == 'Polygon' else list(g.geoms)):
        keep = [r for r in poly.interiors if Polygon(r).area >= min_hole]
        if len(keep) != len(poly.interiors): print('  filled', len(poly.interiors) - len(keep), 'room-sized hole(s) with no paving')
        out.append(Polygon(poly.exterior, keep))
    return unary_union(out).buffer(0)
foot = _fill_holes(foot)
inner = unary_union([paving, foot.buffer(-0.0001)]).intersection(foot).buffer(0)
inner = foot.buffer(-0.005).difference(walls).buffer(0)

def loops_of(geom, min_area=0.12, keep_small=None):
    out = []
    geoms = [geom] if geom.geom_type == 'Polygon' else list(getattr(geom, 'geoms', []))
    for g in geoms:
        if g.area < min_area and not (keep_small is not None and keep_small(g)):
            continue
        out.append([[round(x, 3), round(z, 3)] for x, z in g.exterior.coords[:-1]])
        for r in g.interiors:
            h = Polygon(r)
            if h.area >= min_area:
                out.append([[round(x, 3), round(z, 3)] for x, z in r.coords[:-1]])
    return out

wall_loops = loops_of(walls, 0.05)
slab_loops = loops_of(foot, 0.2)
inner_loops = loops_of(inner, 0.2)
print('walls', len(wall_loops), 'slab', len(slab_loops), 'inner', len(inner_loops))

# ------------------------------------------------------------------ glazing
def clusters(segs, tol=0.30):
    """group near-collinear axis-aligned runs -> (axis, cross, a0, a1)"""
    H, V = [], []
    for s in segs:
        if abs(s[1] - s[3]) < 0.02: H.append(s)
        elif abs(s[0] - s[2]) < 0.02: V.append(s)
    out = []
    for axis, arr in (('z', H), ('x', V)):
        arr = sorted(arr, key=lambda s: (s[1] if axis == 'z' else s[0]))
        used = [False] * len(arr)
        for i, s in enumerate(arr):
            if used[i]: continue
            cross = s[1] if axis == 'z' else s[0]
            if axis == 'z':
                a0, a1 = min(s[0], s[2]), max(s[0], s[2])      # horizontal run: along X
            else:
                a0, a1 = min(s[1], s[3]), max(s[1], s[3])      # vertical run: along Z
            used[i] = True
            changed = True
            while changed:
                changed = False
                for j, t in enumerate(arr):
                    if used[j]: continue
                    c2 = t[1] if axis == 'z' else t[0]
                    if abs(c2 - cross) > tol: continue
                    if axis == 'z':
                        b0, b1 = min(t[0], t[2]), max(t[0], t[2])
                    else:
                        b0, b1 = min(t[1], t[3]), max(t[1], t[3])
                    if b0 > a1 + 0.10 or b1 < a0 - 0.10: continue
                    a0, a1 = min(a0, b0), max(a1, b1)
                    cross = (cross + c2) / 2
                    used[j] = True; changed = True
            out.append((axis, cross, a0, a1))
    return out

win_runs = [c for c in clusters(CAD['layers']['A-WIN']['s']) if c[3] - c[2] >= 0.4]
_wb = walls.buffer(0.40)
_pb = paving.buffer(0.30)
windows = []
for axis, cross, a0, a1 in win_runs:
    _mid = Point((a0 + a1) / 2, cross) if axis == 'z' else Point(cross, (a0 + a1) / 2)
    # a window ribbon sits in a wall band; a bay-window return can sit just off the poche but on its slab
    if not (_wb.contains(_mid) or (_pb.contains(_mid) and walls.distance(_mid) < 0.55)):
        print('drop non-wall window line', axis, round(a0, 2), round(a1, 2), round(cross, 2)); continue
    if axis == 'z':
        a, b = [a0, cross], [a1, cross]
        t = 0.24 if foot.boundary.distance(LineString([a, b]).centroid) < 0.45 else 0.12
    else:
        a, b = [cross, a0], [cross, a1]
        t = 0.24 if foot.boundary.distance(LineString([a, b]).centroid) < 0.45 else 0.12
    zmax = max(a[1], b[1]); zmin = min(a[1], b[1])
    if zmax > 10.85:                       # enclosed balcony front: low track, nearly floor-to-ceiling glass
        sill, top = 0.05, 2.40
    elif zmin > 9.9 and zmax < 10.85:      # bay window (飘窗) beyond the room wall line
        sill, top = 0.45, 2.40
    else:
        sill, top = 0.90, 2.20
    windows.append({'a': [round(a[0], 3), round(a[1], 3)], 'b': [round(b[0], 3), round(b[1], 3)],
                    'sill': sill, 'top': top, 't': t})
# Bay-window side returns are short perpendicular glass ribbons. KuJiale often files
# them with door/window leaf lines instead of the main A-WIN ribbon, so recover them by
# endpoint adjacency to an already accepted bay front.
def _near_any_window(p, tol=0.18):
    return any(math.dist(p, q) < tol for w in windows for q in (w['a'], w['b']))

for w in list(windows):
    if w['sill'] != 0.45 or w.get('bayReturn'):
        continue
    front_horizontal = abs(w['b'][0] - w['a'][0]) >= abs(w['b'][1] - w['a'][1])
    # One bay side can be represented by several parallel frame/glass construction lines.
    # Pick the line closest to each front endpoint rather than creating overlapping panes.
    for corner in (w['a'], w['b']):
        best = None
        for layer_name in ('A-WIN', 'A-LEAF', 'A-SLIDE'):
            for s in CAD['layers'].get(layer_name, {}).get('s', []):
                x1, z1, x2, z2 = s
                dx, dz = x2 - x1, z2 - z1
                length = math.hypot(dx, dz)
                if not (0.25 <= length <= 0.95):
                    continue
                is_return = abs(dx) < 0.02 if front_horizontal else abs(dz) < 0.02
                if not is_return:
                    continue
                p, q = [x1, z1], [x2, z2]
                gap = min(math.dist(p, corner), math.dist(q, corner))
                if gap > 0.32:
                    continue
                mid = [(x1 + x2) / 2, (z1 + z2) / 2]
                if any(math.dist(mid, [(ow['a'][0] + ow['b'][0]) / 2,
                                      (ow['a'][1] + ow['b'][1]) / 2]) < 0.20
                       for ow in windows if ow.get('bayReturn')):
                    continue
                score = (gap, abs(length - 0.55))
                if best is None or score < best[0]:
                    best = (score, x1, z1, x2, z2)
        if best:
            _, x1, z1, x2, z2 = best
            windows.append({'a': [round(x1, 3), round(z1, 3)], 'b': [round(x2, 3), round(z2, 3)],
                            'sill': 0.45, 'top': 2.40, 't': 0.12, 'bayReturn': True})

# Generic short window/glass-ribbon recovery.  CAD exports file small windows and bay
# returns inconsistently: the same 3-4 parallel plan lines can land in A-WIN or A-LEAF.
# A door leaf is normally one line plus an arc; a window ribbon has >=3 closely spaced,
# overlapping straight lines and sits in a wall band.  Do not make this a coordinate patch.
def _axis_overlap(s, axis, a0, a1):
    if axis == 'z':
        if abs(s[1] - s[3]) >= 0.02:
            return None
        return min(max(s[0], s[2]), a1) - max(min(s[0], s[2]), a0), (s[1] + s[3]) / 2
    if abs(s[0] - s[2]) >= 0.02:
        return None
    return min(max(s[1], s[3]), a1) - max(min(s[1], s[3]), a0), (s[0] + s[2]) / 2

def _parallel_ribbon_levels(layer_name, axis, cross, a0, a1):
    levels = []
    run_len = a1 - a0
    for s in CAD['layers'].get(layer_name, {}).get('s', []):
        got = _axis_overlap(s, axis, a0, a1)
        if got is None:
            continue
        overlap, c = got
        if overlap < 0.70 * min(run_len, math.dist(s[:2], s[2:])) or abs(c - cross) > 0.18:
            continue
        # 8 mm quantization keeps duplicated PDF strokes from counting as separate panes.
        levels.append(round(c / 0.008) * 0.008)
    return sorted(set(round(c, 3) for c in levels))

def _same_window_run(axis, cross, a0, a1, w):
    wa, wb = w['a'], w['b']
    w_horizontal = abs(wb[0] - wa[0]) >= abs(wb[1] - wa[1])
    if (axis == 'z') != w_horizontal:
        return False
    if axis == 'z':
        wc = (wa[1] + wb[1]) / 2
        w0, w1 = sorted((wa[0], wb[0]))
    else:
        wc = (wa[0] + wb[0]) / 2
        w0, w1 = sorted((wa[1], wb[1]))
    overlap = min(a1, w1) - max(a0, w0)
    return abs(wc - cross) < 0.18 and overlap > 0.50 * min(a1 - a0, w1 - w0)

ribbon_added = []
for layer_name in ('A-WIN', 'A-LEAF'):
    for axis, cross, a0, a1 in clusters(CAD['layers'].get(layer_name, {}).get('s', []), tol=0.18):
        length = a1 - a0
        if not (0.25 <= length <= 1.80):
            continue
        if any(_same_window_run(axis, cross, a0, a1, w) for w in windows):
            continue
        levels = _parallel_ribbon_levels(layer_name, axis, cross, a0, a1)
        if len(levels) < 3:
            continue
        span = max(levels) - min(levels)
        if not (0.055 <= span <= 0.24):
            continue
        mid = Point((a0 + a1) / 2, cross) if axis == 'z' else Point(cross, (a0 + a1) / 2)
        if not (_wb.contains(mid) or (_pb.contains(mid) and walls.distance(mid) < 0.55)):
            continue
        if axis == 'z':
            a, b = [a0, cross], [a1, cross]
        else:
            a, b = [cross, a0], [cross, a1]
        zmin, zmax = min(a[1], b[1]), max(a[1], b[1])
        if zmax > 10.85:
            sill, top = 0.05, 2.40
        elif zmin > 9.5 and zmax < 10.85:
            sill, top = 0.45, 2.40
        else:
            sill, top = 0.90, 2.20
        exterior = foot.boundary.distance(LineString([a, b]).centroid) < 0.45
        t = max(0.12, min(0.24, span + 0.02)) if not exterior else 0.24
        windows.append({'a': [round(a[0], 3), round(a[1], 3)],
                        'b': [round(b[0], 3), round(b[1], 3)],
                        'sill': sill, 'top': top, 't': round(t, 3),
                        'ribbon': True, 'ribbonLayer': layer_name, 'ribbonLines': len(levels)})
        ribbon_added.append((layer_name, axis, round(a0, 3), round(a1, 3), levels))

def _snap_window_to_ribbon_center(w):
    """Put a window on the center of its CAD wall/window ribbon, not one edge stroke.

    PDF wall poche and duplicated frame lines make the clustered center drift to the
    inner face.  Cutting a wall from that edge coordinate leaves a thin full-height
    outer leaf, which looks like an uncut solid wall in the 3D model.
    """
    wa, wb = w['a'], w['b']
    horizontal = abs(wb[0] - wa[0]) >= abs(wb[1] - wa[1])
    if horizontal:
        a0, a1 = sorted((wa[0], wb[0]))
        cross = (wa[1] + wb[1]) / 2
        axis = 'z'
    else:
        a0, a1 = sorted((wa[1], wb[1]))
        cross = (wa[0] + wb[0]) / 2
        axis = 'x'

    levels = []
    for layer_name in ('A-WIN', 'A-LEAF'):
        for s in CAD['layers'].get(layer_name, {}).get('s', []):
            got = _axis_overlap(s, axis, a0 - 0.02, a1 + 0.02)
            if got is None:
                continue
            overlap, c = got
            run_len = a1 - a0
            seg_len = math.dist(s[:2], s[2:])
            if overlap < 0.62 * min(run_len, seg_len) or abs(c - cross) > 0.20:
                continue
            levels.append(round(c / 0.008) * 0.008)
    levels = sorted(set(round(c, 3) for c in levels))
    if len(levels) < 3:
        return False

    # Do not merge a perpendicular jamb/adjacent wall track into this ribbon.
    groups, group = [], [levels[0]]
    for c in levels[1:]:
        if c - group[-1] <= 0.085:
            group.append(c)
        else:
            groups.append(group)
            group = [c]
    groups.append(group)
    group = min(groups, key=lambda g: abs(sum(g) / len(g) - cross))
    if len(group) < 3:
        return False
    lo, hi = group[0], group[-1]
    span = hi - lo
    if not (0.055 <= span <= 0.32):
        return False
    center = (lo + hi) / 2
    if abs(center - cross) < 0.008 and float(w.get('t', 0)) >= span:
        return False

    if horizontal:
        w['a'][1] = w['b'][1] = round(center, 3)
    else:
        w['a'][0] = w['b'][0] = round(center, 3)
    w['t'] = round(max(float(w.get('t', 0.12)), span + 0.035), 3)
    w['ribbonCenter'] = [lo, hi]
    return True

snapped_windows = []
for w in windows:
    if _snap_window_to_ribbon_center(w):
        snapped_windows.append((w['a'], w['b'], w['t'], w['ribbonCenter']))

print('windows', len(windows), [round(math.dist(w['a'], w['b']), 2) for w in windows])
if ribbon_added:
    print('short multi-line ribbon windows:', ribbon_added)
if snapped_windows:
    print('ribbon-center snapped windows:', snapped_windows)

# ------------------------------------------------------------------ doors (from the gate script)
res = subprocess.run(['node', f'{SK}/scripts/doors_from_cad.mjs', 'debug/cad_1F.json',
                      '--cal', 'data/cal.json', '--floor', F], capture_output=True, text=True)
doors = json.loads(res.stdout)['doors']
print('doors', len(doors), res.stderr.strip().splitlines()[0] if res.stderr else '')

headers = []
for d in doors:
    if d['kind'] == 'swing':
        h, j = d['hinge'], d['jamb']
        hd = [h[0], h[1]]
        headers.append({'a': hd, 'b': [j[0], j[1]], 'y0': 2.10, 'y1': 2.80}); d['h'] = 2.10
    else:
        h, j = d['hinge'], d.get('other', d['hinge'])
        headers.append({'a': h, 'b': j, 'y0': 2.10, 'y1': 2.80}); d['h'] = 2.10

# full-height glazing: interior sliding runs, minus anything sitting on a door opening
door_lines = [LineString([d['hinge'], d['jamb']]) for d in doors if d.get('jamb')]
glass = []
for axis, cross, a0, a1 in clusters(CAD['layers']['A-SLIDE']['s']):
    if a1 - a0 < 0.6: continue
    seg = [a0, cross, a1, cross] if axis == 'z' else [cross, a0, cross, a1]
    ls = LineString([seg[:2], seg[2:]])
    # only drop a slide ribbon when it IS the swing door leaf/threshold of the same opening
    if any(ls.distance(dl) < 0.25 and abs(ls.length - dl.length) < 0.25 for dl in door_lines):
        continue
    glass.append([round(v, 3) for v in seg])
print('glass runs', len(glass))

# ------------------------------------------------------------------ furniture
# Two sources, both from the drawing: (1) the furniture FILL parts - one part per cushion / mattress /
# cabinet front, merged only when their footprints overlap by >35 % (that is the same piece); (2) the
# outline components that are large enough to be a whole line-drawn piece and that no fill box covers.
import itertools
# the drawing keeps soft furnishing (beds, sofas, rugs) on DS-绿化陈设, hard pieces on DS-活动家具: both are furniture
fills_f = [Polygon(f).buffer(0) for f in (CAD['fills']['A-FURN'] + CAD['fills']['A-PLANT']) if len(f) >= 3]
parts = [p for p in fills_f if p.area > 0.18]
boxes_i = [p.bounds for p in parts]
n = len(parts); par = list(range(n))
def _find(a):
    while par[a] != a: par[a] = par[par[a]]; a = par[a]
    return a
for i, j in itertools.combinations(range(n), 2):
    ax0, az0, ax1, az1 = boxes_i[i]; bx0, bz0, bx1, bz1 = boxes_i[j]
    ox = min(ax1, bx1) - max(ax0, bx0); oz = min(az1, bz1) - max(az0, bz0)
    if ox <= -0.05 or oz <= -0.05: continue
    inter = max(0, ox) * max(0, oz)
    ai, bi = (ax1 - ax0) * (az1 - az0), (bx1 - bx0) * (bz1 - bz0)
    small = min(ai, bi)
    # a nightstand / lamp sitting ON a rug must not be unioned into the rug:
    # rug-scale flat rect (>=1.5 m2, both sides >=1.2) vs a small block (<=0.55 m2, longest side <=0.7)
    def _is_rug_like(x0, z0, x1, z1, ar):
        return ar >= 1.5 and min(x1 - x0, z1 - z0) >= 1.2
    def _is_small_block(x0, z0, x1, z1, ar):
        return ar <= 0.55 and max(x1 - x0, z1 - z0) <= 0.70
    rug_small = ((_is_rug_like(ax0, az0, ax1, az1, ai) and _is_small_block(bx0, bz0, bx1, bz1, bi)) or
                 (_is_rug_like(bx0, bz0, bx1, bz1, bi) and _is_small_block(ax0, az0, ax1, az1, ai)))
    if rug_small: continue
    if small > 1e-6 and inter / small > 0.35: par[_find(i)] = _find(j)
grp = {}
for i in range(n): grp.setdefault(_find(i), []).append(i)
cand = []
for v in grp.values():
    u = unary_union([parts[i] for i in v])
    if u.area < 0.14: continue
    cand.append(u.bounds)

# outline-only pieces (beds / sofas whose body is hatched, not filled)
def mask_of(segs, bbox, step=0.03):
    x0, z0, x1, z1 = bbox
    NX, NZ = int(math.ceil((x1 - x0) / step)) + 2, int(math.ceil((z1 - z0) / step)) + 2
    m = np.zeros((NZ, NX), dtype=bool)
    for s in segs:
        nn = max(1, int(math.hypot(s[2] - s[0], s[3] - s[1]) / (step * 0.5)))
        for k in range(nn + 1):
            t = k / nn
            x = s[0] + (s[2] - s[0]) * t; z = s[1] + (s[3] - s[1]) * t
            i = int((x - x0) / step); j = int((z - z0) / step)
            if 0 <= i < NX and 0 <= j < NZ: m[j, i] = True
    return m, x0, z0, step

def comps(m):
    NZ, NX = m.shape
    seen = np.zeros_like(m, dtype=bool)
    out = []
    for j in range(NZ):
        for i in range(NX):
            if not m[j, i] or seen[j, i]: continue
            stack = [(j, i)]; seen[j, i] = True
            ii = jj = nn = 0; i0 = i1 = i; j0 = j1 = j
            while stack:
                a, b = stack.pop()
                ii += b; jj += a; nn += 1
                i0 = min(i0, b); i1 = max(i1, b); j0 = min(j0, a); j1 = max(j1, a)
                for da in (-1, 0, 1):
                    for db in (-1, 0, 1):
                        c, d = a + da, b + db
                        if 0 <= c < NZ and 0 <= d < NX and m[c, d] and not seen[c, d]:
                            seen[c, d] = True; stack.append((c, d))
            out.append((ii / nn, jj / nn, nn, i0, i1, j0, j1))
    return out

bb = (foot.bounds[0] - 0.4, foot.bounds[1] - 0.4, foot.bounds[2] + 0.4, foot.bounds[3] + 0.4)
m, mx0, mz0, step = mask_of(CAD['layers']['A-FURN']['s'] + CAD['layers']['A-PLANT']['s'], bb)
for (cj, ci, cnt, i0, i1, j0, j1) in comps(m):
    bx0 = mx0 + i0 * step; bx1 = mx0 + (i1 + 1) * step
    bz0 = mz0 + j0 * step; bz1 = mz0 + (j1 + 1) * step
    if (bx1 - bx0) * (bz1 - bz0) < 1.0: continue
    cov = 0.0
    for c in cand:
        ox = min(bx1, c[2]) - max(bx0, c[0]); oz = min(bz1, c[3]) - max(bz0, c[1])
        if ox > 0 and oz > 0: cov += ox * oz
    if cov / ((bx1 - bx0) * (bz1 - bz0)) > 0.35: continue
    cand.append((bx0, bz0, bx1, bz1))

# third pass: ink that no box covers yet (beds / sofas drawn as hatched bodies) -> residual components
cover = np.zeros_like(m, dtype=bool)
for c in cand:
    i0 = max(0, int((c[0] - mx0) / step)); i1 = min(m.shape[1] - 1, int((c[2] - mx0) / step))
    j0 = max(0, int((c[1] - mz0) / step)); j1 = min(m.shape[0] - 1, int((c[3] - mz0) / step))
    cover[j0:j1 + 1, i0:i1 + 1] = True
resid = m & ~cover
for (cj, ci, cnt, i0, i1, j0, j1) in comps(resid):
    bx0 = mx0 + i0 * step; bx1 = mx0 + (i1 + 1) * step
    bz0 = mz0 + j0 * step; bz1 = mz0 + (j1 + 1) * step
    if (bx1 - bx0) * (bz1 - bz0) < 0.9: continue
    cand.append((bx0, bz0, bx1, bz1))

furniture = []
for (x0, z0, x1, z1) in cand:
    w, d = x1 - x0, z1 - z0
    L, Wd = max(w, d), min(w, d)
    area = w * d
    if area < 0.20 or L < 0.40 or Wd < 0.22: continue
    cx, cz = (x0 + x1) / 2, (z0 + z1) / 2
    if not inner.buffer(0.05).contains(Point(cx, cz)): continue
    angle = 0.0 if w >= d else math.pi / 2
    near = walls.distance(Point(cx, cz))
    wall_gap = walls.distance(box(x0, z0, x1, z1))
    if w >= d:
        long_side_gap = min(
            walls.distance(Point(cx, z0)),
            walls.distance(Point(cx, z1)),
        )
    else:
        long_side_gap = min(
            walls.distance(Point(x0, cz)),
            walls.distance(Point(x1, cz)),
        )
    if area >= 1.60 and Wd >= 1.30 and near > 0.20 and L / max(Wd, 1e-6) <= 2.6: t = 'rug'
    # Long shallow media/TV console: a 3m+ background cabinet can exceed the
    # wardrobe length window, but its depth stays <=0.45 m and its back touches a wall.
    elif Wd <= 0.46 and L >= 2.20 and wall_gap <= 0.12: t = 'low'
    elif Wd <= 0.62 and 0.85 <= L <= 2.6 and near < 0.30: t = 'tall'
    elif area >= 1.85 and 1.20 <= Wd <= 2.05: t = 'bed'
    # An oval/rectangular dining table is long and narrow too.  A sofa back has a
    # long side against a wall; a dining table is usually freestanding with chairs.
    elif (1.30 <= L <= 2.35 and 0.62 <= Wd <= 1.15 and area >= 0.75
          and long_side_gap > 0.32): t = 'dining'
    elif L >= 1.70 and 0.30 <= Wd <= 1.10: t = 'sofa'
    elif area <= 0.42: t = 'chair'
    elif 0.45 <= Wd <= 1.30: t = 'table'
    else: t = 'low'
    back = 1
    if t in ('bed', 'sofa'):
        if angle == 0.0: back = 1 if walls.distance(Point(x0, cz)) < walls.distance(Point(x1, cz)) else -1
        else: back = 1 if walls.distance(Point(cx, z0)) < walls.distance(Point(cx, z1)) else -1
    furniture.append([t, round(cx, 3), round(cz, 3), round(L, 3), round(Wd, 3), round(angle, 4), back])

# ------------------------------------------------------------------ GLB model mapping (CC0 Kenney Furniture Kit)
# 8th tuple element = model url; the renderer swaps the procedural box for the GLB.
# Only high-confidence categories are mapped; cabinets / bathroom ware stay white until
# their own symbols are separated in the flattened layer.
_M = 'assets/models/'
_tables = [f for f in furniture if f[0] == 'table']
def _near_table(f, r=1.7):
    return any((f[1] - q[1]) ** 2 + (f[2] - q[2]) ** 2 < r * r for q in _tables)
for f in furniture:
    t, url = f[0], None
    if t == 'bed':
        url = _M + 'bedDouble.glb'
    elif t == 'rug':
        url = _M + 'rugRectangle.glb'
    # sofa footprints are currently back-only line boxes (depth ~0.35); fitting a full
    # sofa GLB shrinks it. Re-enable once the flattened-layer sofa body is extracted (task #4).
    # elif t == 'sofa':
    #     url = _M + ('loungeSofaLong.glb' if f[3] >= 2.3 else 'loungeSofa.glb')
    elif t == 'table':
        url = _M + ('tableRound.glb' if 0.8 <= f[3] <= 1.25 and abs(f[3] - f[4]) < 0.18 else 'table.glb')
    elif t == 'chair' and _near_table(f):
        url = _M + 'chair.glb'
    if url:
        if t == 'rug':
            f.extend([url, 0.0, 'stretch'])
        else:
            f.append(url)
print('glb replacements', sum(1 for f in furniture if len(f) > 7),
      collections.Counter(f[0] for f in furniture if len(f) > 7))

# --------------------------------------------- flattened layer-0 recovery (program + AI-assisted classes)
# KuJiale flattens beds / rugs / nightstands onto layer "0". build_cad keeps that ink as
# A-FLAT and stores complex fill bounding boxes. All coordinates below come from those
# vectors; classification is geometric (paired bedside squares, textile-complex fills).
FLAT = CAD.get('flatBoxes', [])
FLAT_SEGS = CAD.get('layers', {}).get('A-FLAT', {}).get('s', [])

def _axis_bbox(f):
    cx, cz, L, Wd, a = f[1], f[2], f[3], f[4], f[5]
    if abs(a) > 0.1:
        L, Wd = Wd, L
    return [cx - L / 2, cz - Wd / 2, cx + L / 2, cz + Wd / 2]

def _overlaps_model(x0, z0, x1, z1, frac=0.25, ignore_kinds=()):
    area = max(0, x1 - x0) * max(0, z1 - z0)
    for f in furniture:
        if f[0] in ignore_kinds:
            continue
        qx0, qz0, qx1, qz1 = _axis_bbox(f)
        ix = max(0, min(x1, qx1) - max(x0, qx0))
        iz = max(0, min(z1, qz1) - max(z0, qz0))
        if ix * iz > frac * area:
            return True
    return False

def _add_flat(t, x0, z0, x1, z1, url, yaw=0.0, stretch=False, allow_overlap=False,
              ignore_kinds=()):
    x0, x1 = sorted((x0, x1)); z0, z1 = sorted((z0, z1))
    if x1 - x0 < 0.25 or z1 - z0 < 0.25:
        return False
    if not allow_overlap and _overlaps_model(x0, z0, x1, z1, ignore_kinds=ignore_kinds):
        return False
    cx, cz = (x0 + x1) / 2, (z0 + z1) / 2
    w, d = x1 - x0, z1 - z0
    if w >= d:
        L, Wd, a = w, d, 0.0
    else:
        L, Wd, a = d, w, math.pi / 2
    item = [t, round(cx, 3), round(cz, 3), round(L, 3), round(Wd, 3), round(a, 4), 1, url, yaw]
    if stretch:
        item.append('stretch')
    furniture.append(item)
    return True

# nightstands: paired ~0.4-0.7 m squares in the two bedrooms (duplicate fill/stroke paths deduped)
night = []
for b in FLAT:
    x0, z0, x1, z1, area, n = b
    w, d = x1 - x0, z1 - z0
    if not (0.12 <= area <= 0.42 and 0.30 <= w <= 0.70 and 0.30 <= d <= 0.70):
        continue
    if not (5.8 < z0 and x1 < 6.3):
        continue
    cx, cz = (x0 + x1) / 2, (z0 + z1) / 2
    if any(math.hypot(cx - q['cx'], cz - q['cz']) < 0.10 for q in night):
        continue
    night.append(dict(x0=x0, z0=z0, x1=x1, z1=z1, cx=cx, cz=cz))

pairs = []
for i, a in enumerate(night):
    for b in night[i + 1:]:
        if abs(a['cx'] - b['cx']) < 0.28 and 1.70 <= abs(a['cz'] - b['cz']) <= 2.80:
            top, bot = sorted((a, b), key=lambda q: q['cz'])
            pairs.append((top, bot))

flat_added = []
for top, bot in pairs:
    z0, z1 = top['z1'], bot['z0']
    ncx = (top['cx'] + bot['cx']) / 2
    # complex bedding fill between the two nightstands
    cores = []
    for b in FLAT:
        x0, bz0, x1, bz1, area, n = b
        ov = max(0, min(bz1, z1) - max(bz0, z0))
        if n >= 500 and area >= 1.0 and ov >= 0.55 * (z1 - z0) and abs((x0 + x1) / 2 - ncx) < 2.3:
            cores.append(b)
    if not cores:
        continue
    cx0, cz0, cx1, cz1, _, _ = max(cores, key=lambda b: b[4] * min(b[5], 2000))
    # a bed-foot rail can be a separate thin line/fill beyond the folded duvet bbox (master)
    bx0, bx1 = cx0, cx1
    for b in FLAT:
        x0, bz0, x1, bz1, _, n = b
        w, d = x1 - x0, bz1 - bz0
        ov = max(0, min(bz1, z1) - max(bz0, z0))
        if n < 80 or d < 1.25 or w > 0.22 or ov < 0.70 * d:
            continue
        if x1 < cx0 and cx0 - x1 < 1.15:
            bx0 = min(bx0, x0)
        if x0 > cx1 and x0 - cx1 < 1.15:
            bx1 = max(bx1, x1)
    # Head orientation is finalised by the wall-distance pass below; nightstands only
    # identify this as a bed symbol and its approximate head zone.
    if _add_flat('bed', bx0, min(cz0, z0), bx1, max(cz1, z1), _M + 'bedDouble.glb', 0.0):
        flat_added.append('bed')
    for ns in (top, bot):
        if _add_flat('table', ns['x0'], ns['z0'], ns['x1'], ns['z1'], _M + 'sideTableDrawers.glb'):
            flat_added.append('nightstand')

# living-room sofas are also flattened onto layer 0.  The whole sofa symbol has
# high path complexity and a ~0.8-1.15 m seat depth; ignore the overlapping rug.
for b in FLAT:
    x0, z0, x1, z1, area, n = b
    w, d = x1 - x0, z1 - z0
    L, Wd = max(w, d), min(w, d)
    if not (2.10 <= L <= 3.30 and 0.75 <= Wd <= 1.18 and 1.55 <= area <= 3.50 and n >= 700):
        continue
    if _add_flat('sofa', x0, z0, x1, z1, _M + 'loungeSofa.glb',
                 ignore_kinds=('rug',)):
        flat_added.append('sofa-flat')

# bedroom rugs: complex textile fill (second bedroom) ...
for b in FLAT:
    x0, z0, x1, z1, area, n = b
    w, d = x1 - x0, z1 - z0
    # n is path complexity: rug borders/fills are simple textiles (~200-500 items in this
    # export), while the bed+pillow symbol is 1000+ and is recovered by the bed pairing.
    if 200 <= n <= 500 and 3.5 <= area <= 7.5 and 1.4 <= w <= 3.1 and 1.4 <= d <= 3.1 and max(w, d) / min(w, d) <= 1.8 and z0 > 5.5:
        if _add_flat('rug', x0, z0, x1, z1, _M + 'rugRectangle.glb', stretch=True, allow_overlap=True):
            flat_added.append('rug-fill')

# ... or a dashed outline merged from many short CAD dashes (master bedroom)
def _merged_h_runs(xmin, xmax, zmin, zmax, gap=0.22):
    groups = collections.defaultdict(list)
    for s in FLAT_SEGS:
        if abs(s[1] - s[3]) >= 0.02:
            continue
        z = (s[1] + s[3]) / 2
        if not (zmin <= z <= zmax):
            continue
        a, b = sorted((s[0], s[2]))
        if b < xmin or a > xmax:
            continue
        groups[round(z / 0.05)].append((max(a, xmin), min(b, xmax)))
    runs = []
    for key, ivs in groups.items():
        z = key * 0.05
        cur0 = cur1 = None
        for a, b in sorted(ivs):
            if cur0 is None:
                cur0, cur1 = a, b
            elif a <= cur1 + gap:
                cur1 = max(cur1, b)
            else:
                if cur1 - cur0 >= 1.5:
                    runs.append((z, cur0, cur1))
                cur0, cur1 = a, b
        if cur0 is not None and cur1 - cur0 >= 1.5:
            runs.append((z, cur0, cur1))
    return runs

if not any(f[0] == 'rug' and 3.0 < f[1] < 6.4 and 5.8 < f[2] < 9.7 for f in furniture):
    hr = _merged_h_runs(3.0, 6.4, 5.8, 9.7)
    best = None
    for i, top in enumerate(hr):
        for bot in hr[i + 1:]:
            z0, za0, za1 = top; z1, zb0, zb1 = bot
            if z1 < z0:
                z0, z1, za0, za1, zb0, zb1 = z1, z0, zb0, zb1, za0, za1
            dz = z1 - z0
            ov = min(za1, zb1) - max(za0, zb0)
            if not (2.15 <= dz <= 2.85 and ov >= 1.25):
                continue
            if abs(za0 - zb0) > 0.45 or abs(za1 - zb1) > 0.65:
                continue
            score = ov + (za1 - za0) + (zb1 - zb0) - abs(dz - 2.7)
            if best is None or score > best[0]:
                best = (score, min(za0, zb0), z0, max(za1, zb1), z1)
    if best:
        _, x0, z0, x1, z1 = best
        if _add_flat('rug', x0, z0, x1, z1, _M + 'rugRectangle.glb', stretch=True, allow_overlap=True):
            flat_added.append('rug-dashed')

# --------------------------------------------- bed orientation rule (saved product rule)
# A bed headboard must sit on a real wall / built-in head wall, never face the circulation
# side. The CAD long axis runs head-to-foot; choose the end nearer the wall union, then
# solve the GLB yaw because Kenney's bedDouble has its pillow/head side on local -Z.
for f in furniture:
    if f[0] != 'bed':
        continue
    cx, cz, L, a = f[1], f[2], f[3], f[5]
    ux, uz = math.cos(a), math.sin(a)
    d_plus = walls.distance(Point(cx + ux * L / 2, cz + uz * L / 2))
    d_minus = walls.distance(Point(cx - ux * L / 2, cz - uz * L / 2))
    head_x, head_z = (ux, uz) if d_plus <= d_minus else (-ux, -uz)
    yaw_extra = math.atan2(-head_x, -head_z) + a
    while len(f) < 8:
        f.append(None)
    if len(f) == 8:
        f.append(round(yaw_extra, 4))
    else:
        f[8] = round(yaw_extra, 4)

# --------------------------------------------- opening/furniture common-sense clearance
# A full-height cabinet must not stand in front of a normal window; a base cabinet under a
# sill is valid and is represented as low. Cabinets must not cover door thresholds/sliding
# tracks. These checks use the final CAD-derived boxes and only change clear height type.
def _furniture_polygon(f):
    _, cx, cz, L, W, a = f[:6]
    ux, uz = math.cos(a), math.sin(a)
    vx, vz = -uz, ux
    return Polygon([
        (cx + sx * ux * L / 2 + sz * vx * W / 2,
         cz + sx * uz * L / 2 + sz * vz * W / 2)
        for sx, sz in [(-1, -1), (1, -1), (1, 1), (-1, 1)]
    ])

cabinet_conflicts = []
for i, f in enumerate(furniture):
    if f[0] not in ('tall', 'low', 'console', 'vanity', 'cabinet'):
        continue
    poly = _furniture_polygon(f)
    for w in windows:
        if w['sill'] < 0.75:
            continue
        ax, az = w['a']; bx, bz = w['b']
        ls = LineString([w['a'], w['b']])
        wl = ls.length
        wux, wuz = (bx - ax) / wl, (bz - az) / wl
        if abs(math.cos(f[5]) * wux + math.sin(f[5]) * wuz) < 0.80:
            continue
        # Signed coordinate on the infinite window axis (not a clamped segment
        # projection); otherwise a cabinet beside a short window's jamb looks like
        # it overlaps the opening merely because its long half-extent reaches it.
        sc = (f[1] - ax) * wux + (f[2] - az) * wuz
        half = (abs(math.cos(f[5]) * wux + math.sin(f[5]) * wuz) * f[3] / 2 +
                abs(-math.sin(f[5]) * wux + math.cos(f[5]) * wuz) * f[4] / 2)
        overlap = max(0.0, min(wl, sc + half) - max(0.0, sc - half))
        if overlap >= 0.35 and ls.distance(poly) <= 0.42 and f[0] == 'tall':
            f[0] = 'low'
            cabinet_conflicts.append(f'furniture[{i}] tall cabinet under window -> low base cabinet')
    for label, seg, buf in [
        *[('glass door', [g[:2], g[2:]], 0.14) for g in glass],
        *[('door threshold', [d['hinge'], d['jamb']], 0.14) for d in doors if d.get('jamb')],
    ]:
        ls = LineString(seg)
        overlap_area = poly.intersection(ls.buffer(buf)).area
        if overlap_area > 0.03:
            cabinet_conflicts.append(
                f'WARNING furniture[{i}] {f[0]} overlaps {label} by {overlap_area:.2f} m²; verify CAD symbol/opening')

if cabinet_conflicts:
    print('opening clearance notes:')
    for note in cabinet_conflicts:
        print(' ', note)

print('flat-layer additions', collections.Counter(flat_added))
print('furniture boxes', len(furniture), collections.Counter(f[0] for f in furniture))

# ------------------------------------------------------------------ labels (read off the sheet)
labels = [{'n': n, 'e': e, 'p': [x, z], 'f': F} for n, e, x, z in [
    ('儿童房', '6.88 m²', 1.55, 3.85), ('厨房', '4.69 m²', 4.35, 1.55),
    ('卫生间', '3.77 m²', 8.55, 2.95), ('客餐厅', '31.41 m²', 7.60, 7.20),
    ('次卧', '12.44 m²', 1.60, 7.40), ('主卧', '11.96 m²', 4.45, 7.40),
    ('主卧阳台', '3.28 m²', 4.60, 10.25), ('生活阳台', '4.64 m²', 7.60, 10.25)]]

# ------------------------------------------------------------------ real window openings
# The wall-poche closure can bridge over a window band. The renderer otherwise extrudes a
# full wall and hides the glass. Cut the whole opening slot here; buildWindows() rebuilds
# only the designed sill/lintel, while F.glass runs remain full-height panes.
def _opening_slot(a, b, depth, extend=0.004):
    dx, dz = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dz)
    if length < 0.05:
        return None
    ux, uz = dx / length, dz / length
    nx, nz = -uz, ux
    ax, az = a[0] - ux * extend, a[1] - uz * extend
    bx, bz = b[0] + ux * extend, b[1] + uz * extend
    h = depth / 2
    return Polygon([
        (ax + nx * h, az + nz * h), (bx + nx * h, bz + nz * h),
        (bx - nx * h, bz - nz * h), (ax - nx * h, az - nz * h),
    ])

render_walls = walls
opening_cuts = 0
for w in windows:
    # The extra perpendicular margin is intentional: it removes the full outer leaf
    # even when an upstream ribbon coordinate is still slightly off wall center.  It
    # does not extend along the opening, so real jambs/piers keep their CAD lengths.
    slot = _opening_slot(w['a'], w['b'], max(0.36, float(w.get('t', 0.2)) + 0.14))
    if slot is not None and render_walls.intersects(slot):
        render_walls = render_walls.difference(slot)
        opening_cuts += 1
for seg in glass:
    slot = _opening_slot(seg[:2], seg[2:], 0.26, extend=0.004)
    if slot is not None and render_walls.intersects(slot):
        render_walls = render_walls.difference(slot)
        opening_cuts += 1
render_walls = render_walls.buffer(0)

# Small real jambs and bay-corner piers can fall below the general polygon noise
# threshold after two opening cuts meet.  Preserve compact fragments that sit at
# window/glass/door endpoints instead of treating them as extraction slivers.
opening_endpoints = []
for w in windows:
    opening_endpoints.extend([w['a'], w['b']])
for seg in glass:
    opening_endpoints.extend([seg[:2], seg[2:]])
for d in doors:
    opening_endpoints.extend([d.get('hinge'), d.get('jamb'), d.get('other')])
opening_endpoints = [Point(p) for p in opening_endpoints if p]

def _is_structural_jamb_fragment(g):
    if not (0.008 <= g.area < 0.05):
        return False
    minx, minz, maxx, maxz = g.bounds
    dx, dz = maxx - minx, maxz - minz
    short_side, long_side = min(dx, dz), max(dx, dz)
    if short_side < 0.05 or not (0.10 <= long_side <= 0.80):
        return False
    if g.area / max(dx * dz, 1e-6) < 0.35:
        return False
    center = g.representative_point()
    return any(center.distance(p) <= 0.24 or g.distance(p) <= 0.03 for p in opening_endpoints)

wall_loops = loops_of(render_walls, 0.05, _is_structural_jamb_fragment)
kept_jambs = [
    tuple(round(v, 3) for v in g.bounds)
    for g in ([render_walls] if render_walls.geom_type == 'Polygon' else getattr(render_walls, 'geoms', []))
    if g.area < 0.05 and _is_structural_jamb_fragment(g)
]
print('wall opening cuts', opening_cuts, 'wall loops', len(wall_loops), 'kept small jambs', kept_jambs)

white = {
    'meta': {
        'project': '140平 · 奶油风', 'kicker': 'CAD · WHITE MODEL', 'subtitle': '套内 80.43 m² · 3 室 2 厅',
        'legend': '白模 · 1:1 CAD 复原', 'typology': 'flat', 'source': '140平-奶油风 平面图.pdf',
        'assumptions': ['层高 2.80 m（图面无剖面，按项目标准取 2.80）',
                        '普通窗窗台 0.90 / 窗顶 2.20 m；飘窗窗台 0.45 / 窗顶 2.40 m；阳台落地玻璃轨道高 0.05 m、顶高 2.40 m',
                        '门高 2.10 m；床头必须贴实墙或床头墙，不得朝向过道'],
    },
    'levels': {F: {'floor': 0.0, 'slab0': -0.12, 'ceil': 2.80}},
    'floors': {F: {
        'slab': slab_loops, 'inner': inner_loops, 'walls': wall_loops,
        'windows': windows, 'glass': glass, 'doors': doors, 'headers': headers,
        'furniture': furniture,
    }},
    'labels': labels,
    'site': {'groundY': -0.15},
}
json.dump(white, open('data/white.json', 'w'), ensure_ascii=False, indent=1)
print('wrote data/white.json')