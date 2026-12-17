# `b5_nemo_safe_synthesizer` on the local stack: what a fine-tuned row model lands

**Status:** EVIDENCE (2026-12-11 and 12), the local campaign. Every number is a reading on the Apple Silicon local stack ([ADR 0047](../adr/0047-local-macos-inference-and-emulators.md)): NeMo Safe Synthesizer fine-tuning on Metal, vllm-metal serving, BigQuery and GCS emulators. **Nothing here is a reading on CUDA or on Dataflow**, and none can be turned into one: a fit on this machine is a fraction of the one NVIDIA's recipe gives on its own hardware.
**Decision record:** [ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) (what the engine is, the fit stage, what is open).
**Reads beside:** [`2026-12-08-engines-compared.md`](2026-12-08-engines-compared.md), whose stored sweeps of the other engines are the comparison here, on its protocol and with its evaluator.
**Regenerate:** `uv run --no-sync python3 scripts/doc/make_b5_nemo_figures.py` (figures), `--doc` (the tables below). Every number is typed once, in that script's `MEASURED` block.

```mermaid
flowchart LR
  classDef beam  fill:#eb6834,color:#fff,stroke:#b44f26
  classDef gpu   fill:#7a3fd1,color:#fff,stroke:#5a2f9d
  classDef store fill:#2a78d6,color:#fff,stroke:#1d5599
  classDef cpu   fill:#1baf7a,color:#fff,stroke:#127a55
  classDef data  fill:#6b7280,color:#fff,stroke:#4b5563

  S[("🗄️ source table<br/>emulator")]:::store --> F["🔀 FitAdapterDoFn<br/>one a table"]:::beam
  F --> N["🧠 NeMo fit<br/>Metal, capped"]:::gpu
  N --> A[("📄 adapter<br/>+ manifest")]:::store
  A --> V["🧠 vllm-metal<br/>base + adapters"]:::gpu
  K["⚙️ b2_library<br/>keys, fan-out"]:::cpu --> E["⚙️ b5 engine<br/>parse, check, refuse"]:::cpu
  V <--> E
  E --> L[("🗄️ landing tables")]:::store
  L --> Q["⚙️ sdfb-eval<br/>offline"]:::cpu
  Q --> R["📄 scoreboard"]:::data
```

What each launch below is: the unchanged launcher on `FnApiRunner`, a real fit in the DAG's fit stage, the production model client over a local server started with the fitted adapters, rows landed in the emulator, and the evaluator scoring them against the source.

## 1. Which tables land

![b5-nemo-tables](assets/b5-nemo-tables.png)

**Claim: with every fit capped at fifteen minutes on this machine, the tables of 7 to 19 columns land every row asked; the tables of 67 and 94 columns land none as the model writes them, and every row asked when each completion is held to the record's schema.** One launch a table or relational model, `nemo.fit_seconds_cap: 900`. The clock stops every fit here long before a pass over its examples (`fit_stopped_by=seconds` on all of them): a narrow table gets tens of optimizer steps, a wide one, whose record is over a thousand tokens, a dozen. The figure shows each table's launch on the engine as it is after the campaign's fixes (§8); the table below lists every launch, the first ones included.

