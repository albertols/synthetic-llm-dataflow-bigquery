/**
 * The generator settings behind what this tab shows, by knob id (`@contracts/generated/knobs`), for
 * the links to CONFIG. `test/lib.test.ts` holds every id to one the knob catalogue has.
 */
export interface RelatedKnob {
  id: string;
  /** The config key, as a launch's file writes it. */
  key: string;
  /** What changing it does here, in a few words. */
  note: string;
}

/** They shape the fit, so they are part of the adapter's key: another value fits the table again. */
export const FIT_KNOBS: readonly RelatedKnob[] = [
  { id: "fit_seconds_cap", key: "nemo.fit_seconds_cap", note: "the cap that can end a fit early" },
  { id: "fit_records", key: "nemo.fit_records", note: "how many records a fit is given" },
  { id: "records_per_example", key: "nemo.records_per_example", note: "records packed in one training example" },
  { id: "lora_rank", key: "nemo.lora_rank", note: "the adapter's rank" },
  { id: "gpu", key: "serving.gpu", note: "the GPU profile, and with it the fit's precision" },
  { id: "vllm_max_model_len", key: "serving.vllm_max_model_len", note: "the context the fit trains inside" },
];

/** They shape sampling and serving only: the adapter's key does not move. */
export const SERVING_KNOBS: readonly RelatedKnob[] = [
  { id: "record_guide", key: "nemo.record_guide", note: "hold each record to the table's schema" },
  { id: "row_temperature", key: "nemo.row_temperature", note: "the sampling temperature of a record" },
  { id: "sequences_per_request", key: "nemo.sequences_per_request", note: "completions in flight at once" },
  {
    id: "telemetry_sample_seconds",
    key: "serving.telemetry_sample_seconds",
    note: "how often the server and the GPU are read",
  },
];
