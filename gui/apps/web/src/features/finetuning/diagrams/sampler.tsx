import { useId } from "react";

import type { DiagramProps } from "@/components/MiniDiagram";

/** A worker's processes send requests to one server; one of them also reads the server's metrics. */
export default function SamplerDiagram({ className }: DiagramProps) {
  const titleId = useId();
  const processes = [18, 50, 82];
  return (
    <svg viewBox="0 0 320 116" role="img" aria-labelledby={titleId} className={className} width="100%">
      <title id={titleId}>
        Three processes of one worker send requests to the worker's model server. One of them, the sampling process,
        also reads the server's metrics on a thread of its own. Its rows carry the server's figures for the whole
        worker.
      </title>
      {processes.map((y, i) => (
        <g key={y}>
          <rect
            x="12"
            y={y}
            width="92"
            height="22"
            rx="4"
            fill={i === 0 ? "var(--accent-soft)" : "var(--surface-3)"}
            stroke={i === 0 ? "var(--accent)" : "var(--border)"}
          />
          <text x="58" y={y + 15} fill="var(--text-1)" fontSize="10" textAnchor="middle">
            {i === 0 ? "sampling process" : `process ${i + 1}`}
          </text>
          <line x1="104" y1={y + 11} x2="204" y2="56" stroke="var(--chart-axis)" />
        </g>
      ))}
      <rect x="204" y="34" width="104" height="44" rx="4" fill="var(--surface-3)" stroke="var(--border)" />
      <text x="256" y="53" fill="var(--text-1)" fontSize="11" textAnchor="middle">
        model server
      </text>
      <text x="256" y="68" fill="var(--text-3)" fontSize="9" textAnchor="middle">
        one per worker
      </text>
      <path d="M 256 34 C 256 4, 120 2, 96 18" fill="none" stroke="var(--accent)" strokeDasharray="4 3" />
      <text x="176" y="12" fill="var(--text-2)" fontSize="9" textAnchor="middle">
        /metrics, every period
      </text>
      <text x="160" y="110" fill="var(--text-3)" fontSize="9" textAnchor="middle">
        solid: requests · dashed: readings
      </text>
    </svg>
  );
}
