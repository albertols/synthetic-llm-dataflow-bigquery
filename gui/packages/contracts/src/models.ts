/**
 * The served models and GPU profiles (ADR 0055), as `scripts/gui/export_knobs.py` exports the
 * compatibility registry (`generated/models.json`): what a base model is, for the FINE-TUNING
 * section's model card and its "memory against the card's" readings.
 *
 * Every value is read off the registry, which holds what somebody read off a checkpoint's own
 * files; the hub repository, pinned revision and licence come from the table the weights are
 * staged from (`scripts/weights/nemo_bases.py`, `config/models.yml`). Zod-free.
 */

export interface ServingGpu {
  /** `serving.gpu`: l4, t4, a100. */
  id: string;
  machine_type: string;
  accelerator: string;
  /** What the card reports to its driver, in GiB. */
  memory_gib: number;
  compute_capability: string;
  /** What a launch serves in when `serving.vllm_dtype` is unset. */
  dtype: string;
  cost_rank: number;
}

export interface ModelFamily {
  name: string;
  /** Found in a model's path, it names the family. */
  match: string;
  /** Whether NeMo Safe Synthesizer fine-tunes this family (`b5_nemo_safe_synthesizer`). */
  nemo: boolean;
  float16: string;
  evidence: string;
}

export interface ServedModel {
  /** The registry's key, e.g. `smollm3_3b`. */
  id: string;
  /** `<family>/<model>` under `synthetic/models/` of the models bucket. */
  path: string;
  family: string;
  /** The longest context a server accepts for it, in tokens. */
  context: number;
  dtype: string;
  /** Its weight files, in 10^9 bytes. */
  weights_gb: number;
  load_gib: number | null;
  kv_bytes_per_token: number | null;
  /** The hub repository the weights were staged from, once; never read at run time. */
  hub_repo: string | null;
  revision: string | null;
  licence: string | null;
  /** The checkpoint's own model card. */
  card_url: string | null;
  /** What this repository has run it for, in its own words. */
  known: string | null;
}

export interface ModelsFile {
  generated_by: string;
  note: string;
  gpus: ServingGpu[];
  families: ModelFamily[];
  models: ServedModel[];
  exported_from?: Record<string, unknown>;
}

/** Lower case, letters and digits only: how the registry compares a path with a URI. */
const squash = (text: string) => text.toLowerCase().replace(/[^a-z0-9]/g, "");

/**
 * The registry's entry for a launch's `model_uri`: the one whose `path` is found inside the URI,
 * case, dashes, dots and slashes ignored (as `sdfb_core.compatibility` finds it); the longest
 * path wins. Undefined for a model the registry does not hold.
 */
export function findModel(file: Pick<ModelsFile, "models">, uri: string | null | undefined): ServedModel | undefined {
  if (!uri) return undefined;
  const target = squash(uri);
  return file.models
    .filter((model) => target.includes(squash(model.path)))
    .sort((a, b) => b.path.length - a.path.length)[0];
}

/** The family a model path belongs to: the first whose `match` is found in it. */
export function findFamily(
  file: Pick<ModelsFile, "families">,
  uri: string | null | undefined,
): ModelFamily | undefined {
  if (!uri) return undefined;
  const target = uri.toLowerCase();
  return file.families.find((family) => target.includes(family.match));
}

export function findGpu(file: Pick<ModelsFile, "gpus">, profile: string | null | undefined): ServingGpu | undefined {
  return profile ? file.gpus.find((gpu) => gpu.id === profile) : undefined;
}

const DTYPE_BYTES: Record<string, number> = { float16: 2, bfloat16: 2, float32: 4 };

/**
 * A checkpoint's parameters from the size of its weight files and its dtype: an estimate, for a
 * model no fit has counted. A checkpoint that holds more than the text model (vision or audio
 * towers) reads high.
 */
export function approxParameters(model: Pick<ServedModel, "weights_gb" | "dtype">): number | null {
  const bytes = DTYPE_BYTES[model.dtype];
  return bytes ? Math.round((model.weights_gb * 1e9) / bytes) : null;
}
