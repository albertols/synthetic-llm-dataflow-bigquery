# ADR 0024 — Structured prompt-constraint templates in column descriptions

**Status:** ACCEPTED (2026-08-10).
**Amended by:** [ADR 0027](0027-verified-wave4-operational-integrity.md) D2 (read from the landing table) and [ADR 0028](0028-constraint-router-relational-plan.md) (a constraint can replace the LLM).
**Full text:** [v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/adr/0024-structured-prompt-constraint-templates.md)

## Context

Two runs of 1M rows (2026-08-09) copied no source values, but the most important free-text columns had the wrong format. Others landed only about 512 distinct values, the size of a pool.

![Left: seven columns reproduce 0 to 68% of the source's common shapes. Right: seven columns land about 512 distinct values, the limit of a pool](../designs/assets/prompt-constraints-evidence.png)

*(A) and (B) are the two tables of the runs of 2026-08-09.*

The only way to guide a column was one free sentence in its description. It could not state a pattern, a closed list or a length, or send a wrongly classified column to the LLM. Nobody could see the prompt that a run used, because source values may not appear in logs.

A better prompt alone was not enough. One column has codes with three spaces in a row. The LLM wrote one space in every value, and nothing refused them.

## Decision

The `llm_prompt_constraint` marker in a column description takes a **string or an object**. `sdfb_core/contracts/prompt_constraint.py` parses it for both engines, so they cannot read a description differently.

| Key | Limit | Used by |
| :-- | :-- | :-- |
| `format`, `charset`, `units`, `locale`, `notes` | | Prompt |
| `prefix`, `suffix` | | Prompt. `prefix` also starts a byte template (ADR 0028). |
| `pattern` | Anchored regex, 200 characters | Prompt, guided decoding, pattern sampler (ADR 0028) |
| `length` | Number or `[min, max]` | Prompt. It replaces the measured length hint. |
| `examples` | 8 | Prompt. A generated value may not equal one. |
| `values` | 64 | Prompt only: nothing enforces the list |
| `families` | | Shares of prefixes for the pattern sampler. Not in the prompt. |
| `route` | `auto` or `llm` | See 3b |

A string means `notes`, and gives the same prompt as before. An unknown key logs `prompt_constraint_unknown_keys` and is ignored, so an older engine can read a newer description. A known key with a bad value stops the launch: a constraint that is half understood is worse than a stop.

### 3a. The rendered prompt

The clause is a constant suffix, in a fixed key order. The shared prompt prefix does not change, so vLLM's [prefix cache](https://docs.vllm.ai/en/latest/features/automatic_prefix_caching.html) still works ([ADR 0018](0018-parallel-batched-freetext-pools.md)). `pattern` also drives [guided decoding](https://docs.vllm.ai/en/latest/features/structured_outputs.html), because a prompt alone does not guarantee a format ([Willard and Louf 2023](https://arxiv.org/abs/2307.09702)). `--prompt_constraints=off` removes the clauses.

### 3b. `route`

`"route": "llm"` sends a STRING column to the LLM, even when its profile says constant, category, date or identifier. Another type keeps its route and logs `prompt_constraint_route_unsupported`. Numbers have their own samplers ([ADR 0025](0025-marginal-fidelity-by-construction.md)).

### 3c. `--prompt_debug`

| Value | What is logged |
| :-- | :-- |
| `off` (default) | Nothing. The first text of this ADR promised the hash here too, but the code never logged it (corrected 2026-08-19). |
| `redacted` | The prompt with its example values removed, and a `sha12` hash. |
| `full` | The prompt **with real source values**, and a WARNING. Use it only for a short debug run. |

### Privacy

Source values never reach the logs, except with `full`. The clause itself is written by the table owner and is logged. Never put a real value in a description.

### Fixes from the same evidence

- An identifier draws a whole observed mask, not each position on its own.
- A code column with fixed spaces can draw from its shapes. Before, any space marked it as prose.
- `freetext.copy_fraction` allows 0.0001: a few equal values in a million rows are chance.
- Empty values keep their exact share in a categorical column, and the shape check no longer misses columns that are almost empty.

## Consequences

- For columns with fixed spaces, an LLM value must also match an observed mask. LLMs change spaces even when the prompt forbids it.
- Constraints live with the column that they describe, in Terraform or `_ddl.json`. Examples: [`DDL_CONTRACT_GUIDE.md`](../DDL_CONTRACT_GUIDE.md).

## Alternatives

- **Free text only:** cannot state exact spaces or positions, and cannot drive guided decoding.
- **A separate file:** the DDL is already the contract of a column, and a second place would drift from it.
- **One LLM call per row,** as in [GReaT](https://arxiv.org/abs/2210.06280): too expensive at 1M rows on an L4 or T4, and against [ADR 0013](0013-distribution-estimator-spine.md).
- **Fine-tune the model per table:** out of scope then, because serving had no training step. [ADR 0054](0054-b5-nemo-safe-synthesizer.md) later added an engine that does this.

## Related

- Evidence: [prompt-constraints design](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-10-prompt-constraints.md).
