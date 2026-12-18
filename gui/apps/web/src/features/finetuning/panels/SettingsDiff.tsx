import { configDiff, parseSnapshot } from "@contracts/record";

import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { MISSING } from "@/lib/format";

const PROVENANCE_VARIANT = { file: "accent", flag: "info", default: "neutral" } as const;

/** The config sections a fit or its serving reads; a difference elsewhere is another launch's business. */
export const FIT_SECTIONS = ["nemo", "serving", "generation", "sampling"] as const;

function shown(value: unknown): string {
  if (value === undefined) return MISSING;
  if (value === "") return "(empty)";
  return typeof value === "string" ? value : (JSON.stringify(value) ?? MISSING);
}

/**
 * The generator settings that differ between the launches that trained the compared adapters,
 * from each launch's config snapshot (ADR 0044): only the keys whose values differ, and only the
 * sections a fit or its serving reads.
 */
export function SettingsDiff({
  labels,
  configs,
}: {
  labels: readonly string[];
  /** `validation_runs.config` of each adapter's training run; null when the run has no snapshot. */
  configs: readonly (string | null)[];
}) {
  const snapshots = configs.map((config) => parseSnapshot(config));
  const rows = configDiff(snapshots).filter((row) =>
    (FIT_SECTIONS as readonly string[]).includes(row.key.split(".")[0] ?? ""),
  );
  const missing = labels.filter((_, i) => snapshots[i] === null);
  return (
    <Card>
      <CardHeader>
        <CardTitle>Settings that differ</CardTitle>
        <CardDescription>
          From each launch's config snapshot: the keys of nemo, serving, generation and sampling whose values differ.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-2">
        {missing.map((label) => (
          <p key={label} className="text-xs text-text-3">
            No config snapshot for {label}: its launch wrote no generation record (ADR 0044).
          </p>
        ))}
        {rows.length ? (
          <TableContainer aria-label="Settings that differ">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Key</TableHead>
                  {labels.map((label) => (
                    <TableHead key={label}>{label}</TableHead>
                  ))}
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((row) => (
                  <TableRow key={row.key}>
                    <TableCell className="font-mono text-xs">{row.key}</TableCell>
                    {row.values.map((value, i) => {
                      const origin = row.provenance[i];
                      return (
                        <TableCell key={labels[i]} className="font-mono text-xs">
                          <span className="flex flex-wrap items-center gap-1.5">
                            {shown(value)}
                            {origin && origin in PROVENANCE_VARIANT ? (
                              <Badge variant={PROVENANCE_VARIANT[origin as keyof typeof PROVENANCE_VARIANT]}>
                                {origin}
                              </Badge>
                            ) : null}
                          </span>
                        </TableCell>
                      );
                    })}
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableContainer>
        ) : snapshots.filter((s) => s !== null).length >= 2 ? (
          <p className="text-sm text-text-2">
            The launches that trained these adapters used the same nemo, serving, generation and sampling settings.
          </p>
        ) : null}
      </CardContent>
    </Card>
  );
}
