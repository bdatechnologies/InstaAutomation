export interface Point {
  x: number;
  y: number;
}
/** One piece of a curve: its two handles and where it ends. */
type Piece = [Point, Point, Point];

/** Smooth curve through the points that never dips below or rises above them (monotone cubic). */
function pieces(pts: Point[]): Piece[] {
  const n = pts.length;
  if (n < 2) return [];
  const dx: number[] = [];
  const slope: number[] = [];
  for (let i = 0; i < n - 1; i++) {
    dx.push(pts[i + 1].x - pts[i].x);
    slope.push((pts[i + 1].y - pts[i].y) / (dx[i] || 1));
  }
  const t: number[] = [slope[0]];
  for (let i = 1; i < n - 1; i++) {
    t.push(slope[i - 1] * slope[i] <= 0 ? 0 : (slope[i - 1] + slope[i]) / 2);
  }
  t.push(slope[n - 2]);
  for (let i = 0; i < n - 1; i++) {
    if (slope[i] === 0) {
      t[i] = 0;
      t[i + 1] = 0;
      continue;
    }
    const a = t[i] / slope[i];
    const b = t[i + 1] / slope[i];
    const h = a * a + b * b;
    if (h > 9) {
      const k = 3 / Math.sqrt(h);
      t[i] = k * a * slope[i];
      t[i + 1] = k * b * slope[i];
    }
  }
  return dx.map((step, i) => {
    const h = step / 3;
    return [
      { x: pts[i].x + h, y: pts[i].y + t[i] * h },
      { x: pts[i + 1].x - h, y: pts[i + 1].y - t[i + 1] * h },
      pts[i + 1],
    ];
  });
}

const at = (p: Point) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`;
const draw = (all: Piece[]) => all.map(([a, b, end]) => ` C${at(a)} ${at(b)} ${at(end)}`).join('');

/** The curve as an SVG path. */
export const smoothPath = (pts: Point[]): string => (pts.length ? `M${at(pts[0])}${draw(pieces(pts))}` : '');

/** How high the curve is at any place along it. */
export function heightAlong(pts: Point[]): (x: number) => number {
  const all = pieces(pts);
  return (x) => {
    const i = Math.max(0, Math.min(all.length - 1, pts.findIndex((p) => p.x >= x) - 1));
    if (!all.length || x >= pts[pts.length - 1].x) return pts[pts.length - 1].y;
    const [a, b, end] = all[i];
    const from = pts[i];
    // The handles sit at one and two thirds, so the way along a piece is simply how far x is.
    const t = Math.max(0, (x - from.x) / (end.x - from.x || 1));
    const u = 1 - t;
    return u * u * u * from.y + 3 * u * u * t * a.y + 3 * u * t * t * b.y + t * t * t * end.y;
  };
}

/** The area between two curves over the same places: along the top one, and back along the other. */
export function bandPath(top: Point[], bottom: Point[]): string {
  if (!top.length) return '';
  const under = pieces(bottom);
  const back = under.map(([a, b], i): Piece => [b, a, bottom[i]]).reverse();
  return `${smoothPath(top)} L${at(bottom[bottom.length - 1])}${draw(back)} Z`;
}
