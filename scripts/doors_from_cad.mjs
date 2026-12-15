#!/usr/bin/env node
// CAD swing-door arcs → floors[F].doors entries (swing / double), with the opening direction read mechanically.
// Never set "open: ±90" by eye: models routinely flip it, or put the closed leaf inside a solid wall, until the
// CAD arc is compared. Convention used by components.js:
//   swing  { hinge, jamb, open }   hinge = arc centre, jamb = closed-leaf tip (in the wall line), open = signed degrees
//                                  from the closed leaf to the open leaf in world atan2(z, x) (+X east, +Z south)
//   double { hinge, other, open }  the two hinges; open applies to `hinge`, the other leaf mirrors it
// Which arc end is "closed": the one lying in the wall opening (wall faces continue on its line, the span itself is free
// of wall). Leaf-line counting is only a fallback: CAD door blocks draw frames / leaves inconsistently.
//
// Usage: node scripts/doors_from_cad.mjs debug/cad_1F.json [--cal data/cal.json] [--floor 1F] [--rmin 0.45] [--rmax 1.3]
//        (world-frame CAD JSON from extract_dxf_layers.py --origin / --floors). Wall / door layers come from cal.json
//        "roles" (same mapping as cad_check.mjs). Prints JSON; merge it into build_data.mjs, then add ids, h and mat.
//        Arcs that are not door swings (bed corners, bath tubs, curved cabinets, wardrobe door swings in front of a
//        cabinet) are rejected: a door arc sweeps ≈ 90° and its hinge sits on a wall line. Rejected and ambiguous arcs
//        are listed with the reason. NEVER relabel arcs into a door layer by radius alone.
import fs from 'fs';
import { readArc } from './door_sense.mjs';
import { makeRoleOf, loadRoles } from './roles.mjs';

const argv = process.argv.slice(2);
const opt = (k, d) => { const i = argv.indexOf('--' + k); return i >= 0 ? argv[i + 1] : d; };
const file = argv[0];
if (!file) { console.error('Usage: node scripts/doors_from_cad.mjs debug/cad_<F>.json [--cal data/cal.json] [--floor F]'); process.exit(2); }
const C = JSON.parse(fs.readFileSync(file, 'utf8'));
if (C.frame !== 'world') console.error('warning: CAD JSON is not in world frame — coordinates will be raw');
const roleOf = makeRoleOf(loadRoles({ cal: opt('cal'), roles: opt('roles'), near: file }));
const RMIN = +opt('rmin', 0.45), RMAX = +opt('rmax', 1.3);
const FL = opt('floor', (file.match(/cad2?_([^.]+)\.json$/) || [])[1] || 'F');
const r3 = v => Math.round(v * 1000) / 1000;
const D = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1]);
const ang = (c, p) => Math.atan2(p[1] - c[1], p[0] - c[0]);
const wrap = a => Math.atan2(Math.sin(a), Math.cos(a));
const snap = deg => Math.abs(Math.abs(deg) - 90) <= 10 ? Math.sign(deg) * 90 : Math.round(deg);   // CAD arcs are ~90°

const segsOf = role => Object.entries(C.layers || {}).filter(([k]) => roleOf(k).includes(role)).flatMap(([, v]) => v.s);
const doorSegs = segsOf('door');
const wallSegs = segsOf('wall');
if (!wallSegs.length) { console.error('ERROR: no CAD layer has role "wall" — set cal.json "roles".wall (the opening test needs the walls)'); process.exit(2); }
const segDist = (p, s) => {
  const dx = s[2] - s[0], dz = s[3] - s[1], L2 = dx * dx + dz * dz;
  const t = L2 ? Math.max(0, Math.min(1, ((p[0] - s[0]) * dx + (p[1] - s[1]) * dz) / L2)) : 0;
  return Math.hypot(p[0] - s[0] - t * dx, p[1] - s[1] - t * dz);
};
const nearWall = (p, tol) => wallSegs.some(s => segDist(p, s) <= tol);
let pool = (C.arcs || []).filter(a => roleOf(a.layer).includes('door'));
const fromAny = !pool.length;
if (fromAny) {
  console.error('note: no arcs on a "door" layer — screening arcs on every layer (map roles.door in cal.json if the drawing has one)');
  pool = C.arcs || [];
}
const rejected = [], seen = new Set();
const arcs = pool.filter(a => {
  const key = [a.c, a.p0, a.p1].flat().map(v => v.toFixed(2)).join(',');
  if (seen.has(key)) return false; seen.add(key);                                 // the same arc drawn twice
  const why = a.r < RMIN || a.r > RMAX ? `radius ${a.r.toFixed(2)} outside ${RMIN}–${RMAX}`
    : Math.abs(Math.abs(wrap(ang(a.c, a.p1) - ang(a.c, a.p0))) * 180 / Math.PI - 90) > 15 ? `sweep ${(Math.abs(wrap(ang(a.c, a.p1) - ang(a.c, a.p0))) * 180 / Math.PI).toFixed(0)}° (door swings ≈ 90°)`
    : !nearWall(a.c, 0.15) ? 'hinge not on a wall line (furniture / cabinet arc?)'
    : null;
  if (why && a.r >= 0.3) rejected.push({ layer: a.layer, c: a.c, r: a.r, why });
  return !why;
});

