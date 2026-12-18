/**
 * /fine-tuning: the engines that fine-tune, as `adapter_fits` knows them. With one engine (the
 * usual case: `b5_nemo_safe_synthesizer`) the page goes straight to its inventory; with none it
 * says what creates the first row.
 */
import { Link, Navigate } from "@tanstack/react-router";
import { ArrowRight, Sparkles } from "lucide-react";

import { EmptyState } from "@/components/EmptyState";
import { PageHeader } from "@/components/PageHeader";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { useFineTuningEngines } from "@/lib/api";
import { formatCount, formatDateTime } from "@/lib/format";

import { BytesNote, EYEBROW, Loading, TableNotes, Unavailable } from "./panels/States";

const DESCRIPTION =
  "The adapters an engine trained on top of a base model, how their fits went, which jobs trained or reused them, and how the model server performed while it wrote rows through them.";

export function EnginesPage() {
  const query = useFineTuningEngines();
  if (query.isPending) return <Loading title="Fine-tuning" description="Loading the engines that fine-tune…" />;
  if (query.error || !query.data)
    return (
      <Unavailable
        title="Fine-tuning"
        heading="The engines could not be loaded"
        description={String(query.error?.message ?? "Unknown error")}
      />
    );
  const { engines } = query.data.data;
  if (engines.length === 1)
    return <Navigate to="/fine-tuning/$engine" params={{ engine: engines[0]!.engine }} replace />;
  return (
    <div className="flex flex-col gap-6">
      <PageHeader eyebrow={EYEBROW} title="Fine-tuning" concept="ft:overview" description={DESCRIPTION} />
      <TableNotes warnings={query.data.warnings} />
      {engines.length === 0 ? (
        <EmptyState
          icon={Sparkles}
          title="No adapter has been recorded yet"
          description={
            <span>
              A launch of an engine that fine-tunes (<span className="font-mono">b5_nemo_safe_synthesizer</span>) writes
              one row per table to <span className="font-mono">adapter_fits</span>, and one per generation bundle to{" "}
              <span className="font-mono">serving_telemetry</span>, when those tables exist beside{" "}
              <span className="font-mono">validation_runs</span>. Adapters fitted before the tables existed appear here
              the next time a launch reuses them.
            </span>
          }
        />
      ) : (
        <ul className="grid gap-4 md:grid-cols-2">
          {engines.map((engine) => (
            <li key={engine.engine}>
              <Card>
                <CardHeader>
                  <CardTitle className="font-mono">{engine.engine}</CardTitle>
                  <CardDescription>
                    {formatCount(engine.adapters)} adapters over {formatCount(engine.tables)} tables ·{" "}
                    {formatCount(engine.trained)} trained, {formatCount(engine.reused)} reused,{" "}
                    {formatCount(engine.failed)} failed · last {formatDateTime(engine.latest_at)}
                  </CardDescription>
                </CardHeader>
                <CardContent>
                  <Button asChild variant="secondary">
                    <Link to="/fine-tuning/$engine" params={{ engine: engine.engine }}>
                      Adapters and jobs
                      <ArrowRight aria-hidden="true" />
                    </Link>
                  </Button>
                </CardContent>
              </Card>
            </li>
          ))}
        </ul>
      )}
      <BytesNote bytes={[query.data.bytesEstimate]} />
    </div>
  );
}
