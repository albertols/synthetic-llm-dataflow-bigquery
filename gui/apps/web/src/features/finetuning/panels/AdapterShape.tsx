import type { AdapterFit } from "@contracts/finetuning";
import { trainableShare } from "@contracts/finetuning";

import { Badge } from "@/components/ui/badge";
import { formatBytes, formatCount, MISSING } from "@/lib/format";

import { fmtParameters, fmtShare } from "../lib/format";
import { Facts, type Fact } from "./Facts";

/** An adapter's shape, as its own two files say it: method, rank, modules, parameters, size. */
export function AdapterShape({ fit }: { fit: AdapterFit }) {
  const share = trainableShare(fit);
  const facts: Fact[] = [
    { label: "Method", value: fit.adapter_method ?? MISSING, concept: "ft:method" },
    {
      label: "Rank · alpha",
      value: fit.adapter_rank !== null ? `r = ${fit.adapter_rank} · α = ${fit.adapter_alpha ?? MISSING}` : MISSING,
      concept: "ft:rank",
    },
    { label: "Dropout", value: fit.adapter_dropout ?? MISSING },
    {
      label: "Target modules",
      concept: "ft:target-modules",
      value: fit.target_modules.length ? (
        <span className="flex flex-wrap gap-1">
          {fit.target_modules.map((module) => (
            <Badge key={module} variant="outline" className="font-mono">
              {module}
            </Badge>
          ))}
        </span>
      ) : (
        MISSING
      ),
    },
    {
      label: "Trainable parameters",
      value:
        fit.trainable_parameters !== null
          ? `${fmtParameters(fit.trainable_parameters)} (${formatCount(fit.trainable_parameters)})`
          : MISSING,
    },
    { label: "Trainable share", value: fmtShare(share), concept: "ft:trainable-share" },
    { label: "Tensors", value: fit.adapter_tensors !== null ? formatCount(fit.adapter_tensors) : MISSING },
    { label: "Size", value: formatBytes(fit.adapter_bytes) },
    { label: "Columns the model writes", value: fit.model_columns ?? MISSING },
    { label: "Served as", value: fit.adapter_name ?? MISSING, mono: true },
    { label: "Key", value: fit.adapter_key ?? MISSING, mono: true, concept: "ft:key" },
    { label: "Stored at", value: fit.adapter_location ?? MISSING, mono: true },
  ];
  return (
    <Facts
      title="Adapter"
      concept="ft:adapter"
      description="Read from the adapter's own adapter_config.json and the header of its weights file; no weight is read."
      facts={facts}
    />
  );
}