// leaf lines at an arc end: door-layer lines starting at the hinge and ending at that arc end (a leaf is usually drawn
// as a thin rectangle = 2+ lines; the frame/jamb line on the closed side is usually 1 line or none)
const leafAt = (a, end) => doorSegs.filter(s => {
  const A = [s[0], s[1]], B = [s[2], s[3]], [n, f] = D(A, a.c) < D(B, a.c) ? [A, B] : [B, A];
  return D(n, a.c) < 0.1 && Math.abs(D(f, a.c) - a.r) < 0.1 && Math.abs(wrap(ang(a.c, f) - ang(a.c, end))) < 0.15;
}).length;
const out = [], ambiguous = [], used = new Set();
const items = arcs.map((a, idx) => {
  const rd = readArc(a, wallSegs);
  let openEnd = null, closedEnd = null, how;
  if (rd) { closedEnd = rd.closed; openEnd = rd.open; how = rd.tie ? 'wall on both sides of the gap (both leaf lines touch walls; resolved by the gap test — keep it unless the overlay shows the closed leaf in solid wall)' : 'wall line'; }
  else {                                    // fall back to the drawn leaf (thin rectangle = more lines at the open end)
    const L0 = leafAt(a, a.p0), L1 = leafAt(a, a.p1); how = `leaf lines ${L0}/${L1} (wall test tied — CHECK)`;
    if (L0 !== L1) [openEnd, closedEnd] = L0 > L1 ? [a.p0, a.p1] : [a.p1, a.p0];
  }
  return { idx, a, openEnd, closedEnd, how };
});
// a double door is two leaves whose closed tips meet halfway between the hinges: decide it geometrically first,
// it does not need the wall test (the meeting point has no wall)
for (const A of items) for (const B of items) {
  if (A.idx >= B.idx || Math.abs(A.a.r - B.a.r) > 0.15 || Math.abs(D(A.a.c, B.a.c) - A.a.r - B.a.r) > 0.12) continue;
  for (const pa of [A.a.p0, A.a.p1]) for (const pb of [B.a.p0, B.a.p1]) if (D(pa, pb) < 0.12) {
    A.closedEnd = pa; A.openEnd = pa === A.a.p0 ? A.a.p1 : A.a.p0;
    B.closedEnd = pb; B.openEnd = pb === B.a.p0 ? B.a.p1 : B.a.p0;
  }
}
// pair double doors: two arcs whose closed tips meet
for (const A of items) for (const B of items) {
  if (A.idx >= B.idx || used.has(A.idx) || used.has(B.idx) || !A.closedEnd || !B.closedEnd) continue;
  if (D(A.closedEnd, B.closedEnd) < 0.12 && Math.abs(A.a.r - B.a.r) < 0.15) {
    const aC = ang(A.a.c, A.closedEnd), aO = ang(A.a.c, A.openEnd);
    out.push({ id: `${FL.toLowerCase()}-d${out.length + 1}`, kind: 'double', hinge: A.a.c.map(r3), other: B.a.c.map(r3), h: 2.2, open: snap(wrap(aO - aC) * 180 / Math.PI), _from: 'paired arcs' });
    used.add(A.idx); used.add(B.idx);
  }
}
for (const it of items) {
  if (used.has(it.idx)) continue;
  if (!it.closedEnd) { ambiguous.push({ c: it.a.c, r: it.a.r, p0: it.a.p0, p1: it.a.p1 }); continue; }
  const aC = ang(it.a.c, it.closedEnd), aO = ang(it.a.c, it.openEnd);
  out.push({ id: `${FL.toLowerCase()}-d${out.length + 1}`, kind: 'swing', hinge: it.a.c.map(r3), jamb: it.closedEnd.map(r3), h: 2.2, open: snap(wrap(aO - aC) * 180 / Math.PI), _from: it.how });
}
console.log(JSON.stringify({ floor: FL, doors: out, ambiguous, rejected }, null, 1));
console.error(`${FL}: ${out.length} door(s) read, ${ambiguous.length} ambiguous, ${rejected.length} arc(s) rejected as not-a-door${fromAny ? ' (screened from all layers)' : ''}`);
if (ambiguous.length) console.error('  ambiguous arcs: read them on the plan (which arc end lies in the wall opening?) — do not drop them silently');
