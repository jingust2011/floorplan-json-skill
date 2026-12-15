#!/usr/bin/env python3
"""Vector-PDF plan -> world-frame CAD JSON (metres, +X east, +Z south) for the cad-to-3d gates.

Split out of a KuJiale-style PDF export:
  BS-*            -> A-WALL   (wall bodies, filled poche)
  DS-门窗          -> A-WIN / A-LEAF / A-SLIDE (+ door arcs), classified below
  DS-活动家具/定制柜/电器/洁具/五金 -> A-FURN
  DS-绿化陈设      -> A-PLANT
  FC-*            -> A-FLOOR
"""
import pymupdf, json, math, collections, os
from shapely.geometry import Polygon, Point
from shapely.ops import unary_union

PDF = os.environ.get('FLOORPLAN_PDF', 'plan.pdf')
# 矢量 PDF 通常需要按图面尺寸/外墙角标定；未传环境变量时保留 140㎡ 测试户型参数。
SX = float(os.environ.get('FLOORPLAN_SX', '0.023807'))
SY = float(os.environ.get('FLOORPLAN_SY', '0.024076'))
X0 = float(os.environ.get('FLOORPLAN_X0', '275.94'))
Y0 = float(os.environ.get('FLOORPLAN_Y0', '80.64'))
W = lambda x, y: [(x - X0) * SX, (y - Y0) * SY]
r3 = lambda v: round(v, 3)

doc = pymupdf.open(PDF); pg = doc[0]
layers = collections.defaultdict(lambda: {"s": []})
fills = collections.defaultdict(list)
flat_boxes = []
curves = []

def lay(n):
    if n.startswith('BS-'): return 'A-WALL'
    if n.startswith('DS-门窗'): return 'A-OPEN'
    if n.startswith('DS-绿化'): return 'A-PLANT'
    if n.startswith(('DS-活动家具', 'DS-定制柜', 'DS-电器', 'DS-洁具', 'DS-定制五金')): return 'A-FURN'
    if n.startswith('FC-'): return 'A-FLOOR'
    return n

for d in pg.get_drawings():
    name = d.get('layer') or '0'
    col, fill = d.get('color'), d.get('fill')
    L = lay(name)
    if L == '0':
        # Flattened KuJiale furniture (beds / rugs / nightstands) lives on layer 0.
        # Keep rectilinear ink as its own role; fills and bezier detail are skipped to
        # avoid turning wood-grain / textile fills into wall-like polygons or bloating JSON.
        L = 'A-FLAT'
    if L in ('图框', 'SH-尺寸标注', 'SH-符号标注'):
        continue
    pts = []
    for it in d.get('items', []):
        k = it[0]
        if k == 'l':
            a, b = it[1], it[2]
            if col: layers[L]["s"].append([*W(a.x, a.y), *W(b.x, b.y)])
            pts += [W(a.x, a.y), W(b.x, b.y)]
        elif k == 're':
            r = it[1]
            q = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
            if col:
                for i in range(4): layers[L]["s"].append([*W(*q[i]), *W(*q[(i + 1) % 4])])
            if fill: fills[L].append([W(*p) for p in q])
            pts += [W(*p) for p in q]
        elif k == 'c':
            if L == 'A-FLAT':
                continue
            p0, p1, p2, p3 = [it[i] for i in (1, 2, 3, 4)]
            cp = [(p0.x, p0.y)]
            for n in range(1, 9):
                t = n / 8; u = 1 - t
                cp.append((u**3*p0.x + 3*u*u*t*p1.x + 3*u*t*t*p2.x + t**3*p3.x,
                           u**3*p0.y + 3*u*u*t*p1.y + 3*u*t*t*p2.y + t**3*p3.y))
            for i in range(len(cp) - 1):
                if col: layers[L]["s"].append([*W(*cp[i]), *W(*cp[i + 1])])
            pts += [W(*p) for p in cp]
            if name.startswith('DS-门窗'):
                curves.append({'p0': W(*cp[0]), 'pm': W(*cp[4]), 'p1': W(*cp[-1])})
        elif k == 'qu':
            qu = it[1]
            q = [(p.x, p.y) for p in (qu.ul, qu.ur, qu.lr, qu.ll)]
            if fill: fills[L].append([W(*p) for p in q])
            if col:
                for i in range(4): layers[L]["s"].append([*W(*q[i]), *W(*q[(i + 1) % 4])])
            pts += [W(*p) for p in q]
    if fill and L == 'A-FLAT':
        # Complex flattened symbols (rugs / beds) are useful as bounding fills, but their
        # bezier outlines must not be flattened into wall polygons. Store bbox + complexity.
        rr = d['rect']
        q0, q1 = W(rr.x0, rr.y0), W(rr.x1, rr.y1)
        x0, x1 = sorted((q0[0], q1[0])); z0, z1 = sorted((q0[1], q1[1]))
        area = (x1 - x0) * (z1 - z0)
        if 0.10 <= area <= 9.0 and x1 - x0 <= 4.2 and z1 - z0 <= 4.2:
            flat_boxes.append([r3(x0), r3(z0), r3(x1), r3(z1), r3(area), len(d.get('items', []))])
    elif fill and len(pts) >= 3:
        fills[L].append(pts)

# ------------------------------------------------- flatten layer-0 line cleanup
# KuJiale repeats the same rectilinear edge across many fill/stroke paths. Drop
# sub-2 cm stitch fragments and exact duplicates so CAD gates stay fast and readable.
if 'A-FLAT' in layers:
    seen_flat = set()
    kept_flat = []
    for s in layers['A-FLAT']['s']:
        if math.hypot(s[2] - s[0], s[3] - s[1]) < 0.02:
            continue
        k = tuple(sorted(((round(s[0], 3), round(s[1], 3)),
                          (round(s[2], 3), round(s[3], 3)))))
        if k in seen_flat:
            continue
        seen_flat.add(k)
        kept_flat.append(s)
    layers['A-FLAT']['s'] = kept_flat
    print('A-FLAT cleaned segments', len(kept_flat))

