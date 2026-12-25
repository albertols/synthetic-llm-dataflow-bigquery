/**
 * The model's pool of one column, in the column drawer (ADR 0051 D4): the pool's values against its target, whether
 * the ladder stagnated, its attempts against today's call budget, how many landed rows share a value on average at
 * this run's row count (rows landed ÷ pool values), its first values, and a link to the pool on the RAG page.
 *
 * Read from `synthetic_rag.freetext_pools` through the RAG page's own query (`/api/rag/pools`: the named query
 * `rag.pools`, filtered by reference digest, store key and column), so it works wherever a deployment wrote pools.
 * A store that cannot be read (the local run history keeps none) or holds no pool under the key says so.
 */
import { Link } from "@tanstack/react-router";
import { ArrowRight, CircleCheck, TriangleAlert } from "lucide-react";

import { EmptyState } from "@/components/EmptyState";
import { InfoHint } from "@/components/InfoHint";
import { Skeleton } from "@/components/ui/skeleton";
import { usePools } from "@/lib/api";
import { formatCompact, formatCount, formatPercent } from "@/lib/format";

import { callBudget, inferPoolRoute, reuseAt, ROUTE_LABELS } from "../../rag/lib/pools";
import { POOL_PREVIEW_VALUES, PoolValues } from "../../rag/pools/PoolValues";
import type { PoolLookup } from "../lib/pools";

function Figure({ label, concept, children }: { label: string; concept?: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-0.5 rounded-md border border-border bg-surface-1 px-3 py-2">
      <dt className="flex items-center gap-0.5 text-[11px] text-text-3">
        {label}
        {concept ? <InfoHint concept={concept} /> : null}
      </dt>
      <dd className="font-mono text-sm text-text-1 tabular-nums">{children}</dd>
    </div>
  );
}

export function PoolView({ lookup, column }: { lookup: PoolLookup; column: string }) {
  const query = usePools(
    lookup.digest ? { digest: lookup.digest, column, ...(lookup.key ? { model_uri: lookup.key } : {}) } : undefined,
  );
  const id = "drawer-pool";
  const heading = (
    <h3 id={id} className="flex items-center gap-0.5 text-sm font-semibold text-text-1">
      The model&apos;s pool
      <InfoHint concept="rag:pool-target" />
    </h3>
  );
  if (!lookup.digest)
    return (
      <section aria-labelledby={id} className="grid gap-2">
        {heading}
        <p className="text-sm text-text-2">
          This table&apos;s registry entry carries no reference digest, so its pool cannot be looked up.
        </p>
      </section>
    );
  const pools = query.data?.data ?? [];
  // The store keys a pool by (digest, key, column); without a key, the newest model's row of the column is not
  // this launch's: show nothing rather than a guess.
  const pool = lookup.key ? (pools.find((p) => p.model_uri === lookup.key) ?? null) : null;
  const target = pool?.target ?? null;
  const fill = pool && pool.target > 0 ? pool.distinct / pool.target : null;
  const budget = pool ? callBudget(pool.target) : null;
  const perValue = pool && lookup.rows !== null ? reuseAt(lookup.rows, pool.distinct) : null;
  const route = pool ? inferPoolRoute(pool) : null;
  return (
    <section aria-labelledby={id} className="grid gap-3" data-testid="pool-view">
      {heading}
      {query.isPending ? (
        <div role="status" aria-busy="true">
          <span className="sr-only">Loading the pool</span>
          <Skeleton className="h-24 w-full" />
        </div>
      ) : query.error ? (
        <EmptyState
          compact
          headingLevel="none"
          title="The pool store could not be read here"
          description={`${String(query.error.message)} — synthetic_rag.freetext_pools holds pools only where a deployment's pool layer wrote them; the local run history keeps none.`}
        />
      ) : !pool ? (
        <EmptyState
          compact
          headingLevel="none"
          title="No pool stored under this launch's key"
          description={`synthetic_rag.freetext_pools has no ${column} pool for this reference sample under ${lookup.key ?? "an unknown key"}: the pool layer did not keep it here, or the store was cleared since.`}
        />
      ) : (
        <>
          <dl className="grid gap-2 sm:grid-cols-2 xl:grid-cols-4">
            <Figure label="Values against the target" concept="rag:pool-target">
              {formatCount(pool.distinct)} of {formatCount(target)}
              {fill !== null ? <span className="text-text-3"> ({formatPercent(fill, 0)})</span> : null}
            </Figure>
            <Figure label="Ladder exit" concept="rag:pool-stagnation">
              {pool.stagnated ? (
                <span className="inline-flex items-center gap-1 text-status-warn-text">
                  <TriangleAlert className="size-3.5" aria-hidden="true" />
                  stagnated
                </span>
              ) : (
                <span className="inline-flex items-center gap-1">
                  <CircleCheck className="size-3.5" aria-hidden="true" />
                  {fill !== null && fill >= 1 ? "reached target" : "no stagnation flag"}
                </span>
              )}
            </Figure>
            <Figure label="Attempts against today's budget" concept="rag:call-budget">
              {formatCount(pool.attempts)} / {formatCount(budget)}
              {route ? <span className="block text-[11px] text-text-3">{ROUTE_LABELS[route]}</span> : null}
            </Figure>
            <Figure label="Landed rows per value" concept="rag:pool-reuse">
              {perValue === null ? "—" : `${formatCompact(perValue)}×`}
              <span className="block text-[11px] text-text-3">
                {lookup.rows === null
                  ? "rows landed unknown"
                  : `${formatCount(lookup.rows)} rows ÷ ${formatCount(pool.distinct)} values`}
              </span>
            </Figure>
          </dl>
          <div className="grid gap-2">
            <p className="text-xs text-text-3">
              The first {Math.min(POOL_PREVIEW_VALUES, pool.distinct)} of {formatCount(pool.distinct)} values, in
              insertion order; rows draw from them uniformly, with replacement.
            </p>
            <PoolValues pool={pool} />
          </div>
        </>
      )}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-text-3">
        <Link
          to="/rag"
          search={{
            ...(lookup.sourceTable ? { table: lookup.sourceTable } : {}),
            digest: lookup.digest,
            ...(lookup.key ? { model: lookup.key } : {}),
          }}
          hash="pools"
          className="inline-flex items-center gap-1 text-link underline-offset-2 hover:underline"
        >
          This pool on the RAG page
          <ArrowRight className="size-3.5" aria-hidden="true" />
        </Link>
        <span>
          Keyed by the reference sample {lookup.digest.slice(0, 10)} and{" "}
          {lookup.keySource === "record" ? "the record's pool cache key" : "the launch's model_uri"}
          {lookup.key ? <code className="ml-1 font-mono [overflow-wrap:anywhere]">{lookup.key}</code> : null}. The store
          keeps one pool per key: an earlier launch of the same sample and key may have built it.
        </span>
      </div>
    </section>
  );
}
