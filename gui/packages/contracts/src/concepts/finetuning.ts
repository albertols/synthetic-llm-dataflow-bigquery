/**
 * FINE-TUNING tab concepts (`ft:` only): the section's metric catalogue. One entry per number the
 * tab shows about an adapter, its fit, and the model server that wrote rows through it: what it
 * is, how it is computed from `adapter_fits` and `serving_telemetry` (ADR 0056), how to read it,
 * and where it misleads.
 *
 * Two rules run through all of them. Every number of a serving row is what was gained since the
 * process's previous row, so the tab SUMS rows and takes the MAXIMUM of peaks. And the server's own
 * series are a worker's, never a table's: vLLM labels them by the served base model, not by
 * adapter, so a per-table figure is always the client's count.
 */
import { defineConcepts, type ConceptLink } from "../concept";

const REPO = "https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master";
const code = (label: string, path: string): ConceptLink => ({ label, url: `${REPO}/${path}`, kind: "code" });
const adr = (label: string, file: string): ConceptLink => ({ label, url: `${REPO}/docs/adr/${file}`, kind: "adr" });

const ADR_TELEMETRY = adr("ADR 0056 — model-side telemetry", "0056-model-side-telemetry.md");
const ADR_B5 = adr("ADR 0054 — b5_nemo_safe_synthesizer", "0054-b5-nemo-safe-synthesizer.md");
const ADR_REGISTRY = adr("ADR 0055 — serving compatibility registry", "0055-serving-compatibility-registry.md");
const METER = code(
  "handlers/serving_meter.py — ServingMeter, Sampler",
  "packages/sdfb-beam/src/sdfb_beam/handlers/serving_meter.py",
);
const FIT_ROW = code(
  "b5_nemo_safe_synthesizer/telemetry.py — fit_columns",
  "packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer/telemetry.py",
);
const TABLES = code(
  "sdfb_core/telemetry.py — the two tables' columns",
  "packages/sdfb-core/src/sdfb_core/telemetry.py",
);
const ENGINE = code(
  "b5_nemo_safe_synthesizer/engine.py — _sample_rows",
  "packages/sdfb-core/src/sdfb_core/engines/b5_nemo_safe_synthesizer/engine.py",
);
const FIT = code("sdfb_nemo/fit.py — the fit and its curve", "packages/sdfb-nemo/src/sdfb_nemo/fit.py");

const LORA: ConceptLink = {
  label: "Hu et al. 2022 — LoRA: low-rank adaptation of large language models (ICLR)",
  url: "https://arxiv.org/abs/2106.09685",
  kind: "paper",
};
const RSLORA: ConceptLink = {
  label: "Kalajdzievski 2023 — a rank stabilization scaling factor for LoRA (rsLoRA)",
  url: "https://arxiv.org/abs/2312.03732",
  kind: "paper",
};
const DORA: ConceptLink = {
  label: "Liu et al. 2024 — DoRA: weight-decomposed low-rank adaptation (ICML)",
  url: "https://arxiv.org/abs/2402.09353",
  kind: "paper",
};
const QLORA: ConceptLink = {
  label: "Dettmers et al. 2023 — QLoRA: efficient finetuning of quantized LLMs (NeurIPS)",
  url: "https://arxiv.org/abs/2305.14314",
  kind: "paper",
};
const PEFT: ConceptLink = {
  label: "Hugging Face PEFT — LoRA configuration",
  url: "https://huggingface.co/docs/peft/package_reference/lora",
  kind: "docs",
};
const SAFETENSORS: ConceptLink = {
  label: "Hugging Face — the safetensors format",
  url: "https://huggingface.co/docs/safetensors/index",
  kind: "docs",
};
const VLLM_METRICS: ConceptLink = {
  label: "vLLM — production metrics",
  url: "https://docs.vllm.ai/en/stable/usage/metrics/",
  kind: "docs",
};
const VLLM_DESIGN: ConceptLink = {
  label: "vLLM — metrics design (what each latency measures)",
  url: "https://docs.vllm.ai/en/stable/design/metrics/",
  kind: "docs",
};
const PAGED: ConceptLink = {
  label: "Kwon et al. 2023 — efficient memory management for LLM serving with PagedAttention (SOSP)",
  url: "https://arxiv.org/abs/2309.06180",
  kind: "paper",
};
const QUANTILE: ConceptLink = {
  label: "Prometheus — histogram_quantile",
  url: "https://prometheus.io/docs/prometheus/latest/querying/functions/#histogram_quantile",
  kind: "docs",
};
const NVIDIA_SMI: ConceptLink = {
  label: "NVIDIA — nvidia-smi",
  url: "https://docs.nvidia.com/deploy/nvidia-smi/index.html",
  kind: "docs",
};
const DATAFLOW_GPU: ConceptLink = {
  label: "Google Cloud — Dataflow GPU metrics",
  url: "https://docs.cloud.google.com/dataflow/docs/gpu/gpu-metrics",
  kind: "docs",
};

