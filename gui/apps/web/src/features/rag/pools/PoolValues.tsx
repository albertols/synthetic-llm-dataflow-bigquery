/**
 * A pool's first values, in insertion order (`synthetic_rag.freetext_pools.values`): shared by the RAG page's pool
 * preview and the EVALUATION column drawer's pool view, so both show a pool the same way.
 */
import type { FreetextPool } from "@contracts/api";

/** How many values a preview shows. */
export const POOL_PREVIEW_VALUES = 24;

export function PoolValues({ pool, limit = POOL_PREVIEW_VALUES }: { pool: FreetextPool; limit?: number }) {
  return (
    <ul className="flex flex-wrap gap-1.5" aria-label={`First values of the ${pool.column} pool`}>
      {pool.values.slice(0, limit).map((v, i) => (
        <li
          key={`${v}-${i}`}
          className="rounded-sm border border-border bg-surface-2 px-1.5 py-0.5 font-mono text-xs text-text-1"
        >
          {v}
        </li>
      ))}
    </ul>
  );
}
