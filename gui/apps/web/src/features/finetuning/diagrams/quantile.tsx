import { useId } from "react";

import type { DiagramProps } from "@/components/MiniDiagram";

/** A quantile read from cumulative buckets: find the bucket, then a straight line inside it. */
export default function QuantileDiagram({ className }: DiagramProps) {
  const titleId = useId();
  // Cumulative share at each bucket's upper bound.
  const bounds = [
    { x: 40, share: 0.1 },
    { x: 100, share: 0.38 },
    { x: 160, share: 0.8 },
    { x: 220, share: 0.96 },
    { x: 280, share: 1 },
  ];
  const y = (share: number) => 92 - share * 72;
  const target = 0.6;
  const lower = bounds[1]!;
  const upper = bounds[2]!;
  const at = lower.x + ((target - lower.share) / (upper.share - lower.share)) * (upper.x - lower.x);
  return (
    <svg viewBox="0 0 320 116" role="img" aria-labelledby={titleId} className={className} width="100%">
      <title id={titleId}>
        A cumulative curve over five latency buckets. The wanted share of requests is found between two bucket bounds,
        and the quantile is read off the straight line between them.
      </title>
      <line x1="30" y1="92" x2="300" y2="92" stroke="var(--chart-axis)" />
      <line x1="30" y1="20" x2="30" y2="92" stroke="var(--chart-axis)" />
      <polyline
        points={[`30,${y(0)}`, ...bounds.map((b) => `${b.x},${y(b.share)}`)].join(" ")}
        fill="none"
        stroke="var(--chart-1)"
        strokeWidth="2"
      />
      {bounds.map((b) => (
        <g key={b.x}>
          <circle cx={b.x} cy={y(b.share)} r="3" fill="var(--chart-1)" />
          <line x1={b.x} y1="92" x2={b.x} y2="96" stroke="var(--chart-axis)" />
        </g>
      ))}
      <line x1="30" y1={y(target)} x2={at} y2={y(target)} stroke="var(--accent)" strokeDasharray="4 3" />
      <line x1={at} y1={y(target)} x2={at} y2="92" stroke="var(--accent)" strokeDasharray="4 3" />
      <circle cx={at} cy={y(target)} r="4" fill="var(--accent)" stroke="var(--surface-2)" strokeWidth="2" />
      <text x="26" y={y(target) + 3} fill="var(--text-2)" fontSize="9" textAnchor="end">
        φ
      </text>
      <text x={at} y="108" fill="var(--text-1)" fontSize="10" textAnchor="middle">
        quantile
      </text>
      <text x="296" y="108" fill="var(--text-3)" fontSize="9" textAnchor="end">
        latency buckets
      </text>
    </svg>
  );
}
