import { ExternalLink } from "lucide-react";

import type { AdapterFitsRow } from "@contracts/generated/schemas";

import { Callout } from "@/components/Callout";
import { Badge } from "@/components/ui/badge";
import { formatCount, formatFixed, MISSING } from "@/lib/format";

import { fmtParameters, shortModel } from "../lib/format";
import { gpuOf, modelCard } from "../lib/models";
import { Facts, type Fact } from "./Facts";

type CardFit = Pick<
  AdapterFitsRow,
  "model_uri" | "gpu_profile" | "model_parameters" | "context_tokens" | "precision" | "device"
>;

/**
 * The base model an adapter was trained on and is served with: what the compatibility registry
 * holds for it (ADR 0055), the fit's own exact parameter count when it has one, and the links to
 * the checkpoint's own card.
 */
export function ModelCard({ fit }: { fit: CardFit }) {
  const card = modelCard(fit.model_uri);
  const gpu = gpuOf(fit.gpu_profile);
  const { model } = card;
  const parameters =
    fit.model_parameters !== null
      ? `${fmtParameters(fit.model_parameters)} (${formatCount(fit.model_parameters)}, counted by the fit)`
      : card.approxParameters !== null
        ? `≈ ${fmtParameters(card.approxParameters)} (from its weight files' size)`
        : MISSING;
  const facts: Fact[] = [
    { label: "Model", value: shortModel(fit.model_uri) },
    {
      label: "Family",
      value: card.family ? (
        <span className="flex flex-wrap items-center gap-1.5">
          {card.family}
          {card.nemo === null ? null : (
            <Badge variant={card.nemo ? "accent" : "neutral"}>
              {card.nemo ? "NeMo fine-tunes it" : "not a NeMo family"}
            </Badge>
          )}
        </span>
      ) : (
        MISSING
      ),
    },
    { label: "Parameters", value: parameters },
    {
      label: "Context",
      value:
        model || fit.context_tokens !== null
          ? [
              model ? `${formatCount(model.context)} tokens its own` : null,
              fit.context_tokens !== null ? `${formatCount(fit.context_tokens)} served and fitted in` : null,
            ]
              .filter(Boolean)
              .join(" · ")
          : MISSING,
    },
    {
      label: "Precision",
      value: [fit.precision, model ? `checkpoint ${model.dtype}` : null].filter(Boolean).join(" · ") || MISSING,
    },
    {
      label: "Weight files",
      value: model
        ? `${formatFixed(model.weights_gb, 2)} GB${model.load_gib ? ` · ${formatFixed(model.load_gib, 1)} GiB held when served` : ""}`
        : MISSING,
    },
    {
      label: "KV cache a token",
      value: model?.kv_bytes_per_token ? `${formatCount(model.kv_bytes_per_token)} bytes` : MISSING,
      concept: "ft:kv-cache",
    },
    { label: "Licence", value: model?.licence ?? MISSING },
    {
      label: "GPU profile",
      value: gpu
        ? `${gpu.id} · ${formatFixed(gpu.memory_gib, 1)} GiB · ${gpu.machine_type}`
        : (fit.gpu_profile ?? MISSING),
    },
    { label: "Fitted on", value: fit.device ?? MISSING },
    { label: "Model URI", value: fit.model_uri ?? MISSING, mono: true },
  ];
  return (
    <Facts
      title="Base model"
      concept="ft:model-card"
      description="What the adapter was trained on and is served with."
      facts={facts}
    >
      {model?.card_url ? (
        <ul className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
          <li>
            <a
              href={model.card_url}
              target="_blank"
              rel="noopener noreferrer"
              className="inline-flex items-center gap-1 text-link underline-offset-4 hover:underline"
            >
              {model.hub_repo} — model card
              <ExternalLink aria-hidden="true" className="size-3.5" />
              <span className="sr-only">(opens in a new tab)</span>
            </a>
          </li>
          {model.revision ? (
            <li className="text-xs text-text-3">
              staged once from revision <span className="font-mono">{model.revision.slice(0, 12)}</span>
            </li>
          ) : null}
        </ul>
      ) : null}
      {model ? null : (
        <Callout tone="info" title="Not in the compatibility registry">
          The registry holds no entry for this model, so its context, weight size and licence are not known here. The
          launch served it on what its own config.json says (ADR 0055).
        </Callout>
      )}
      {card.float16 === "unsafe" && card.float16Evidence ? (
        <p className="text-xs text-text-3">float16: {card.float16Evidence}</p>
      ) : null}
    </Facts>
  );
}