# ---------------------------------------------------------------- door arcs
def circ3(a, b, c):
    ax, ay = a; bx, by = b; cx, cy = c
    d = 2 * (ax*(by-cy) + bx*(cy-ay) + cx*(ay-by))
    if abs(d) < 1e-9: return None
    ux = ((ax*ax+ay*ay)*(by-cy) + (bx*bx+by*by)*(cy-ay) + (cx*cx+cy*cy)*(ay-by)) / d
    uy = ((ax*ax+ay*ay)*(cx-bx) + (bx*bx+by*by)*(ax-cx) + (cx*cx+cy*cy)*(bx-ax)) / d
    return (ux, uy, math.hypot(ax-ux, ay-uy))

arcs, seen = [], set()
for c in curves:
    f = circ3(c['p0'], c['pm'], c['p1'])
    if not f: continue
    ux, uy, r = f
    if not (0.35 <= r <= 1.4): continue
    k = (round(ux, 2), round(uy, 2), round(r, 2))
    if k in seen: continue
    seen.add(k)
    arcs.append({'layer': 'A-DOOR', 'c': [r3(ux), r3(uy)], 'r': r3(r),
                 'p0': [r3(c['p0'][0]), r3(c['p0'][1])], 'p1': [r3(c['p1'][0]), r3(c['p1'][1])]})

# ---------------------------------------------------------------- classify the opening layer
foot = unary_union([Polygon(f) for f in fills['A-WALL'] if len(f) >= 3 and Polygon(f).is_valid]) if fills['A-WALL'] else None
print('wall fill polys', len(fills['A-WALL']), 'footprint', round(foot.area, 2) if foot else None, 'm2')

segs = layers['A-OPEN']['s']
curve_pts = set()
for c in curves:
    for p in (c['p0'], c['pm'], c['p1']):
        curve_pts.add((round(p[0], 2), round(p[1], 2)))

par = list(range(len(segs)))
def find(a):
    while par[a] != a: par[a] = par[par[a]]; a = par[a]
    return a
def uni(a, b):
    ra, rb = find(a), find(b)
    if ra != rb: par[ra] = rb
P = collections.defaultdict(list)
for i, s in enumerate(segs):
    P[(round(s[0], 2), round(s[1], 2))].append(i)
    P[(round(s[2], 2), round(s[3], 2))].append(i)
for k, ids in P.items():
    for a in ids[1:]: uni(ids[0], a)
comps = collections.defaultdict(list)
for i in range(len(segs)): comps[find(i)].append(i)

def is_arc(ids):
    if len(ids) < 6: return False
    ends = []
    for i in ids:
        ends += [(round(segs[i][0], 2), round(segs[i][1], 2)), (round(segs[i][2], 2), round(segs[i][3], 2))]
    return any(e in curve_pts for e in ends)

win, slide, leaf, report = [], [], [], []
for r, ids in comps.items():
    xs, ys = [], []
    for i in ids:
        s = segs[i]; xs += [s[0], s[2]]; ys += [s[1], s[3]]
    x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    dx, dz = x1 - x0, y1 - y0
    thin, lng = min(dx, dz), max(dx, dz)
    cx, cz = (x0 + x1) / 2, (y0 + y1) / 2
    db = foot.exterior.distance(Point(cx, cz)) if foot is not None else 99
    if is_arc(ids):
        report.append(('ARC', x0, x1, y0, y1, round(db, 2)))
    elif thin <= 0.30 and lng >= 0.5:
        near_hinge = any(math.hypot(cx - a['c'][0], cz - a['c'][1]) < a['r'] + 0.3 for a in arcs)
        if near_hinge and lng <= 1.2 and thin <= 0.16:
            leaf.append(ids); report.append(('LEAF', x0, x1, y0, y1, round(db, 2)))
        elif db <= 0.30:
            win.append(ids); report.append(('WIN', x0, x1, y0, y1, round(db, 2)))
        else:
            slide.append(ids); report.append(('SLIDE', x0, x1, y0, y1, round(db, 2)))
    else:
        leaf.append(ids); report.append(('OTHER', x0, x1, y0, y1, round(db, 2)))

def add(name, ids):
    for i in ids: layers[name]["s"].append(segs[i])
for g in win: add('A-WIN', g)
for g in slide: add('A-SLIDE', g)
for g in leaf: add('A-LEAF', g)
del layers['A-OPEN']

for r in sorted(report, key=lambda t: (t[0], t[1])):
    print(f"{r[0]:6s} x {r[1]:5.2f}..{r[2]:5.2f}  z {r[3]:5.2f}..{r[4]:5.2f}  edge {r[5]}")

out = {'frame': 'world', 'units': 'm', 'sx': SX, 'sy': SY, 'origin_pt': [X0, Y0],
       'layers': dict(layers), 'fills': dict(fills), 'flatBoxes': flat_boxes,
       'arcs': arcs, 'circles': [], 'inserts': [], 'texts': []}
out['digest'] = {'n': sum(len(v['s']) for v in layers.values()),
                 'sum': sum(abs(v) for L in layers.values() for s in L['s'] for v in s)}
json.dump(out, open('debug/cad_1F.json', 'w'))
print('layers:', {k: len(v['s']) for k, v in layers.items()})
print('arcs', len(arcs))
for a in arcs: print('   hinge', a['c'], 'r', a['r'])