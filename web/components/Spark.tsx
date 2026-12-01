export function Spark({ values, w = 90, h = 28 }: { values: number[]; w?: number; h?: number }) {
  if (values.length < 2) return <svg width={w} height={h} />;
  const lo = Math.min(...values, 0), hi = Math.max(...values, 0);
  const span = hi - lo || 1;
  const pts = values.map((v, i) => `${(i / (values.length - 1)) * w},${h - ((v - lo) / span) * (h - 2) - 1}`).join(" ");
  const last = values[values.length - 1];
  const zero = h - ((0 - lo) / span) * (h - 2) - 1;
  return (
    <svg width={w} height={h} aria-hidden>
      <line x1={0} x2={w} y1={zero} y2={zero} stroke="var(--line)" />
      <polyline points={pts} fill="none" stroke={last >= 0 ? "var(--up)" : "var(--down)"} strokeWidth={1.6} />
    </svg>
  );
}
