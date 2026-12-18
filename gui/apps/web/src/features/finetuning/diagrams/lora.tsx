import { useId } from "react";

import type { DiagramProps } from "@/components/MiniDiagram";

/** A frozen weight matrix W and the two small trained matrices B and A added beside it. */
export default function LoraDiagram({ className }: DiagramProps) {
  const titleId = useId();
  return (
    <svg viewBox="0 0 320 120" role="img" aria-labelledby={titleId} className={className} width="100%">
      <title id={titleId}>
        A layer's input goes through the frozen weight matrix W and, beside it, through two small trained matrices, A
        then B, of rank r. The two results are added: the base model is never changed.
      </title>
      <text x="16" y="64" fill="var(--text-2)" fontSize="11">
        x
      </text>
      <line x1="28" y1="60" x2="62" y2="60" stroke="var(--chart-axis)" />
      <line x1="62" y1="32" x2="62" y2="92" stroke="var(--chart-axis)" />
      <line x1="62" y1="32" x2="84" y2="32" stroke="var(--chart-axis)" />
      <line x1="62" y1="92" x2="84" y2="92" stroke="var(--chart-axis)" />
      <rect x="84" y="12" width="96" height="40" rx="4" fill="var(--surface-3)" stroke="var(--border)" />
      <text x="132" y="30" fill="var(--text-1)" fontSize="11" textAnchor="middle">
        W (frozen)
      </text>
      <text x="132" y="44" fill="var(--text-3)" fontSize="9" textAnchor="middle">
        d × k
      </text>
      <rect x="84" y="76" width="34" height="32" rx="4" fill="var(--accent-soft)" stroke="var(--accent)" />
      <text x="101" y="96" fill="var(--text-1)" fontSize="11" textAnchor="middle">
        A
      </text>
      <line x1="118" y1="92" x2="146" y2="92" stroke="var(--accent)" />
      <text x="132" y="86" fill="var(--text-3)" fontSize="9" textAnchor="middle">
        r
      </text>
      <rect x="146" y="76" width="34" height="32" rx="4" fill="var(--accent-soft)" stroke="var(--accent)" />
      <text x="163" y="96" fill="var(--text-1)" fontSize="11" textAnchor="middle">
        B
      </text>
      <line x1="180" y1="32" x2="226" y2="32" stroke="var(--chart-axis)" />
      <line x1="180" y1="92" x2="226" y2="92" stroke="var(--accent)" />
      <line x1="226" y1="32" x2="226" y2="92" stroke="var(--chart-axis)" />
      <circle cx="226" cy="60" r="9" fill="var(--surface-1)" stroke="var(--text-2)" />
      <text x="226" y="64" fill="var(--text-1)" fontSize="12" textAnchor="middle">
        +
      </text>
      <line x1="235" y1="60" x2="268" y2="60" stroke="var(--chart-axis)" />
      <text x="274" y="64" fill="var(--text-2)" fontSize="11">
        W′x
      </text>
      <text x="132" y="118" fill="var(--text-3)" fontSize="9" textAnchor="middle">
        trained: r·(d + k) parameters
      </text>
    </svg>
  );
}
