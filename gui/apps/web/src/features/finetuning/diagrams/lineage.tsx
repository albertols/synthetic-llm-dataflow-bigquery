import { useId } from "react";

import type { DiagramProps } from "@/components/MiniDiagram";

/** One adapter key over time: the job that trained it, then every job that found it in the store. */
export default function LineageDiagram({ className }: DiagramProps) {
  const titleId = useId();
  const jobs = [
    { x: 40, label: "trained", sub: "job 1", trained: true },
    { x: 130, label: "reused", sub: "job 2", trained: false },
    { x: 220, label: "reused", sub: "job 3", trained: false },
  ];
  return (
    <svg viewBox="0 0 320 96" role="img" aria-labelledby={titleId} className={className} width="100%">
      <title id={titleId}>
        A time line of three jobs that share one adapter key. The first trained the adapter; the next two found it in
        the adapter store and reused it. Each job wrote one row.
      </title>
      <line x1="20" y1="44" x2="300" y2="44" stroke="var(--chart-axis)" />
      {jobs.map((job) => (
        <g key={job.sub}>
          <circle
            cx={job.x}
            cy="44"
            r="8"
            fill={job.trained ? "var(--accent)" : "var(--surface-1)"}
            stroke={job.trained ? "var(--accent)" : "var(--text-2)"}
            strokeWidth="2"
          />
          <text x={job.x} y="24" fill="var(--text-1)" fontSize="10" textAnchor="middle">
            {job.label}
          </text>
          <text x={job.x} y="68" fill="var(--text-3)" fontSize="9" textAnchor="middle">
            {job.sub}
          </text>
        </g>
      ))}
      <text x="288" y="40" fill="var(--text-3)" fontSize="9" textAnchor="end">
        time
      </text>
      <text x="160" y="90" fill="var(--text-2)" fontSize="10" textAnchor="middle">
        one adapter key, one row a job
      </text>
    </svg>
  );
}
