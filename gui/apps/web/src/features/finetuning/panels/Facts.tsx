import type { ReactNode } from "react";

import { InfoHint } from "@/components/InfoHint";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { cn } from "@/lib/cn";

export interface Fact {
  label: string;
  value: ReactNode;
  /** Concept id for the (i) beside the label. */
  concept?: string;
  /** A value that is an identifier or a path: monospace, breaks anywhere. */
  mono?: boolean;
}

/** A titled list of label and value pairs: the facts of one thing, each with its (i). */
export function Facts({
  title,
  description,
  concept,
  facts,
  className,
  children,
}: {
  title: string;
  description?: ReactNode;
  concept?: string;
  facts: readonly Fact[];
  className?: string;
  children?: ReactNode;
}) {
  return (
    <Card className={className}>
      <CardHeader>
        <div className="flex items-center gap-1">
          <CardTitle>{title}</CardTitle>
          {concept ? <InfoHint concept={concept} /> : null}
        </div>
        {description ? <CardDescription>{description}</CardDescription> : null}
      </CardHeader>
      <CardContent className="grid gap-3">
        <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
          {facts.map((fact) => (
            <div key={fact.label} className="flex min-w-0 flex-col gap-0.5">
              <dt className="flex items-center gap-1 text-xs text-text-3">
                {fact.label}
                {fact.concept ? <InfoHint concept={fact.concept} /> : null}
              </dt>
              <dd className={cn("min-w-0 text-text-1", fact.mono && "font-mono text-xs break-all")}>{fact.value}</dd>
            </div>
          ))}
        </dl>
        {children}
      </CardContent>
    </Card>
  );
}
