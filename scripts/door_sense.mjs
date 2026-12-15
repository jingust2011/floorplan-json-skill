// Shared CAD door-arc reading (used by doors_from_cad.mjs and cad_check.mjs).
// A swing door is drawn OPEN: arc centre = hinge, one arc end = closed-leaf tip (in the wall gap), other = open tip.
// The closed end is the one whose line continues into wall faces beyond hinge / tip while the span itself is wall-free.
const D = (p, q) => Math.hypot(p[0] - q[0], p[1] - q[1]);
// wall-face length collinear with hinge→end: behind the hinge, beyond the tip, and inside the leaf span
export function wallRun(c, end, wallSegs) {
  const r = D(c, end), u = [(end[0] - c[0]) / r, (end[1] - c[1]) / r];
  let behind = 0, beyond = 0, inside = 0;
  for (const s of wallSegs) {
    const dx = s[2] - s[0], dz = s[3] - s[1], L = Math.hypot(dx, dz); if (L < 0.05) continue;
    if (Math.abs(dx * u[1] - dz * u[0]) / L > 0.05) continue;                         // not parallel
    const off = Math.abs(-(s[0] - c[0]) * u[1] + (s[1] - c[1]) * u[0]); if (off > 0.25) continue;
    const t0 = (s[0] - c[0]) * u[0] + (s[1] - c[1]) * u[1], t1 = (s[2] - c[0]) * u[0] + (s[3] - c[1]) * u[1];
    const lo = Math.min(t0, t1), hi = Math.max(t0, t1);
    inside += Math.max(0, Math.min(hi, r - 0.08) - Math.max(lo, 0.08));
    behind += Math.max(0, Math.min(hi, -0.03) - Math.max(lo, -1.5));
    beyond += Math.max(0, Math.min(hi, r + 1.5) - Math.max(lo, r + 0.03));
  }
  return { r, behind, beyond, inside };
}
export function wallScore(c, end, wallSegs) {
  const w = wallRun(c, end, wallSegs);
  return (w.behind + w.beyond >= 0.15 ? 1 : 0) - (w.inside > 0.3 * w.r ? 1 : 0);
}
// → { closed, open } arc ends, or null when the walls do not decide.
// 1st test: wall continues on the leaf line and the span is free (wallScore). Tie (e.g. a door in a corner, where
// both leaf lines meet walls): the closed line is the one with wall on BOTH sides of the gap.
export function readArc(arc, wallSegs) {
  const W0 = wallScore(arc.c, arc.p0, wallSegs), W1 = wallScore(arc.c, arc.p1, wallSegs);
  if (W0 !== W1) return W0 > W1 ? { closed: arc.p0, open: arc.p1 } : { closed: arc.p1, open: arc.p0 };
  const s = p => { const w = wallRun(arc.c, p, wallSegs); return Math.min(w.behind, w.beyond) - w.inside; };
  const S0 = s(arc.p0), S1 = s(arc.p1);
  if (Math.abs(S0 - S1) < 0.15) return null;
  return S0 > S1 ? { closed: arc.p0, open: arc.p1, tie: true } : { closed: arc.p1, open: arc.p0, tie: true };
}