<!-- launches:begin -->
| table | launch | base model | columns the model writes | optimizer steps | fit | loss | record guide | lines written | accepted | rows landed of asked |
|---|---|---|---:|---:|---:|---|---|---:|---:|---:|
| `payments.transactions` | `b5-smoke-2 (run_local.py)` | TinyLlama 1.1B | 11 | 11 | 248 s | 0.90 → 0.70 | `off` | 607 | 385 (63 %) | 300 of 300 |
| `payments.transactions` | `b5-smoke-3 (run_local.py)` | TinyLlama 1.1B | 11 | found | — | — | `off` | 492 | 308 (63 %) | 300 of 300 |
| `payments.transactions` | `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | TinyLlama 1.1B | 10 | 50 | 914 s | 0.90 → 0.53 | `off` | 5,035 | 4,832 (96 %) | 4,655 of 4,655 |
| `payments.transactions` | `20261212T042436Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` | TinyLlama 1.1B | 10 | 50 (found) | 914 s | 0.90 → 0.53 | `off` | 34,188 | 33,256 (97 %) | 32,328 of 32,328 |
| `payments.transactions` | `20261212T053937Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` | TinyLlama 1.1B | 10 | 50 (found) | 914 s | 0.90 → 0.53 | `off` | 24,436 | 23,692 (97 %) | 22,842 of 22,842 |
| `payments.transactions` | `20261212T063045Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` | TinyLlama 1.1B | 10 | 50 (found) | 914 s | 0.90 → 0.53 | `off` | 30,168 | 29,341 (97 %) | 28,380 of 28,380 |
| `payments.transactions` | `b5-cap120-final (run_local.py)` | TinyLlama 1.1B | 12 | 6 (found) | 144 s | 0.85 → 0.76 | `off` | 1,120 | 0 (0 %) | 0 of 300 |
| `payments.transactions` | `b5-cap240-final (run_local.py)` | TinyLlama 1.1B | 12 | 11 | 262 s | 0.85 → 0.66 | `off` | 694 | 300 (43 %) | 300 of 300 |
| `payments.transactions` | `b5-cap600-final (run_local.py)` | TinyLlama 1.1B | 12 | 26 (found) | 614 s | 0.85 → 0.60 | `off` | 345 | 312 (90 %) | 300 of 300 |
| `payments.transactions` | `b5-cap900-final (run_local.py)` | TinyLlama 1.1B | 12 | 39 (found) | 922 s | 0.85 → 0.60 | `off` | 325 | 310 (95 %) | 300 of 300 |
| `nyc_taxi.trips` | `20261211T161640Z-trips-b5_nemo_safe_synthesizer-b5-tiny` | TinyLlama 1.1B | 19 | 26 | 928 s | 0.43 → 0.27 | `off` | 3,749 | 77 (2 %) | 77 of 1,024 |
| `nyc_taxi.trips` | `20261211T165838Z-trips-b5_nemo_safe_synthesizer-b5-tiny` | TinyLlama 1.1B | 19 | 26 (found) | 928 s | 0.43 → 0.27 | `off` | 2,128 | 2,033 (96 %) | 2,000 of 2,000 |
| `nyc_taxi.trips` | `20261211T221413Z-trips-b5_nemo_safe_synthesizer-b5-tiny-5000` | TinyLlama 1.1B | 19 | 26 (found) | 928 s | 0.43 → 0.27 | `off` | 5,401 | 5,114 (95 %) | 5,000 of 5,000 |
| `accidents_es.accidents` | `20261211T170852Z-people-b5_nemo_safe_synthesizer-b5-tiny` | TinyLlama 1.1B | 10 | 39 | 905 s | 0.87 → 0.46 | `off` | 348 | 173 (50 %) | 173 of 300 |
| `accidents_es.people` | `20261211T170852Z-people-b5_nemo_safe_synthesizer-b5-tiny` | TinyLlama 1.1B | 8 | 83 | 911 s | 0.45 → 0.10 | `off` | 444 | 424 (95 %) | 415 of 415 |
| `accidents_es.accidents` | `20261211T213825Z-people-b5_nemo_safe_synthesizer-b5-tiny-2` | TinyLlama 1.1B | 10 | 39 (found) | 905 s | 0.87 → 0.46 | `off` | 3,284 | 2,549 (78 %) | 2,500 of 2,500 |
| `accidents_es.people` | `20261211T213825Z-people-b5_nemo_safe_synthesizer-b5-tiny-2` | TinyLlama 1.1B | 9 | 70 | 909 s | 0.42 → 0.08 | `off` | 6,194 | 6,032 (97 %) | 5,927 of 5,927 |
| `housing_es.certificates` | `20261211T192041Z-certificates-b5_nemo_safe_synthesizer-b5-smol` | SmolLM3 3B | 67 | 16 | 953 s | 0.89 → 0.63 | `off` | 1,873 | 0 (0 %) | 0 of 150 |
| `thelook_ecommerce.users` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | TinyLlama 1.1B | 14 | 33 (found) | 926 s | 1.03 → 0.79 | `off` | 229 | 201 (88 %) | 200 of 200 |
| `thelook_ecommerce.orders` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | TinyLlama 1.1B | 7 | 66 (found) | 913 s | 0.46 → 0.28 | `off` | 268 | 266 (99 %) | 265 of 265 |
| `thelook_ecommerce.products` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | TinyLlama 1.1B | 7 | 61 (found) | 910 s | 1.97 → 1.56 | `off` | 5,572 | 3,307 (59 %) | 3,203 of 3,203 |
| `thelook_ecommerce.order_items` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | TinyLlama 1.1B | 7 | 51 (found) | 905 s | 0.65 → 0.46 | `off` | 519 | 492 (95 %) | 380 of 380 |
| `thelook_text.catalog` | `20261212T011250Z-catalog-b5_nemo_safe_synthesizer-b5-text-model` | SmolLM3 3B | 9 | 46 | 909 s | 2.59 → 2.16 | `off` | 321 | 302 (94 %) | 300 of 300 |
| `thelook_text.catalog` | `20261212T013100Z-catalog-b5_nemo_safe_synthesizer-b5-text-pool` | SmolLM3 3B | 6 | 103 | 908 s | 1.64 → 0.96 | `off` | 451 | 419 (93 %) | 300 of 300 |
| `housing_es.certificates` | `20261212T003503Z-certificates-b5_nemo_safe_synthesizer-b5-smol-2` | SmolLM3 3B | 67 | 16 (found) | 953 s | 0.89 → 0.63 | `off` | 250 | 0 (0 %) | 0 of 40 |
| `mortgages.applications` | `20261212T004709Z-applications-b5_nemo_safe_synthesizer-b5-smol-2` | SmolLM3 3B | 94 | 13 (found) | 950 s | 0.61 → 0.44 | `off` | 300 | 1 (0 %) | 1 of 40 |
| `housing_es.certificates` | `20261211T232352Z-certificates-b5_nemo_safe_synthesizer-b5-smol-guided` | SmolLM3 3B | 67 | 16 (found) | 953 s | 0.89 → 0.63 | `schema` | 600 | 4 (1 %) | 4 of 150 |
| `housing_es.certificates` | `20261211T235833Z-certificates-b5_nemo_safe_synthesizer-b5-smol-guided` | SmolLM3 3B | 67 | 16 (found) | 953 s | 0.89 → 0.63 | `schema` | 153 | 151 (99 %) | 150 of 150 |
| `mortgages.applications` | `20261212T000609Z-applications-b5_nemo_safe_synthesizer-b5-smol-guided` | SmolLM3 3B | 94 | 13 | 950 s | 0.61 → 0.44 | `schema` | 265 | 153 (58 %) | 150 of 150 |
| `mortgages.applications` | `20261211T183016Z-applications-b5_nemo_safe_synthesizer-b5-smol` | SmolLM3 3B | 92 | 13 | 916 s | 0.63 → 0.45 | `off` | 2,405 | 1 (0 %) | 1 of 150 |
<!-- launches:end -->

The first launches read a line as one record, so their counts are of lines; the launches after §8's fix count every record and every stretch that is not one. What is refused, by reason (`nemo_sampled`):

<!-- refusals:begin -->
| table | launch | lines refused | most frequent reasons |
|---|---|---:|---|
| `payments.transactions` | `b5-smoke-2 (run_local.py)` | 222 | `unknown_column` 64, `invalid_json` 44, `missing_column` 36, `truncated` 24, `range:user_id` 22, others 32 |
| `payments.transactions` | `b5-smoke-3 (run_local.py)` | 184 | `invalid_json` 73, `range:user_id` 32, `domain:channel` 22, `truncated` 19, `unknown_column` 14, others 24 |
| `payments.transactions` | `20261211T154908Z-transactions-b5_nemo_safe_synthesizer-b5-tiny` | 203 | `invalid_json` 109, `missing_column` 42, `range:amount` 16, `unknown_column` 16, `type:merchant_state` 10, others 10 |
| `payments.transactions` | `20261212T042436Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` | 932 | `invalid_json` 270, `missing_column` 212, `unknown_column` 123, `range:amount` 119, `type:merchant_state` 79, others 129 |
| `payments.transactions` | `20261212T053937Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` | 744 | `invalid_json` 292, `missing_column` 116, `range:amount` 106, `unknown_column` 92, `type:merchant_state` 45, others 93 |
| `payments.transactions` | `20261212T063045Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` | 827 | `invalid_json` 243, `missing_column` 211, `unknown_column` 121, `range:amount` 105, `type:merchant_state` 52, others 95 |
| `payments.transactions` | `b5-cap120-final (run_local.py)` | 1,120 | `invalid_json` 977, `type:user_id` 49, `truncated` 27, `not_object` 26, `type:card_id` 24, others 17 |
| `payments.transactions` | `b5-cap240-final (run_local.py)` | 394 | `invalid_json` 149, `unknown_column` 79, `missing_column` 50, `range:user_id` 34, `domain:merchant_state` 33, others 49 |
| `payments.transactions` | `b5-cap600-final (run_local.py)` | 33 | `domain:channel` 9, `domain:merchant_state` 8, `domain:errors` 6, `range:user_id` 6, `record_model` 2, others 2 |
| `payments.transactions` | `b5-cap900-final (run_local.py)` | 15 | `domain:merchant_state` 6, `unknown_column` 3, `missing_column` 2, `record_model` 1, `range:user_id` 1, others 2 |
| `nyc_taxi.trips` | `20261211T161640Z-trips-b5_nemo_safe_synthesizer-b5-tiny` | 3,672 | `type:passenger_count` 3,581, `unknown_column` 40, `type:vendor_id` 17, `invalid_json` 9, `domain:vendor_id` 8, others 17 |
| `nyc_taxi.trips` | `20261211T165838Z-trips-b5_nemo_safe_synthesizer-b5-tiny` | 95 | `type:vendor_id` 19, `unknown_column` 17, `record_model` 17, `domain:vendor_id` 11, `domain:rate_code` 4, others 27 |
| `nyc_taxi.trips` | `20261211T221413Z-trips-b5_nemo_safe_synthesizer-b5-tiny-5000` | 287 | `type:vendor_id` 60, `unknown_column` 39, `record_model` 36, `domain:rate_code` 22, `domain:vendor_id` 18, others 112 |
| `accidents_es.accidents` | `20261211T170852Z-people-b5_nemo_safe_synthesizer-b5-tiny` | 175 | `invalid_json` 85, `truncated` 52, `range:coordenada_x_utm` 19, `domain:distrito` 5, `domain:tipo_accidente` 5, others 9 |
| `accidents_es.people` | `20261211T170852Z-people-b5_nemo_safe_synthesizer-b5-tiny` | 20 | `invalid_json` 10, `domain:tipo_persona` 3, `domain:rango_edad` 2, `domain:tipo_vehiculo` 1, `unknown_column` 1, others 3 |
| `accidents_es.accidents` | `20261211T213825Z-people-b5_nemo_safe_synthesizer-b5-tiny-2` | 735 | `range:coordenada_x_utm` 322, `truncated` 166, `domain:tipo_accidente` 49, `missing_column` 42, `range:coordenada_y_utm` 41, others 115 |
| `accidents_es.people` | `20261211T213825Z-people-b5_nemo_safe_synthesizer-b5-tiny-2` | 162 | `domain:tipo_vehiculo` 67, `domain:tipo_persona` 29, `domain:lesividad` 19, `domain:rango_edad` 13, `domain:cod_lesividad` 11, others 23 |
| `housing_es.certificates` | `20261211T192041Z-certificates-b5_nemo_safe_synthesizer-b5-smol` | 1,873 | `invalid_json` 1,131, `domain:comarca` 208, `domain:zona_climatica` 102, `unknown_column` 77, `domain:nom_provincia` 65, others 290 |
| `thelook_ecommerce.users` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | 28 | `type:postal_code` 9, `range:age` 7, `invalid_json` 6, `domain:country` 4, `range:latitude` 1, others 1 |
| `thelook_ecommerce.orders` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | 2 | `record_model` 2 |
| `thelook_ecommerce.products` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | 2,265 | `invalid_json` 1,163, `unknown_column` 707, `missing_column` 189, `duplicate_column` 86, `truncated` 56, others 64 |
| `thelook_ecommerce.order_items` | `20261212T010029Z-order_items-b5_nemo_safe_synthesizer-b5-tiny-2` | 27 | `truncated` 10, `range:inventory_item_id` 7, `invalid_json` 4, `domain:status` 2, `record_model` 2, others 2 |
| `thelook_text.catalog` | `20261212T011250Z-catalog-b5_nemo_safe_synthesizer-b5-text-model` | 19 | `invalid_json` 10, `domain:category` 4, `range:id` 4, `domain:department` 1 |
| `thelook_text.catalog` | `20261212T013100Z-catalog-b5_nemo_safe_synthesizer-b5-text-pool` | 32 | `truncated` 30, `domain:category` 2 |
| `housing_es.certificates` | `20261212T003503Z-certificates-b5_nemo_safe_synthesizer-b5-smol-2` | 250 | `domain:comarca` 63, `invalid_json` 58, `domain:zona_climatica` 27, `unknown_column` 22, `domain:codi_provincia` 22, others 58 |
| `mortgages.applications` | `20261212T004709Z-applications-b5_nemo_safe_synthesizer-b5-smol-2` | 299 | `invalid_json` 158, `domain:derived_msa_md` 30, `missing_column` 29, `unknown_column` 29, `truncated` 22, others 31 |
| `housing_es.certificates` | `20261211T232352Z-certificates-b5_nemo_safe_synthesizer-b5-smol-guided` | 596 | `range:valor_aillaments_cte` 478, `range:valor_finestres_cte` 84, `range:valor_aillaments` 16, `range:any_construccio` 7, `range:metres_cadastre` 4, others 7 |
| `housing_es.certificates` | `20261211T235833Z-certificates-b5_nemo_safe_synthesizer-b5-smol-guided` | 2 | `record_model` 2 |
| `mortgages.applications` | `20261212T000609Z-applications-b5_nemo_safe_synthesizer-b5-smol-guided` | 112 | `range:loan_amount` 46, `range:total_loan_costs` 35, `range:discount_points` 12, `truncated` 11, `range:property_value` 3, others 5 |
| `mortgages.applications` | `20261211T183016Z-applications-b5_nemo_safe_synthesizer-b5-smol` | 2,404 | `invalid_json` 1,879, `missing_column` 168, `domain:derived_msa_md` 104, `truncated` 79, `unknown_column` 64, others 110 |
<!-- refusals:end -->

- **The narrow tables.** Eight tables of 7 to 19 columns land every row asked, most with nineteen records accepted in twenty. The reasons name what is left: a few stretches that are not the table's JSON, and values outside what the reference sample holds (`range:<column>`, `domain:<column>`), which the engine refuses by design, as `b2_library` never writes one.
- **`products`: the one that works hardest.** Its column of product names is free text the model writes, its loss was still falling when the clock stopped the fit, and four records in ten are refused, most for not being the table's JSON or for naming other columns. Refused records are drawn again, so its 3,203 rows land all the same, at 1.7 records written a row.
- **`accidents`.** Its records are twice as long as `people`'s, so the same fifteen minutes were half as many steps: three lines in four are accepted, and most of what is refused is a coordinate outside the sample's range or the cut end of a completion. Its first launch landed 173 rows of 300, for a reason that was the engine's and not the model's (§8).
- **The wide tables.** Nothing lands unguided; held to the record's schema (`record guide: schema` in the table), every row asked lands, on the same adapters. What they write either way, and what the guided rows are worth, is §5.

## 2. The one table measured against the other engines

![b5-nemo-realism](assets/b5-nemo-realism.png)

**Claim: on the card payments, the fine-tuned row model's rows are the hardest to tell from the source, and they are the only ones that keep a zip code with its city.** The other engines sample each column from its own distribution (`b2_library`) or couple columns through one copula or one denoiser (`b1_rag`, `b3_diffusion`). A row model writes the row left to right, so a value it writes has read the values before it: that is what the rule readings count, and what the classifier of `table.detection_auc` no longer finds.

<!-- readings:begin -->
| engine | runs | cards asked | detection AUC | pMSE ratio | source rows with a neighbour | pair trend | breaks zip → state | breaks zip → city | closer to the sample than to held-out rows |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `b1_rag` | 5 | 60 | 0.999 | 152.4 | 4.4 % | 0.677 | not read | not read | 0.511 |
| `b2_library` | 5 | 60 | 0.908 | 552.0 | 0.1 % | 0.970 | 100.0 % | 100.0 % | 0.494 |
| `b3_diffusion` | 5 | 60 | 0.999 | 162.3 | 4.6 % | 0.693 | 95.7 % | 100.0 % | 0.509 |
| `b5_nemo_safe_synthesizer` | 3 | 60 | 0.760 | 52.7 | 19.4 % | 0.939 | 0.1 % | 2.1 % | 0.512 |
<!-- readings:end -->

How to read the row for b5, and what it does not say:

- **Three seeds at the other engines' size.** b5's row is the mean of three seeds at 60 cards, theirs of five. Every seed found one adapter, fitted once for fifteen minutes and stopped by the clock after fifty optimizer steps, and landed every row asked (§3). As for the other engines, b5's spread between seeds is in the third decimal on detection AUC and coverage, so the gaps above are not noise.
- **Keys are not the model's.** `card_id` and `user_id` reach every transaction from its card, by `b2_library`'s code, as for the other engines. The readings above are about the ten columns the model writes.
- **The model invents merchants.** It writes more distinct `merchant_id` values than the source holds, so the rule that a merchant has one category breaks in most rows. Identifier-like columns are what a row model has least reason to get right, and they are candidates for `b2_library`'s side of the row.
- **No copy was found.** No landed row equals a source row, and landed rows are as close to held-out source rows as to the rows the adapter was fitted on. That is one table and one adapter trained briefly: the copy readings matter more as fits get longer.

### More tables beside the other engines' stored sweeps

<!-- beside:begin -->
| table | asked | engine | runs | detection AUC | pMSE ratio | pair trend | source rows with a neighbour | synthetic rows near the source | NULL-pattern distance to the source | most broken rule | rows next to a source row | closer to the sample than to held-out rows |
|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `accidents_es.people` | 2,500 accidents | `b2_library` | 5 | 0.776 | 1.0 | 0.888 | 94.3 % | 75.9 % | 0.7 % | 0.0 % | 27.7 % | 0.503 |
| `accidents_es.people` | 2,500 accidents | `b3_diffusion` | 5 | 0.678 | 1.7 | 0.922 | 97.7 % | 80.4 % | 1.7 % | 3.8 % | 21.9 % | 0.507 |
| `accidents_es.people` | 2,500 accidents | `b4_great` | 5 | 0.600 | 203.8 | 0.891 | 10.5 % | 2.7 % | 99.7 % | 6.6 % | 63.8 % | 0.448 |
| `accidents_es.people` | 2,500 accidents | `b5_nemo_safe_synthesizer` | 1 | 0.738 | 32.8 | 0.874 | 93.6 % | 97.3 % | 20.4 % | 0.2 % | 11.8 % | 0.501 |
| `nyc_taxi.trips` | 5,000 rows | `b1_rag` | 5 | 0.907 | 1.1 | 0.910 | 80.8 % | 52.3 % | 0.3 % | 1.3 % | 0.0 % | 0.507 |
| `nyc_taxi.trips` | 5,000 rows | `b2_library` | 5 | 1.000 | 65.5 | 0.828 | 3.3 % | 1.7 % | 0.1 % | 41.2 % | 0.0 % | 0.495 |
| `nyc_taxi.trips` | 5,000 rows | `b5_nemo_safe_synthesizer` | 1 | 0.960 | 30.8 | 0.811 | 50.6 % | 28.5 % | 2.3 % | 0.4 % | 0.0 % | 0.496 |
| `housing_es.certificates` | 5,000 rows | `b1_rag` | 3 | 0.998 | 16.8 | 0.887 | 5.3 % | 1.4 % | not read | 87.4 % | 0.0 % | 0.505 |
| `housing_es.certificates` | 5,000 rows | `b2_library` | 5 | 0.999 | 32.4 | 0.890 | 9.7 % | 2.7 % | not read | 100.0 % | 0.0 % | 0.503 |
| `housing_es.certificates` | 5,000 rows | `b3_diffusion` | 5 | 0.999 | 19.4 | 0.923 | 27.5 % | 10.1 % | not read | 100.0 % | 0.0 % | 0.509 |
| `housing_es.certificates` | 150 rows, guided | `b5_nemo_safe_synthesizer` | 1 | 0.996 | 1.3 | 0.674 | 3.3 % | 1.7 % | not read | 98.7 % | 0.0 % | 0.537 |
| `mortgages.applications` | 5,000 rows | `b2_library` | 5 | 0.996 | 24.8 | 0.917 | 4.8 % | 1.3 % | not read | 82.0 % | 0.0 % | 0.496 |
| `mortgages.applications` | 5,000 rows | `b3_diffusion` | 5 | 0.992 | 20.2 | 0.920 | 44.4 % | 19.1 % | not read | 100.0 % | 0.0 % | 0.506 |
| `mortgages.applications` | 150 rows, guided | `b5_nemo_safe_synthesizer` | 1 | 1.000 | 1.2 | 0.718 | 0.0 % | 0.0 % | not read | 100.0 % | 0.0 % | 0.533 |
<!-- beside:end -->

**Claim: the row model breaks the rules a source row obeys least of any engine that learns them from data, and where it stands on the table-wide readings follows how far fifteen minutes took its adapter.** On the taxi trips the most broken rule of six (a pickup before its drop-off, a fare no larger than the total, columns that are NULL together) is broken in four rows in a thousand, against one in a hundred for `b1_rag` and four in ten for `b2_library`. On the table-wide readings `b1_rag`'s coupled rows are closer to the source there than b5's, whose adapter took 26 optimizer steps; on `people`, 70 steps on short records, b5 sits between `b2_library` and `b3_diffusion`, with more of its rows near the source than either and a NULL pattern further from it: it writes NULL in two columns about half as often as the source does.

The wide tables' rows are read in §5. Each b5 row above is one run. The other engines' spread between seeds is in the third decimal on these readings, so the differences in the first decimal are not noise; the ones in the second may be.

## 3. Keys, in a relational launch

**Claim: no relational launch landed a duplicate key or a child without its parent, including the one whose parent table came out short.** Keys are `b2_library`'s and the shared helpers', not the model's ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) D6): a child's rows are generated from the keys its parent landed. Counted on the landed rows of each run's fixture:

<!-- keys:begin -->
| edge | parents landed | children landed | rows sharing a primary key | children without their parent | children a parent that has one | in the source |
|---|---:|---:|---:|---:|---:|---:|
| cards → transactions | 12 | 4,655 | 0 | 0 | 387.90 | 438.17 |
| cards → transactions | 60 | 32,328 | 0 | 0 | 538.80 | 438.17 |
| cards → transactions | 60 | 22,842 | 0 | 0 | 380.70 | 438.17 |
| cards → transactions | 60 | 28,380 | 0 | 0 | 473.00 | 438.17 |
| accidents → people | 173 | 412 | 0 | 0 | 2.38 | 2.35 |
| accidents → people | 2,500 | 5,894 | 0 | 0 | 2.36 | 2.35 |
| distribution_centers → products | 10 | 3,203 | 0 | 0 | 320.30 | 341.00 |
| users → orders | 200 | 265 | 0 | 0 | 1.64 | 1.57 |
| orders → order_items | 265 | 380 | 0 | 0 | 1.43 | 1.43 |
| users → order_items | 200 | 380 | 0 | 0 | 2.35 | not measured |
| products → order_items | 3,203 | 380 | 0 | 0 | 1.06 | not measured |
<!-- keys:end -->

The fan-out follows the source's, since the same code draws it for every engine.

## 4. What a longer fit buys

![b5-nemo-fit-length](assets/b5-nemo-fit-length.png)

**Claim: on one narrow table, two minutes of fit give no line the engine accepts, four minutes give four in ten, ten minutes nine in ten, and the gain flattens after that.** One table (the card payments alone, twelve columns), one base model, one reference sample; `nemo.fit_seconds_cap` is the only setting that moves, and each adapter is stored under its own key. The four rows are in §1's table (`b5-cap…-final`).

- **Below a handful of steps there is no format.** After six optimizer steps most of what a completion holds is not JSON, and no record has every value of its column's kind. Every row of that launch came out short, which is the engine saying so and not padding.
- **The format arrives first, the values after.** At eleven steps what is refused is mostly `invalid_json` and wrong columns; at twenty-six it is a category or a number outside the sample.
- **A refused line is drawn again, so a short fit still lands every row**, at a price: the four-minute adapter needed more than two lines a row landed, the fifteen-minute one barely more than one.

The steps, not the minutes, are what carries over to another machine: `nemo_fit_done` logs both.

## 5. The wide tables

**Claim: a wide table's adapter, after fifteen minutes of fit on this machine, has learnt the record's form and not its values; held to the record's schema, the same adapter lands every row asked, and the rows it lands are only as good as those few steps.**

What the adapters write, unguided. A scratch probe asked the server for sixteen completions of each, as the engine does, and counted structure only:

<!-- probes:begin -->
| table | columns | optimizer steps | `nemo.record_guide` | requests | seconds | records with every column | of those, every category one its column has | categories one their column has |
|---|---:|---:|---|---:|---:|---:|---:|---:|
| `housing_es.certificates` | 67 | 16 | `off` | 16 | 150 | 29 | 0 | 418 of 739 (57 %) |
| `housing_es.certificates` | 67 | 16 | `schema` | 16 | 60 | 15 | 14 | 398 of 399 (100 %) |
| `mortgages.applications` | 92 | 13 | `off` | 16 | 174 | 8 | 0 | 237 of 439 (54 %) |
<!-- probes:end -->

- **The form is there.** Most lines are a JSON object with every one of the table's columns: what the spike saw (§9).
- **The values are not.** In a complete record, about one low-cardinality value in two is not a value of its column: a five-digit code that is no code of the table, a label that is nearly one. A record of 67 columns has dozens of chances to hold one, and the engine refuses it at the first. That is what §1's `domain:<column>` counts are, and why no row landed.
- **One completion in sixteen wanders.** On `applications`, one unguided completion wrote a record one key a line for 277 lines.

With `nemo.record_guide: schema` ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) D13) the server holds each completion to one record of the table's schema, built from the engine's own checks: every column once, a category of the sample, a number inside the sample's range. The guided launches are in §1's table: both tables land the 150 rows asked. On `certificates` nearly every record is accepted. On `applications` four in ten are still refused, nearly all for a decimal (a NUMERIC column) outside the sample's range: a decimal travels as text, to keep its digits, and a schema cannot bound a number written as text.

What a guided row is worth, beside the other engines' stored sweeps on the same tables (the last rows of §2's table): a classifier tells b5's guided rows from the source as surely as it tells theirs, and the rules a source row obeys (a county's code and its name, a municipality and its county) are broken in nearly every one. The guide makes each value a possible one; which values belong together is what the fit teaches, and a dozen steps taught little. Every engine here is far from a wide table's source; b5's distance is the one a longer fit is expected to close, and that has not been run.

## 6. Who writes the free text

**Claim: on a product catalogue, rows whose text the model wrote with the rest of the row are far harder to tell from the source than rows whose text came from the pool path, and no product name in them is a source name.** `nemo.text_columns` ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) D11) at its two settings on `thelook_text.catalog` (a name, a brand and an SKU among nine columns), one launch each, 300 rows, fifteen minutes of fit each:

<!-- text:begin -->
| `nemo.text_columns` | columns the model writes | optimizer steps | detection AUC | pMSE ratio | pair trend | source rows with a neighbour | copies of a source value (name / brand / sku) | values the source has not (name / brand / sku) | values of the source's shape (name / brand / sku) |
|---|---:|---:|---:|---:|---:|---:|---|---|---|
| `model` | 9 | 46 | 0.649 | 2.6 | 0.845 | 87.3 % | 0.0 % / 1.7 % / 0.0 % | 100.0 % / 65.9 % / 100.0 % | 2.3 % / 85.3 % / 0.0 % |
| `pool` | 6 | 103 | 0.980 | 9.9 | 0.933 | 94.0 % | 0.0 % / 0.0 % / 0.0 % | 100.0 % / 100.0 % / 100.0 % | 100.0 % / 100.0 % / 9.0 % |
<!-- text:end -->

- **`model`.** The name, the brand and the SKU are written with the category and the price they belong to, and a classifier separates the rows from the source only weakly (detection AUC, where 0.5 is chance). No name and no SKU is a value of the source. A third of the brands are brands the source has, which a brand, being a vocabulary, may be; one in sixty counts as a copy. What the model has not learnt in 46 optimizer steps is form: almost no name or SKU has the shape of a source one.
- **`pool`.** Three columns fewer for the model, so the same fifteen minutes were twice the steps, and the readings that do not involve the text (pair trend, neighbours) are better. The text has the source's shape by construction and none of its values, and the classifier separates nearly every row: the text no longer answers to the row it sits in.

The default stays `model` on this reading: the copy readings D11 waited for find nothing copied but brand names. It is one table, one run a setting, on a short fit; a long fit is when a model starts returning what it has seen, and the readings should be taken again there.

## 7. What a launch costs

![b5-nemo-launch](assets/b5-nemo-launch.png)

**Claim: a cold launch is mostly the fit; a launch that finds its adapter is generation only.** The adapter is stored under the hash of what decides it (the reference digest, the columns the model writes, the base model, the served context, the `nemo` keys), so the same launch again trains nothing. A seed is not part of that key: runs that differ only by seed sample one adapter.

A relational launch pays one capped fit a table before its first row, one after another on this machine, and then lands a narrow table at several rows a second.

## 8. What the campaign changed in the engine

![b5-nemo-fixes](assets/b5-nemo-fixes.png)

**Claim: five defects that no unit test had, each found by a launch on real data, took three tables from landing almost nothing to landing every row asked, a fourth from losing whole batches to the DLQ to losing none, and brought a fifth's NULL pattern most of the way to its source's.** Three were in how a completion is read and one in what the guide says, so the adapter already fitted was sampled again; one was in which columns the model writes, so that table was fitted again.

<!-- fixes:begin -->
| table | the fix | before | after |
|---|---|---|---|
| `nyc_taxi.trips` | an integer the model writes as 3.0 is 3 | 2 % of lines accepted, 77 of 1,024 rows landed | 96 % of lines accepted, 2,000 of 2,000 rows landed |
| `accidents_es.accidents` | records on one line are each a record | 50 % of lines accepted, 173 of 300 rows landed | 78 % of lines accepted, 2,500 of 2,500 rows landed |
| `housing_es.certificates` | the guide holds a number inside its range | 1 % of lines accepted, 4 of 150 rows landed | 99 % of lines accepted, 150 of 150 rows landed |
| `payments.transactions` | a timestamp is an instant in UTC; one with no offset is refused | 19,808 of 21,808 rows sampled landed | 32,328 of 32,328 |
| `accidents_es.people` | a column of one value and NULLs is the model's | NULL-pattern distance 99.7 %, detection AUC 1.00 | 20.4 %, 0.74 |
<!-- fixes:end -->

| What a launch showed | Why | What changed |
|---|---|---|
| `trips`: one record in fifty accepted, nearly all refused as `type:passenger_count` (the first `nyc_taxi.trips` row of §1's tables) | NeMo teaches an integer column that has NULLs as floats (its example assembler builds a frame from each batch, where such a column is a float), so the model writes `3.0` | the engine reads an integer written as a float without a fraction as that integer, and still refuses `3.5` (ADR 0054 D7). The same adapter, sampled again: nineteen records in twenty accepted |
| `accidents`: half the lines refused as `invalid_json`, and a batch 127 rows short | NeMo teaches a line break and then a space before the next record; an adapter stopped early writes whole records with only the space, a dozen to a line, and the engine read a line as one record (as NeMo's own reader does) | a completion is read as a sequence of JSON objects, each where it starts, whatever whitespace stands between or inside them (D7) |
| `accidents`: the first fit attempt stood still for its whole bound, forty-five minutes, with nothing in the log to say where; the second attempt trained | not known: the process left no trace | a fit that prints nothing for ten minutes is ended, and one that is ended writes each thread's frames first, which the stage logs (`nemo_fit_failed where=`); the fit says where it is inside an optimizer step too (D8) |
| `certificates`, guided: 4 rows landed of 150, every other record refused for a number outside the sample's range | the guide's schema said a number's kind and not its bounds | the schema carries a number column's minimum and maximum, whole for an integer (D13) |
| `transactions` at 60 cards: whole batches of one card, 2,000 and 4,000 rows a seed, to the DLQ as `schema.column` | the adapter now and then writes a timestamp without its offset; the record model takes it, and the pipeline's batch check, coercing the column as a whole, cannot mix it with the others | a timestamp is read as an instant in UTC, and one with no offset is refused (D7) |
| `people`: a column that is NULL in nearly every source row landed never NULL, and a classifier told every landed row from the source | a column of one value was left to `b2_library` as a constant, which copies the value into every row | one value in every row is a constant; one value in some rows and NULL in the others has two states, and the model writes it (D6) |

A review of the paths only Dataflow exercises, run beside the campaign, found eight more in the failure handling (a process the fit left behind holding the stage, a failed fit failing the whole job, a remote launch with a local adapter directory, one failed request costing a whole batch, a shared model client released under siblings still generating): all fixed, each with a test, in ADR 0054 D8 and Consequences.

## 9. Before the engine: the feasibility spike

The question the plan put first was whether NeMo's recipe writes valid rows on a wide table at all, since the smaller row-writing recipe of [`b4_great`](2026-12-08-engines-compared.md) wrote valid rows up to about ten columns and none at 64. The spike ran NeMo's own training backend on Metal and served the adapter with vllm-metal, with scratch scripts and no engine code. "Well-formed" below is a JSON object with exactly the table's columns: the spike had none of the engine's typed checks.

<!-- spike:begin -->
| table | base model | columns | tokens a record | records an example | optimizer steps | fit | loss | peak memory | completions | well-formed records | rows a second |
|---|---|---:|---:|---:|---:|---:|---|---:|---:|---:|---:|
| `payments.transactions` | TinyLlama 1.1B | 10 | 125 | 10 | 17 | 316 s | 0.92 → 0.66 | 18.4 GB | 64 | 99.8 % | 10.3 |
| `mortgages.applications` | SmolLM3 3B | 99 | 1,464 | 2 | 22 | 1,812 s | 0.60 → 0.26 | 15.8 GB | 24 | 64.4 % | 0.12 |
<!-- spike:end -->

- **It is slow here.** A 99-column record is well over a thousand tokens, and a 3B model on Metal writes one wide row every several seconds.
- **Three things about Metal** went into the runtime: PyTorch's AdamW in place of the paged optimizer (it needs CUDA), an explicit device map, and the allocator's cache released after every micro-batch (without it the first wide fit ran out of memory at a few GiB of live tensors).

## 10. What was learnt building it

| Finding | Where it went |
|---|---|
| NeMo Safe Synthesizer cannot share an environment with the generator: it pins another pandas, torch and transformers, and on import it replaces the root logger's handlers | `packages/sdfb-nemo`, a standalone project run as a process (ADR 0054 D2) |
| A fit in an engine's `setup()` would run once per SDK process | a fit stage in the DAG, gated ahead of every table (D3, D4) |
| The prompt is NeMo's: rebuilding it would drift | the fit records the prompt, the token budget and the sampling values in a manifest the engine replays (D1) |
| vLLM's own documentation calls loading an adapter at run time unfit for production | adapters on the server's command line, named by the launcher before the job (D5) |
| A side input can claim columns after the launch, which would move the adapter's key under the engine | the launcher computes the key once and the context carries it (D6) |
| The first real launch could not find its weights: the fit runs in a scratch directory and the local stack names the model by a relative path | the trainer resolves the paths it hands over |
| The unit tests waited on the machine-wide fit lock while a real fit held it | the lock's port can be named, and the tests take a private one |
| Asked in small rounds, the server decodes few completions at a time | a batch's first request is sized from the share earlier batches saw; the rows do not depend on it |
| A training step's memory grows with the example's length, and NeMo's recipe assumes 40 GB | the fit halves the records an example by itself when the accelerator runs out (not yet run on CUDA) |

## 11. What this does not say

- **Anything about a GPU, from this machine.** Steps a minute, memory, the valid share an hour of fit reaches on an L4 or an A100: none is measured here. Since this campaign an operator has run the engine on Dataflow with L4 workers (ADR 0054, Acceptance); §13 holds the one reading of those launches this document draws.
- **What a wide table's rows are after a real fit.** Fifteen minutes on Metal is a dozen optimizer steps on a wide table: enough to land rows with the guide, not enough for rows that resemble the source (§5). The fit NeMo's recipe gives on its own hardware has not been run.
- **Free text after a long fit.** §6 compares the two settings of `nemo.text_columns` on a fifteen-minute fit, where nothing is copied; a model fitted for hours has seen each value many times.
- **Seed spread for b5.** One run a table so far.

## 12. Acceptance, keyed to what a launch logs

| Reading | Where | Holds when |
|---|---|---|
| every table is fitted before any generates | `nemo_fit_published` or `nemo_fit_cached` for each table precedes the first `batch_start` | always |
| a repeat launch trains nothing | `nemo_fit_cached` for every table, no `nemo_fit_begin` | same reference sample, base model and `nemo` settings |
| no batch is padded | `nemo_sampled short=0`, or the shortfall named | `short` is the rows a batch could not get inside four draws a row |
| keys by construction | no duplicate primary key and no child without its parent among the landed rows (`peek.py fk <model>`) | every relational launch, a short parent included |
| a fit that stands still is ended and says where | `nemo_fit_failed silent=True where=…`, then a second attempt | ten minutes without a line from the fit |
| the model's rows are accepted | `valid / drawn` of `nemo_sampled` | above nine in ten on a table of up to 19 columns after fifteen minutes of fit on this machine |

## 13. On Dataflow: the guide on the same adapters

![b5-nemo-guide](assets/b5-nemo-guide.png)

*Held to the record's schema, an adapter that wrote nothing landed its table.* Two launches of one five-table relational model on L4 workers, in an operator's project, on the same five stored adapters and the same code: `nemo.record_guide: off` on 2026-12-16 and `schema` on 2026-12-17. Unguided, one adapter (fitted again that day, its fit cut by the cap at 57 % of its steps) answered 8,000 requests with nothing that was a record, its table landed no row and its child had no parent key; another accepted one record in nineteen. Guided, every table landed the rows its keys were drawn for: 20,595 rows in 43 minutes against 10,690 in 2 h 56 min, of which 2 h 02 min was the two fits the second launch did not need.

This is §5's reading at another scale: the guide turns a refused record into a landed one, on an adapter a longer fit would not have needed it for. It is why `schema` became the default ([ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md) D15). The last bar is what the guide still lost there, and D15's other half: 22 % of that table's sequences ran out of tokens in whitespace after one number column, because a server at its defaults lets a guided record hold whitespace. What a row is worth is still the evaluator's to say: on these tables fidelity read 0.902 and diversity 0.783, ahead of `b1_rag` on every table, and privacy 0.916, behind it on every table.

## 14. Figure provenance

| Figure | File | Content | Source |
|---|---|---|---|
| tables | `assets/b5-nemo-tables.png` | per campaign table, by width: the lines the model wrote by fate, and the rows landed of those asked | sums of `nemo_sampled` over each launch; `nemo_ready` for the fit |
| realism | `assets/b5-nemo-realism.png` | four of the evaluator's readings on `payments.transactions`, an engine a row | b5: the three seeds of the sweep `20261212T042436Z-transactions-b5_nemo_safe_synthesizer-b5-tiny-60-final` (its `sweep.json`); others: stored five-seed sweeps (`b1-master`, `b2v2-copula`, `b3-fixed`) |
| fit-length | `assets/b5-nemo-fit-length.png` | one table at four values of `nemo.fit_seconds_cap`: the accepted share of the lines the model wrote | sums of `nemo_sampled` over each launch; `nemo_ready` for the fit |
| fixes | `assets/b5-nemo-fixes.png` | three tables before and after a fix to how a completion is read or guided; the NULL pattern of a fourth before and after a fix to which columns the model writes; the rows landed of a fifth before and after a fix to how a timestamp is read | `nemo_sampled` sums of the launches named in `FIXES`; `row.null_pattern_tvd` of the two `people` launches; rows sampled and landed in the first seed of the two payments sweeps at 60 cards |
| launch | `assets/b5-nemo-launch.png` | a launch's seconds: fit, rows, the rest | `nemo_ready`, `batch_done` and the launch's first and last log lines |
| guide | `assets/b5-nemo-guide.png` | five tables of one relational model on Dataflow: the accepted share of the records drawn, guide off and on, same adapters | sums of `nemo_sampled` per table, as two de-identified run reports of an operator's launches give them (`GUIDE_ON_DATAFLOW`); not runs of this machine |

The probe of §5 is a scratch script, not in the repository: it prints counts and no text of a completion. The key counts of §3 are computed from the landed rows of each run's fixture (`runs/local_loop/<RUN>/fixture/`), not read from a log. Palette: the engines-compared figures' hue per engine, plus one for b5, checked on each regeneration (OKLab separation between neighbours); every mark carries its value, and stacked parts have a legend. External sources are cited in [ADR 0054](../adr/0054-b5-nemo-safe-synthesizer.md).
