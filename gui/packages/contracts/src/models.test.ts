import { describe, expect, it } from "vitest";

import { approxParameters, findFamily, findGpu, findModel, type ModelsFile } from "./models";

const FILE: Pick<ModelsFile, "gpus" | "families" | "models"> = {
  gpus: [
    {
      id: "l4",
      machine_type: "g2-standard-8",
      accelerator: "nvidia-l4",
      memory_gib: 22.5,
      compute_capability: "8.9",
      dtype: "bfloat16",
      cost_rank: 2,
    },
  ],
  families: [
    { name: "qwen", match: "qwen", nemo: true, float16: "safe", evidence: "served in float16 on a T4" },
    { name: "smollm3", match: "smollm3", nemo: true, float16: "assumed", evidence: "not served here" },
  ],
  models: [
    {
      id: "qwen2_5_7b_instruct",
      path: "qwen2.5/7b-instruct",
      family: "qwen",
      context: 32768,
      dtype: "bfloat16",
      weights_gb: 15.23,
      load_gib: null,
      kv_bytes_per_token: 57344,
      hub_repo: "Qwen/Qwen2.5-7B-Instruct",
      revision: "a09a",
      licence: "apache-2.0",
      card_url: "https://huggingface.co/Qwen/Qwen2.5-7B-Instruct",
      known: null,
    },
    {
      id: "qwen2_5_1_5b_instruct",
      path: "qwen2.5/1.5b-instruct",
      family: "qwen",
      context: 32768,
      dtype: "bfloat16",
      weights_gb: 3.09,
      load_gib: null,
      kv_bytes_per_token: 28672,
      hub_repo: null,
      revision: null,
      licence: null,
      card_url: null,
      known: null,
    },
    {
      id: "smollm3_3b",
      path: "smollm3/3b",
      family: "smollm3",
      context: 65536,
      dtype: "bfloat16",
      weights_gb: 6.15,
      load_gib: null,
      kv_bytes_per_token: 73728,
      hub_repo: null,
      revision: null,
      licence: null,
      card_url: null,
      known: null,
    },
  ],
};

describe("the served models", () => {
  it("finds a model by its path inside a launch's URI, case, dashes, dots and slashes ignored", () => {
    expect(findModel(FILE, "gs://bucket/synthetic/models/qwen2.5/7b-instruct/v1/")?.id).toBe("qwen2_5_7b_instruct");
    expect(findModel(FILE, "models/Qwen-2.5-7B-Instruct/v1")?.id).toBe("qwen2_5_7b_instruct");
    expect(findModel(FILE, "gs://bucket/synthetic/models/smollm3/3b/v1/")?.id).toBe("smollm3_3b");
  });

  it("keeps two models of one family apart", () => {
    expect(findModel(FILE, "gs://b/models/qwen2.5/1.5b-instruct/v1/")?.id).toBe("qwen2_5_1_5b_instruct");
  });

  it("has no entry for a model the registry does not hold, or for no URI", () => {
    expect(findModel(FILE, "gs://b/models/mystery/9b/v1/")).toBeUndefined();
    expect(findModel(FILE, null)).toBeUndefined();
    expect(findGpu(FILE, "h100")).toBeUndefined();
    expect(findGpu(FILE, null)).toBeUndefined();
  });

  it("names the family of a model the registry has no entry for", () => {
    expect(findFamily(FILE, "models/qwen-9-99b/v1")?.name).toBe("qwen");
    expect(findFamily(FILE, "models/unknown/v1")).toBeUndefined();
  });

  it("finds a GPU profile by its id", () => {
    expect(findGpu(FILE, "l4")?.memory_gib).toBe(22.5);
  });

  it("estimates parameters from the weight files' size and the dtype", () => {
    // 6.15 GB of two-byte parameters.
    expect(approxParameters({ weights_gb: 6.15, dtype: "bfloat16" })).toBe(3_075_000_000);
    expect(approxParameters({ weights_gb: 4, dtype: "float32" })).toBe(1_000_000_000);
    expect(approxParameters({ weights_gb: 4, dtype: "int8" })).toBeNull();
  });
});
