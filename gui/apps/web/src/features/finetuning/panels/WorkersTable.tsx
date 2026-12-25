import type { ServingWorkerSummary } from "@contracts/finetuning";

import { InfoHint } from "@/components/InfoHint";
import { Table, TableBody, TableCell, TableContainer, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { formatCount, formatFixed, MISSING } from "@/lib/format";

import { fmtGib, fmtShare } from "../lib/format";

/** What each worker's sampling process read of its server and its GPU over the job. */
export function WorkersTable({ workers }: { workers: readonly ServingWorkerSummary[] }) {
  return (
    <TableContainer aria-label="Workers">
      <Table>
        <TableHeader>
          <TableRow>
            <TableHead>
              <span className="inline-flex items-center gap-1">
                Worker <InfoHint concept="ft:sampler" />
              </span>
            </TableHead>
            <TableHead className="text-right">Readings</TableHead>
            <TableHead className="text-right">Failed</TableHead>
            <TableHead className="text-right">Tokens generated</TableHead>
            <TableHead className="text-right">Preemptions</TableHead>
            <TableHead className="text-right">
              <span className="inline-flex items-center gap-1">
                KV cache peak <InfoHint concept="ft:kv-cache" />
              </span>
            </TableHead>
            <TableHead className="text-right">Decoding peak</TableHead>
            <TableHead className="text-right">Waiting peak</TableHead>
            <TableHead className="text-right">
              <span className="inline-flex items-center gap-1">
                GPU peak <InfoHint concept="ft:gpu" />
              </span>
            </TableHead>
            <TableHead className="text-right">GPU memory peak</TableHead>
          </TableRow>
        </TableHeader>
        <TableBody>
          {workers.map((worker) => (
            <TableRow key={worker.worker}>
              <TableCell className="font-mono text-xs break-all">{worker.worker}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(worker.samples)}</TableCell>
              <TableCell className="text-right tabular-nums">{formatCount(worker.sample_errors)}</TableCell>
              <TableCell className="text-right tabular-nums">
                {worker.server_generation_tokens !== null ? formatCount(worker.server_generation_tokens) : MISSING}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {worker.server_preemptions !== null ? formatCount(worker.server_preemptions) : MISSING}
              </TableCell>
              <TableCell className="text-right tabular-nums">{fmtShare(worker.kv_cache_peak)}</TableCell>
              <TableCell className="text-right tabular-nums">
                {worker.requests_running_peak !== null ? formatCount(worker.requests_running_peak) : MISSING}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {worker.requests_waiting_peak !== null ? formatCount(worker.requests_waiting_peak) : MISSING}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {worker.gpu_utilisation_peak !== null ? `${formatFixed(worker.gpu_utilisation_peak, 0)} %` : MISSING}
              </TableCell>
              <TableCell className="text-right tabular-nums">
                {worker.gpu_memory_used_peak_mib !== null
                  ? `${fmtGib(worker.gpu_memory_used_peak_mib)}${worker.gpu_memory_total_mib ? ` of ${fmtGib(worker.gpu_memory_total_mib)}` : ""}`
                  : MISSING}
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  );
}
