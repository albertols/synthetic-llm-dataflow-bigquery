import { Link } from "@tanstack/react-router";
import { ArrowLeft, SearchX } from "lucide-react";
import type { ReactNode } from "react";

import { Callout } from "@/components/Callout";
import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";

export const EYEBROW = "Fine-tuning";

/**
 * A control in a chart's header. Under 640 px the title, a control and "View data" do not fit on
 * one line, and the title is what gives way: there the control takes a line of its own, last.
 */
export const HEADER_CONTROL = "order-last w-full sm:order-none sm:w-auto";

/** A page's skeleton while its request is in flight. */
export function Loading({ title, description }: { title: string; description: string }) {
  return (
    <div className="flex flex-col gap-6" role="status" aria-busy="true">
      <PageHeader eyebrow={EYEBROW} title={title} description={description} />
      <div className="grid gap-4 md:grid-cols-3 xl:grid-cols-6">
        {[0, 1, 2, 3, 4, 5].map((i) => (
          <Skeleton key={i} className="h-24" />
        ))}
      </div>
      <Skeleton className="h-72 w-full" />
    </div>
  );
}

/** A page that has nothing to show: the id is unknown, or the request failed. */
export function Unavailable({
  title,
  heading,
  description,
  back,
}: {
  title: string;
  heading: string;
  description: ReactNode;
  /** Where "back" leads: an engine's inventory, or the section. */
  back?: { engine: string } | undefined;
}) {
  return (
    <div className="flex flex-col gap-6">
      <PageHeader eyebrow={EYEBROW} title={title} />
      <EmptyState
        icon={SearchX}
        title={heading}
        description={description}
        action={
          <Button asChild variant="secondary">
            {back ? (
              <Link to="/fine-tuning/$engine" params={{ engine: back.engine }}>
                <ArrowLeft aria-hidden="true" />
                All adapters
              </Link>
            ) : (
              <Link to="/fine-tuning">
                <ArrowLeft aria-hidden="true" />
                Fine-tuning
              </Link>
            )}
          </Button>
        }
      />
    </div>
  );
}

/**
 * What the server said about the two tables (`x-contract-warnings`): a deployment that has not
 * created one answers as an empty table, and names it. Each line carries the command that creates it.
 */
export function TableNotes({ warnings }: { warnings: readonly string[] }) {
  const missing = warnings.filter((warning) => warning.startsWith("table not found"));
  if (!missing.length) return null;
  return (
    <Callout tone="warn" title="A telemetry table does not exist in this project">
      <ul className="grid gap-1">
        {missing.map((warning) => (
          <li key={warning}>{warning}</li>
        ))}
      </ul>
      <p className="mt-2">
        Both tables are optional (ADR 0056): a launch that fits adapters writes to the ones that exist, and says once
        which it skipped. docs/DEPLOYMENT_PREREQUISITES.md has the two <span className="font-mono">bq mk</span> lines.
      </p>
    </Callout>
  );
}

/** The dry-run bytes a page's queries cost, beside the data they bought (BigQuery mode only). */
export function BytesNote({ bytes }: { bytes: readonly (number | null | undefined)[] }) {
  const known = bytes.filter((b): b is number => typeof b === "number");
  if (!known.length) return null;
  const total = known.reduce((sum, b) => sum + b, 0);
  return (
    <p className="text-xs text-text-3">
      These queries would scan {total.toLocaleString("en-US")} bytes (BigQuery dry run).
    </p>
  );
}
