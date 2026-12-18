import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { MISSING } from "@/lib/format";

/** A value as text: strings as they are, anything else as JSON. */
function shown(value: unknown): string {
  if (value === null || value === undefined) return MISSING;
  if (typeof value === "string") return value === "" ? "(empty)" : value;
  return JSON.stringify(value) ?? MISSING;
}

/**
 * A JSON object a row carries as text, as a list of its keys: an engine's `extras`, a trainer's
 * arguments, the libraries of the environment that fitted an adapter. Whatever the keys are, they
 * are shown: a future engine needs no code here.
 */
export function KeyValues({
  title,
  description,
  values,
  empty,
}: {
  title: string;
  description?: string;
  values: Record<string, unknown>;
  empty: string;
}) {
  const entries = Object.entries(values).sort(([a], [b]) => (a < b ? -1 : 1));
  return (
    <Card>
      <CardHeader>
        <CardTitle>{title}</CardTitle>
        {description ? <CardDescription>{description}</CardDescription> : null}
      </CardHeader>
      <CardContent>
        {entries.length ? (
          <dl className="grid grid-cols-[minmax(0,auto)_minmax(0,1fr)] gap-x-4 gap-y-1 text-xs">
            {entries.map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="font-mono text-text-3">{key}</dt>
                <dd className="font-mono break-all text-text-1">{shown(value)}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-sm text-text-3">{empty}</p>
        )}
      </CardContent>
    </Card>
  );
}
