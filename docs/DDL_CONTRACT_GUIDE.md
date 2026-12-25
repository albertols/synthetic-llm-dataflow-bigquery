# Column-constraint guide

A constraint tells the generator what the values of one column look like. You write it as JSON in the description of that column, on the **landing table**.

![A launch reads constraints from the column descriptions of the landing table; the source table gives columns, types and sample rows, and a _ddl.json is read only if the source read fails](assets/diagrams/constraint-source.svg)

## 1. Where the launch reads constraints

- **The landing table decides.** Each launch reads its column descriptions live, so an applied change reaches the next launch.
- **The source table never decides.** The launcher drops its descriptions, because another team writes them.
- **A `_ddl.json` is a fallback.** The launcher uses `--ddl_uri` only when it cannot read the source table. Even then, a readable landing table wins.
- **Only top-level columns count.** A constraint on a field inside a STRUCT is not read.

The landing table must exist before the launch. If the launcher cannot read it, the source's columns have no constraints and the log says `target_metadata_unavailable`.

## 2. Put the object in a description

The key `llm_prompt_constraint` marks the object. You can put prose before or after it:

```text
Order reference. {"llm_prompt_constraint": {"pattern": "^ABC[0-9A-F]{21}$"}} Owned by team-demo-shop.
```

| You write | The launch |
| :-- | :-- |
| an object that does not parse, or a wrong value for a known key | stops with `[preflight P1]` and the column name |
| an unknown key | skips the key and logs `prompt_constraint_unknown_keys` |
| no closing brace, single quotes, or an odd number of `"` before the object | **ignores the constraint without a message** |

