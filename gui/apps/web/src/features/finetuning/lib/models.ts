/** The base model and GPU profile of a fit, from the exported compatibility registry (ADR 0055). */
import { fittedOnProfileCard } from "@contracts/finetuning";
import { models } from "@contracts/generated/models";
import type { AdapterFitsRow } from "@contracts/generated/schemas";
import { approxParameters, findFamily, findGpu, findModel, type ServedModel } from "@contracts/models";

export interface ModelCardFacts {
  /** The registry's entry; undefined for a model it does not hold. */
  model: ServedModel | undefined;
  family: string | null;
  /** Whether NeMo Safe Synthesizer fine-tunes the family. */
  nemo: boolean | null;
  float16: string | null;
  float16Evidence: string | null;
  /** Parameters estimated from the weight files' size; a fit's own count is exact and wins. */
  approxParameters: number | null;
}

export function modelCard(uri: string | null | undefined): ModelCardFacts {
  const model = findModel(models, uri);
  const family = findFamily(models, model?.path ?? uri);
  return {
    model,
    family: model?.family ?? family?.name ?? null,
    nemo: family?.nemo ?? null,
    float16: family?.float16 ?? null,
    float16Evidence: family?.evidence ?? null,
    approxParameters: model ? approxParameters(model) : null,
  };
}

/** A GPU profile's memory in GiB (`serving.gpu`); null for a profile the registry does not hold. */
export const gpuMemoryGib = (profile: string | null | undefined): number | null =>
  findGpu(models, profile)?.memory_gib ?? null;

/**
 * The memory of the card a fit ran on, in GiB: its GPU profile's. Null when the fit ran on another
 * device (a development machine: the profile names the card a job would use) or the registry does
 * not hold the profile, so a fit's memory is never read as a share of a card it did not run on.
 */
export const fitCardGib = (fit: Pick<AdapterFitsRow, "gpu_profile" | "device"> | null | undefined): number | null =>
  fit && fittedOnProfileCard(fit) ? gpuMemoryGib(fit.gpu_profile) : null;

export const gpuOf = (profile: string | null | undefined) => findGpu(models, profile);