export const concepts = defineConcepts([
  {
    id: "ft:overview",
    title: "Fine-tuning",
    purpose:
      "An engine that fine-tunes trains one small adapter per table on top of the launch's base model, once, and then writes every row through it. This section shows the adapters, how their fits went, which jobs trained or reused them, and how the model server performed.",
    interpretation: {
      tip: "Start from an adapter's steps share and its loss curve; a fit the time cap cut is the first thing to rule out when rows come out poor.",
    },
    links: [ADR_B5, ADR_TELEMETRY],
  },
  {
    id: "ft:adapter",
    title: "Adapter (LoRA)",
    purpose:
      "A low-rank update added to a frozen base model: only two small matrices per adapted layer are trained, and the server applies them on top of the shared weights. One table has one adapter, so one server serves every table of a job.",
    formula:
      "W' = W + \\gamma\\, B A, \\qquad B \\in \\mathbb{R}^{d \\times r},\\ A \\in \\mathbb{R}^{r \\times k},\\ r \\ll \\min(d, k)",
    interpretation: {
      tip: "The base model is never changed: an adapter is megabytes, and a poor one is replaced by fitting again.",
    },
    pitfalls:
      "An adapter is trained on source rows and is as private as they are. The table shows its shape and its counts, never a weight or a value.",
    diagram: "finetuning:lora",
    links: [LORA, PEFT, ADR_B5],
    level: "table",
  },
  {
    id: "ft:method",
    title: "Adapter method",
    purpose:
      "Which variant of low-rank adaptation the adapter is, read from the flags of its own adapter_config.json. The variants differ in how the update is scaled or split, not in what is served.",
    formula:
      "\\gamma_{\\text{LoRA}} = \\frac{\\alpha}{r}, \\qquad \\gamma_{\\text{rsLoRA}} = \\frac{\\alpha}{\\sqrt{r}}",
    interpretation: {
      tip: "rslora: the scale falls with the square root of the rank, so a higher rank keeps learning. dora: the update is split into a magnitude and a direction. lora: the original scale.",
    },
    pitfalls:
      "QLoRA is not a kind of adapter: it trains a LoRA on a base quantised to 4 bits, and the file it leaves is a LoRA like any other. An engine that does it says so in its extras.",
    links: [LORA, RSLORA, DORA, QLORA, PEFT],
    level: "table",
  },
  {
    id: "ft:rank",
    title: "Rank and alpha",
    purpose:
      "The rank r is the width of the two trained matrices: it sets how many parameters the adapter has and how much it can change the model. Alpha scales the update.",
    formula: "\\text{trainable parameters} = \\sum_{\\text{modules}} r\\,(d_{\\text{in}} + d_{\\text{out}})",
    interpretation: {
      good: "A fit that ends by itself at a low loss: the rank was enough for the table.",
      bad: "A loss that stops falling early on a wide table can mean the rank is too low; a higher rank costs memory and steps.",
      tip: "nemo.lora_rank sets it, and is part of the adapter's key: another value fits every table again.",
    },
    links: [LORA, RSLORA, ADR_B5],
    level: "table",
  },
  {
    id: "ft:target-modules",
    title: "Target modules",
    purpose:
      "The layers of the base model the adapter was attached to, by name: usually the attention projections. Every other weight is served exactly as the checkpoint ships it.",
    links: [PEFT, LORA],
    level: "table",
  },
  {
    id: "ft:trainable-share",
    title: "Trainable share",
    purpose:
      "The adapter's parameters over the base model's. It is why a fit takes minutes rather than days, and why an adapter is megabytes.",
    formula: "\\text{share} = \\frac{\\text{trainable parameters}}{\\text{model parameters}}",
    interpretation: {
      tip: "Typically well under 1 %. The adapter's parameters are counted from its weights file's header; no weight is read.",
    },
    pitfalls:
      "The base model's count comes from the file the fit leaves beside the adapter; an adapter fitted before that file existed has no share.",
    links: [SAFETENSORS, FIT_ROW],
    level: "table",
  },
  {
    id: "ft:key",
    title: "Adapter key",
    purpose:
      "A hash of everything that shapes a fit: the table's reference sample, the base model, the served context, the GPU profile and the fit settings. The same key means the same adapter, so a launch that plans a key the store already holds trains nothing.",
    interpretation: {
      tip: "Changing a setting that only shapes sampling (the row temperature, the record guide) keeps the key. Changing the cap, the rank or the sample moves it and fits again.",
    },
    links: [ADR_B5, ADR_REGISTRY],
    level: "table",
  },
  {
    id: "ft:outcome",
    title: "Outcome",
    purpose:
      "What a job did about a table's adapter: trained it, reused one it found in the store, failed to fit it, or had no column for a model to write (no_model). Every job writes a row, a reuse included.",
    interpretation: {
      good: "reused: the launch cost no fit.",
      bad: "failed: the table landed no row from the model; the fit's reason is on the row.",
    },
    pitfalls:
      "An adapter fitted before the table existed is only ever seen reused: nobody recorded the job that trained it.",
    links: [ADR_TELEMETRY, FIT_ROW],
    level: "table",
  },
  {
    id: "ft:lineage",
    title: "Lineage",
    purpose:
      "Every job that trained or served one adapter, oldest first, each with its generator version and its config digest. It answers which code and settings produced the adapter and what has been generated through it since.",
    diagram: "finetuning:lineage",
    links: [ADR_TELEMETRY],
    level: "table",
  },
  {
    id: "ft:steps-share",
    title: "Steps share",
    purpose:
      "Optimizer steps the fit ran over the steps it planned. Below 100 % the time cap ended the fit before it had seen every record it was given.",
    formula: "\\text{steps share} = \\frac{\\text{optimizer steps}}{\\text{planned steps}}",
    interpretation: {
      good: "100 %: the fit saw every record of nemo.fit_records and stopped by itself.",
      bad: "A small share: the adapter was cut short and usually writes more records that are refused.",
      tip: "Raise nemo.fit_seconds_cap, use a faster GPU profile, or lower nemo.fit_records; each moves the adapter's key.",
    },
    pitfalls: "A fit can be cut and still be good enough: read it with the loss curve and the valid share.",
    links: [ADR_B5, FIT],
    level: "table",
  },
  {
    id: "ft:stopped-by",
    title: "Stopped by",
    purpose:
      "What ended the fit: records (it ran its planned steps) or seconds (nemo.fit_seconds_cap ran out first). A fit stopped by seconds keeps the adapter it had at that moment.",
    links: [ADR_B5, FIT],
    level: "table",
  },
  {
    id: "ft:loss",
    title: "Training loss",
    purpose:
      "The cross-entropy of the model's next-token predictions on the training examples, as the trainer logged it at each step: lower means the model predicts the table's records better. The curve is the fit's own record, kept beside the adapter.",
    formula:
      "\\mathcal{L} = -\\frac{1}{T}\\sum_{t=1}^{T} \\log p_\\theta(x_t \\mid x_{<t}), \\qquad \\text{perplexity} = e^{\\mathcal{L}}",
    interpretation: {
      good: "A curve that falls and flattens before the fit ends.",
      bad: "A curve still falling steeply where it stops: the cap cut a fit that was still learning.",
      tip: "Compare curves by step, not by time: seconds a step depend on the GPU and on how wide the table's records are.",
    },
    pitfalls:
      "It is the loss on the rows the model was trained on, not on held-out rows: it cannot show overfitting, and a low value does not prove the rows generated are good. The evaluation does that.",
    links: [FIT, ADR_TELEMETRY],
    level: "table",
  },
  {
    id: "ft:fit-seconds",
    title: "Fit time",
    purpose:
      "Wall-clock seconds the fit took, against the cap it was given. A fit happens once per adapter key; every later launch with the same key reuses it.",
    interpretation: {
      tip: "Fit seconds over optimizer steps is the seconds one step takes: the figure to compare two GPU profiles or two base models by.",
    },
    links: [ADR_B5],
    level: "table",
  },
  {
    id: "ft:peak-memory",
    title: "Peak memory",
    purpose:
      "The most GPU memory the fit held, in GB, as the trainer measured it. Against the card's memory it says how close the fit came to not fitting.",
    interpretation: {
      bad: "Close to the card's memory: a wider table or a longer example will run out, and the fit halves its records per example and tries again.",
    },
    pitfalls:
      "It is the fit's memory, not the server's: serving memory is on the job page, from nvidia-smi. The trainer reports GB (10⁹ bytes) and a card's memory is given in GiB (2³⁰ bytes): the share converts the card's, so 18 GB on a 22.5 GiB card is 74.5 %, not 80 %.",
    links: [ADR_B5, ADR_REGISTRY],
    level: "table",
  },
  {
    id: "ft:records-per-example",
    title: "Records per example",
    purpose:
      "How many of the table's records one training example packs, which is also how many one unguided completion writes. More records per example means fewer, longer sequences.",
    interpretation: {
      tip: "It is bounded by the served context: a table whose records are long packs fewer of them.",
    },
    links: [ADR_B5],
    level: "table",
  },
  {
    id: "ft:model-card",
    title: "Base model",
    purpose:
      "The checkpoint the adapter was trained on and is served with: its family, parameters, context length and precision, from the compatibility registry and the checkpoint's own files. The same adapter cannot be served on another base model.",
    interpretation: {
      tip: "Two adapters are comparable only on the same base model and GPU profile; the compare view says when they differ.",
    },
    links: [ADR_REGISTRY, ADR_B5],
    level: "model",
  },
  {
    id: "ft:serving-rows",
    title: "Serving rows",
    purpose:
      "One row per generation bundle and process: what the model client counted, what the engine drew, and what the worker's sampling process read of the server. Every number is the gain since that process's previous row.",
    formula:
      "\\text{total} = \\sum_{\\text{rows}} \\text{gain}, \\qquad \\text{peak} = \\max_{\\text{rows}} \\text{peak}",
    interpretation: {
      tip: "Sum counts and seconds, take the maximum of peaks, and never average a row's value: rows cover windows of different lengths.",
    },
    pitfalls:
      "A cancelled job leaves no serving row, and a project without the serving_telemetry table records none: the job page then says so instead of showing zeros.",
    links: [ADR_TELEMETRY, METER, TABLES],
  },
  {
    id: "ft:sampler",
    title: "The sampling process",
    purpose:
      "One process per worker reads the model server's own metrics and the GPU, on a thread of its own, every serving.telemetry_sample_seconds. Its rows carry the server's figures; every other process's rows carry its own requests only.",
    interpretation: {
      tip: "samples says how many readings a figure rests on. Few readings on a short run mean coarse peaks, not wrong sums.",
    },
    pitfalls:
      "The server's series are the worker's, whatever the table: vLLM labels them by the served base model, not by adapter. Read them per job and per worker, never per table.",
    diagram: "finetuning:sampler",
    links: [ADR_TELEMETRY, METER, VLLM_DESIGN],
  },
  {
    id: "ft:requests",
    title: "Requests",
    purpose:
      "Completions the table's model client asked the server for, counted by the client. One request is one sequence: one record when the launch guides records by their schema, several otherwise.",
    interpretation: {
      bad: "Request failures above zero: the server did not answer some requests; the engine drew them again.",
    },
    links: [ADR_TELEMETRY, METER],
    level: "table",
  },
  {
    id: "ft:tokens-per-second",
    title: "Tokens per second",
    purpose:
      "Completion tokens the answers report over the seconds between the table's first request and its last answer. It is the table's generation throughput as the client saw it, every worker together.",
    formula:
      "\\text{tokens/s} = \\frac{\\sum \\text{completion tokens}}{t_{\\text{last answer}} - t_{\\text{first request}}}",
    interpretation: {
      tip: "Compare two launches of the same base model and GPU profile. Rows per second follow from it through the tokens one record takes.",
    },
    pitfalls:
      "The window includes whatever the workers did between batches. A table that waited on another table's requests reads slower than the server was.",
    links: [ADR_TELEMETRY, METER],
    level: "table",
  },
  {
    id: "ft:request-seconds",
    title: "Request seconds",
    purpose:
      "Seconds from sending a request to its answer, on the client's clock, added over requests. The server's queue is in it, so with many requests in flight it is far more than the wall-clock time.",
    formula: "\\text{mean request seconds} = \\frac{\\sum \\text{request seconds}}{\\text{requests}}",
    interpretation: {
      tip: "The mean against the server's own end-to-end latency shows how much of a request was spent outside the server.",
    },
    links: [METER, VLLM_DESIGN],
    level: "table",
  },
  {
    id: "ft:valid-share",
    title: "Valid share",
    purpose:
      "Records that passed every check over the records the completions held. It is how much of the model's writing the engine could use.",
    formula: "\\text{valid share} = \\frac{\\text{rows valid}}{\\text{rows drawn}}",
    interpretation: {
      good: "Near 100 %: one request per row.",
      bad: "Low: the adapter writes records its columns do not allow, and each refused record costs another request.",
      tip: "nemo.record_guide: schema holds every record to the table's JSON Schema on the same adapter.",
    },
    pitfalls: "Rows valid can exceed rows requested: the last request of a batch may write more than the batch needed.",
    links: [ENGINE, ADR_B5],
    level: "table",
  },
  {
    id: "ft:rejection-reasons",
    title: "Rejection reasons",
    purpose:
      "Why records were refused, by reason and count: a category the column does not have, a value outside its range, a stretch of text that is no record. Each row keeps its fifty most frequent reasons.",
    interpretation: {
      tip: "One dominant reason on one column points at that column's check or at a fit that was cut; many small reasons point at the adapter as a whole.",
    },
    links: [ENGINE, ADR_B5],
    level: "table",
  },
  {
    id: "ft:ttft",
    title: "Time to first token",
    purpose:
      "Seconds from a request reaching the server to its first generated token, from the server's own histogram. It is the queue plus the prompt's prefill.",
    formula: "\\text{TTFT} = t_{\\text{first token}} - t_{\\text{arrival}}",
    interpretation: {
      good: "Short and tight: requests start decoding as they arrive.",
      bad: "A long tail: requests wait in the queue because more are in flight than the server decodes at once.",
    },
    pitfalls:
      "Batch generation sends many requests at once on purpose, so a long TTFT here is a full server, not a slow one. Read it with the queue time.",
    links: [VLLM_DESIGN, VLLM_METRICS],
  },
  {
    id: "ft:inter-token",
    title: "Inter-token latency",
    purpose:
      "Seconds between two consecutive tokens of one request, from the server's histogram: one observation per token. Its inverse is one request's decoding speed while it shares the GPU with the others.",
    formula: "\\text{ITL}_i = t_i - t_{i-1}",
    interpretation: {
      tip: "It grows with the number of requests decoding together: total throughput rises while each request slows.",
    },
    pitfalls:
      "Older vLLM releases expose it as time_per_output_token; the worker reads either name, and the row says which histograms it found.",
    links: [VLLM_DESIGN, VLLM_METRICS],
  },
  {
    id: "ft:per-output-token",
    title: "Time per output token",
    purpose:
      "A request's decoding time over the tokens it wrote: one observation per request, not per token. It is the request-level average of the inter-token latency.",
    formula: "\\text{TPOT} = \\frac{t_{\\text{last token}} - t_{\\text{first token}}}{\\text{output tokens} - 1}",
    links: [VLLM_DESIGN],
  },
  {
    id: "ft:e2e",
    title: "End-to-end latency",
    purpose:
      "Seconds from a request's arrival at the server to its last token: queue, prefill and decode together. The server's view of a whole request.",
    formula: "\\text{e2e} = \\text{queue} + \\text{prefill} + \\text{decode}",
    interpretation: {
      tip: "The three parts are histograms of their own: the largest one says where a request's time goes.",
    },
    links: [VLLM_DESIGN, VLLM_METRICS],
  },
  {
    id: "ft:queue",
    title: "Queue time",
    purpose:
      "Seconds a request waited before the server started on it. With more requests in flight than the server decodes together, the rest wait here.",
    interpretation: {
      bad: "Queue time that dominates end-to-end latency: lower nemo.sequences_per_request or add workers.",
    },
    links: [VLLM_DESIGN],
  },
  {
    id: "ft:quantile",
    title: "Quantiles from a histogram",
    purpose:
      "The server keeps counts per latency bucket, not each request's time, so a quantile is read back by finding its bucket and interpolating linearly inside it. p50, p95 and p99 are as fine as the buckets are.",
    formula: "q = l + (u - l)\\,\\frac{\\varphi N - c_{l}}{c_{u} - c_{l}}",
    interpretation: {
      tip: "A quantile shown with a ≥ fell in the last, unbounded bucket: the figure is that bucket's lower edge, a floor. One shown with a ≤ fell in the lowest bucket: all the server says is that it is at most that bound. Between the two, the bucket it was read in is written under it.",
    },
    pitfalls:
      "Two rows' buckets add; two rows' quantiles do not. Every quantile here is computed after adding the buckets of the rows it covers.",
    diagram: "finetuning:quantile",
    links: [QUANTILE, VLLM_METRICS],
  },
  {
    id: "ft:kv-cache",
    title: "KV cache usage",
    purpose:
      "The share of the server's key-value cache in use, at its highest among the readings. The cache holds the attention state of every token of every request being decoded.",
    interpretation: {
      bad: "Near 100 % with preemptions above zero: the server paused requests to make room and decoded them again.",
    },
    pitfalls: "A peak among readings fifteen seconds apart can miss a shorter spike.",
    links: [PAGED, VLLM_METRICS],
  },
  {
    id: "ft:gpu",
    title: "GPU utilisation and memory",
    purpose:
      "The card's utilisation and memory in use at their highest among the readings, from nvidia-smi on the worker. They are the worker's, during generation.",
    interpretation: {
      good: "Utilisation near 100 % while requests are in flight: the server is the bottleneck, as it should be.",
      bad: "Low utilisation with requests waiting: the workers are not feeding the server fast enough.",
    },
    pitfalls:
      "Dataflow's own GPU series and a job's exact GPU hours live in Cloud Monitoring, which this page does not read. A machine without nvidia-smi shows no figure.",
    links: [NVIDIA_SMI, DATAFLOW_GPU, ADR_TELEMETRY],
  },
  {
    id: "ft:job",
    title: "Job",
    purpose:
      "One Dataflow job of a launch, or the launch itself where there is no job id (a run outside Dataflow). Its page adds up every table's serving rows and puts its fits beside them.",
    interpretation: {
      tip: "A launch of many tables runs as several batch jobs; each has its own page, and they share the launch's run id.",
    },
    links: [ADR_TELEMETRY],
  },
]);