The last row is why you do the check in [section 8](#8-launch-and-check).

## 3. Declare keys somewhere else

PK, FK and identity live in [`config/relationships/`](../config/relationships/README.md) ([ADR 0032](adr/0032-relationships-as-config.md)). Descriptions and the Terraform `table_constraints` block do not declare them for a launch. [BigQuery does not enforce](https://cloud.google.com/bigquery/docs/primary-foreign-keys) such a block.

## 4. Choose the keys of the constraint

**Write a `pattern` first.** On `b1_rag`, the default engine, a pattern that the sampler can read is the only guarantee of a format.

![On b1_rag, a column that is not free text ignores its constraint; a pattern that can be sampled needs no model; a fixed-length code uses a shape template; all other text goes to the LLM pool with the constraint in the prompt](assets/diagrams/constraint-routes.svg)

- **Free text** is a STRING, JSON, GEOGRAPHY or BYTES column with more than 50 distinct values in the sample. Nearly unique values of 20 characters or more on average also count. ISO dates and closed code lists are not free text ([ADR 0048](adr/0048-row-coherent-sampling.md)).
- **The sampler reads a pattern** that starts with `^`, ends with `$` and uses only literals, classes, `\d`, groups, alternation and bounded repeats. `+`, `*`, `.`, `\w`, `\s` and negated classes send the column to the next question.
- **A fixed-length code** has 8 characters or more, one length and no spaces.
- **Binary values** stored as STRING are decided before the pattern question. They get `prefix` plus random characters, at the fixed `length` or the usual source length.

| Key | Value | Effect on `b1_rag` |
| :-- | :-- | :-- |
| `pattern` | regex, at most 200 characters | Sampled on the CPU. If the sampler cannot read it, it guides the decoding of the LLM. |
| `families` | `{"prefix": share}` | Share of values per prefix. Works only with a sampled `pattern`. |
| `route` | `"auto"` or `"llm"` | `"llm"` answers yes to the first question and no to the third. A numeric, date or BOOL column keeps its sampler and logs `prompt_constraint_route_unsupported`. |
| `format` | text | Prompt only. |
| `examples` | 8 strings of 64 characters | Prompt only. The engine rejects an example that comes back. |
| `values` | 64 strings of 64 characters | Prompt only. Nothing checks the output against the list. On a PK column, preflight P4 counts the list as the only possible values. |
| `length` | number or `[min, max]` | Prompt only. It replaces the measured length hint. |
| `prefix`, `suffix`, `charset` | text | Prompt only. The pattern sampler does not read them. |
| `units`, `locale`, `notes` | text | Prompt only. |

A plain string instead of an object is the same as `notes`. The parser cuts longer values without a message. It also cuts the prompt text of one constraint at 500 characters, `notes` first.

**Limits**

- **A sampled pattern does not copy the source's frequencies.** Every matching value is equally likely. `families` is the only weight.
- **A constraint without a sampled pattern can add model calls.** Without a constraint, a code-like column grows from its shape. Text of 4 characters or less on average is sampled from its source values. With one, both go to the LLM pool.
- **Leave room in the pattern.** The sampler rejects every source value, and every repeat in a PK or identity column. The batch fails after 16 rejected draws in a row. Allow at least ten times the number of source values, plus the rows for a key.
- **Name each family in the pattern**, as `^(100|200|300)…$` does. A prefix that the pattern rarely starts with fails the batch.
- **Do not use `route: "llm"` for a closed code list.** The LLM pool rejects source values, so an invented code replaces a rare valid one. Without a constraint, the column is sampled from its source values.
- **Examples must be fictitious.** They go into prompts and logs. For a fixed-width column, give them the exact width.
- **PK columns need capacity.** Preflight P4 stops a launch when the declared PK cannot give `num_rows` different values.

**Other engines:** `b2_library` has no pattern sampler, and P4 does not know that. It uses a constraint only for a column that reaches its LLM pool. By default (`--freetext_expansion=identifiers`), code-like columns do not reach it, even with `route: "llm"`. `b5_nemo_safe_synthesizer` does not use constraints.

## 5. Worked example: a parent table

`schemas/a_table.schema.json` is the array that Terraform and `bq` take. JSON inside JSON needs two levels of escape: a literal dot is `\\\\.`.

```json
[
  {"name": "ORDER_ID", "type": "STRING", "mode": "REQUIRED", "maxLength": "10",
   "description": "{\"llm_prompt_constraint\": {\"pattern\": \"^[0-9]{10}$\"}}"},
  {"name": "ORDER_REF", "type": "STRING", "mode": "REQUIRED", "maxLength": "24",
   "description": "Order reference. {\"llm_prompt_constraint\": {\"pattern\": \"^ABC[0-9A-F]{21}$\"}}"},
  {"name": "PRODUCT_CODE", "type": "STRING", "mode": "REQUIRED", "maxLength": "12",
   "description": "Category, then item. {\"llm_prompt_constraint\": {\"pattern\": \"^(100|200|300)[0-9]{5}[A-Z0-9]{4}$\", \"families\": {\"100\": 0.6, \"200\": 0.3, \"300\": 0.1}}}"},
  {"name": "ORDER_DATE_TXT", "type": "STRING", "mode": "NULLABLE", "maxLength": "10",
   "description": "DD.MM.YYYY. {\"llm_prompt_constraint\": {\"pattern\": \"^(0[1-9]|1[0-9]|2[0-8])\\\\.(0[1-9]|1[0-2])\\\\.20[0-2][0-9]$\"}}"},
  {"name": "SHIPMENT_REF", "type": "STRING", "mode": "NULLABLE", "maxLength": "32",
   "description": "Carrier, three spaces, tracking number. {\"llm_prompt_constraint\": {\"pattern\": \"^[A-Z]{5}[0-9] {3}[A-Z]{2}[0-9]{20}[A-Z]$\"}}"},
  {"name": "GIFT_MESSAGE", "type": "STRING", "mode": "NULLABLE", "maxLength": "35",
   "description": "{\"llm_prompt_constraint\": {\"route\": \"llm\", \"format\": \"short gift message, uppercase\", \"locale\": \"es-ES\", \"examples\": [\"FELIZ CUMPLEAÑOS ANA\"]}}"},
  {"name": "STORE_NOTES", "type": "STRING", "mode": "NULLABLE", "maxLength": "254",
   "description": "{\"llm_prompt_constraint\": \"Spanish store annotation, may name a department\"}"},
  {"name": "ORDER_CHANNEL", "type": "STRING", "mode": "REQUIRED", "maxLength": "1",
   "description": "W = web order, S = in-store order."},
  {"name": "TOTAL_CENTS", "type": "INT64", "mode": "REQUIRED",
   "description": "Amount in euro cents."}
]
```

- `ORDER_DATE_TXT` stops at day 28, so every value is a real date.
- `ORDER_CHANNEL` and `TOTAL_CENTS` need no constraint. The first is sampled from its source values, the second from its numeric distribution.

## 6. Worked example: a child table

`ORDER_ID` refers to `a_table`. It takes the keys of the parent, so a constraint on it has no effect. The model file declares the FK ([section 3](#3-declare-keys-somewhere-else)).

```json
[
  {"name": "LINE_ID", "type": "STRING", "mode": "REQUIRED", "maxLength": "12",
   "description": "{\"llm_prompt_constraint\": {\"pattern\": \"^[0-9A-F]{12}$\"}}"},
  {"name": "ORDER_ID", "type": "STRING", "mode": "REQUIRED", "maxLength": "10",
   "description": "FK to a_table.ORDER_ID, declared in config/relationships."},
  {"name": "PICKER_STAMP", "type": "STRING", "mode": "NULLABLE", "maxLength": "8",
   "description": "{\"llm_prompt_constraint\": {\"format\": \"W and 6 digits for staff, or a 7-character robot code that starts with a letter\", \"examples\": [\"W900003\", \"QQXA900\"]}}"}
]
```

## 7. Apply it

1. Put the array in the `schema` argument of the landing table. [Create the table](DEPLOYMENT_PREREQUISITES.md#provisioning-the-landing-table-step-by-step) first if it does not exist.

   ```hcl
   resource "google_bigquery_table" "a_table" {
     dataset_id  = "synthetic_data" # the landing dataset, not the source
     table_id    = "a_table"
     description = "Customer orders, one row per order."
     schema      = file("${path.module}/schemas/a_table.schema.json")
   }
   ```

2. Run `terraform apply`.
3. If you keep a `_ddl.json`, extract it again from the landing table. It holds the same array under `"schema"`, beside `"table_info"`.

   ```bash
   uv run python scripts/extract_ddl.py --project demo_project \
     --dataset synthetic_data --table a_table --output_base ./output
   ```

   The file is `output/synthetic_data/ddl_metadata_synthetic_data_a_table.json`. `ddl_pin_drift` in the launcher log means that it is out of date.

## 8. Launch and check

Launch as in [`RUN_PLAYBOOK.md`](RUN_PLAYBOOK.md), or [on a Mac without GCP](LOCAL_STACK.md). `--prompt_constraints=off` removes patterns and prompt text; the default is `on`. `route: "llm"` still applies then. After the launch, read the log:

| Look for | Log | It tells you |
| :-- | :-- | :-- |
| `prompt_constraints_found` | launcher | every column whose constraint was read, with its text |
| `prompt_constraints_none` | launcher | no description holds a constraint |
| `constraint_sampler_active` | worker | the column uses the pattern sampler, with its capacity |
| `freetext_pool_byte_template` | worker | the column holds binary values and uses `prefix` and a fixed length |
| `prompt_constraint_example_off_format` | worker | the example has the wrong length; `gate_lengths` lists the accepted ones |
| `freetext_pool_prompt` | worker | the prompt text; needs `--prompt_debug=redacted` |

`--prompt_debug=full` writes real source values to the log. Use it only for a short debug run.

`prompt_constraints_pretty` shows the chosen route before a worker starts. For a fixed-length code it says `shaped_identifier template` even when the pattern sampler runs. Trust `constraint_sampler_active`.

**Next:** the [`/visual_fk_pk_ddl_contract_guide`](../.github/prompts/visual_fk_pk_ddl_contract_guide.prompt.md) prompt lists every constraint of a dataset. [ADR 0024](adr/0024-structured-prompt-constraint-templates.md) and [ADR 0028](adr/0028-constraint-router-relational-plan.md) hold the decisions, and the [design document](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-10-prompt-constraints.md) holds the evidence. The parser is [`prompt_constraint.py`](../packages/sdfb-core/src/sdfb_core/contracts/prompt_constraint.py).
