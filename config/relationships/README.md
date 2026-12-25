# `config/relationships/` — the relational source of truth

**These YAML files decide which tables have keys, which tables reference which, and which references a launch generates from.** One file holds one model. The launcher never reads table descriptions for this ([ADR 0032](../../docs/adr/0032-relationships-as-config.md)).

| You want to | Read |
| :-- | :-- |
| Write a model | [The whole schema](#the-whole-schema) · [Rules](#rules-the-loader-enforces-at-launch) |
| Leave a table out of a launch | [Three flags](#three-flags-three-different-jobs) |
| Give a table several parents | [Every edge has a role](#multi-parent-children-every-edge-has-a-role-adr-0037) |
| Generate each table of a model | [Whole-model launches](#whole-model-launches-tables-all-adr-0045) |
| Know why a `pk:` was dropped | [The source wins](#but-if-the-source-disagrees-the-source-wins-adr-0038) |
| Check an edit | [After editing](#after-editing) |

## Where the launcher reads the models

| `--relationships_uri` | Loads |
| :-- | :-- |
| `config/relationships` (default) | each model in this folder, as packaged in the image |
| `gs://my-bucket/relationships` | each `*.yaml` and `*.yml` directly in that folder |
| `gs://my-bucket/relationships/my_model.yaml` | that file |
| `""` | nothing: each table generates alone |

- **One level only.** A file in a subfolder is not found.
- **The extension matters.** A file without `.yaml` or `.yml` is not found.
- **A wrong path stops the launch.** A path that you give must exist and hold a model. Only the packaged default may be empty.
- The service account of the launcher needs `storage.objects.list` and `storage.objects.get` on the bucket.

**Samples are skipped in a folder scan.** They are `example_*`, `*.example.*` and `*_example.*` files. The log says `relationships_example_skipped`. To load a sample, name its file.

| Sample | Shows |
| :-- | :-- |
| `example_retail.yaml` | a commented model with aliases |
| `example_star_diamond.yaml` | a child with several parents |
| `example_isolated_forest.yaml` | tables without relationships, for a whole-model launch |
| `gcp_public_fk_example.yaml` | real public tables of `bigquery-public-data.thelook_ecommerce`. The Dataflow Solution Guides deployment launches with it. |

## The whole schema

```yaml
model: retail                 # required: the model's id, shown in the log card
description: orders chain     # optional prose, shown in the card

tables:
  A_TABLE:                    # key = table NAME (no dataset, no project)
    pk:       [COL_A, COL_B]  # composite is fine; [] or omitted = no PK
    identity: [COL_C]         # unique-but-not-key columns
    enabled:  true            # default true — see "Three flags"
    note:     order header    # optional, for humans
    source_table: other_ds.A_TABLE_V2  # optional (ADR 0045): read this table's source here
    num_rows: 5000                     # optional: this table's rows (never on a driven child)
    fk:
      - cols:     [COL_D, COL_E]      # this table's columns
        ref:      B_TABLE             # a table in THIS model…
        ref_cols: [COL_F, COL_G]      # …and its columns, same arity
        enforced: true                # default true — see "Three flags"
        drives:   false               # default false — see "Three flags"
        note:     optional prose
```

- `ref` is a table of the same model, by name, or a landed table outside it. A dataset marks the outside table: `dataset.table`.
- `ref_cols` need not be the parent's primary key (PK). Any of its columns work.
- A column in `identity:` that also has a `pattern` gets its values from that pattern, not a UUID. The log says `identity_constraint_owned`.

## Three flags, three different jobs

![enabled vs enforced](../../docs/designs/assets/relationships-flags.png)

*`enabled` belongs to a table, and `enforced` belongs to an edge (`relationships.py::RelationshipRegistry`).*

| Flag | Where | Meaning |
| :-- | :-- | :-- |
| `enabled: false` | table | **Detach.** The table leaves the model, with each table that reached the model only through it. You can still generate it alone. A child's column that references it gets its values like any other column. |
| `enforced: false` | edge | **Document only.** The card shows the edge, but no keys come from it. Use it for a join key that the schema does not have. |
| `drives: true` | edge | **Choose the driving parent.** The child follows this parent's keys. It is optional, and only one edge per table can have it. |

Example: `A ← B ← C`. With `enabled: false` on `B`, a launch of `A` generates `A` alone.

`enabled` is the only edit that most launches need. The registry derives the rest, as the next section shows.

## Multi-parent children: every edge has a role (ADR 0037)

You never declare a role. The columns and the graph decide it.

![Star, diamond and grandparent shapes: one driving edge per child, and an independent, conditional or implied role for each other edge](../../docs/assets/diagrams/relationship-shapes.svg)

*Arrows go from a child to its parent. The letters are the primary key (`relationships.py::RelationshipRegistry.edge_roles`).*

| Role | When | What a row gets | In the Dataflow job graph |
| :-- | :-- | :-- | :-- |
| `driving` | the parent that the child follows ([ADR 0036](../../docs/adr/0036-parent-driven-fanout-generation.md)) | the whole parent key, with inherited columns | an arrow from the parent's valid rows, through `FanoutKeys` |
| `implied` | the driving edge has all its columns, and the driving parent carries them from that same parent | a copy from the driving key | nothing |
| `independent` | it shares no column with the driving edge | a whole parent key, drawn per row | a side input |
| `conditional` | it shares a column with the driving edge | the shared value from the driving key, and the other columns from a parent row with that value | an arrow into a join (`CoGroupByKey`) |
| `external` | the parent is outside the launch | a whole key from the landed table | nothing: the launcher reads the keys |

- **The job graph shows where data moves.** Its arrows go from parent to child, the opposite of the `fk:` lines. An edge without an arrow is correct when its role is `implied` or `external`.
- **Prove integrity after the run, not from the graph.** The prompt `/e2e_fk_pk_validator` runs one orphan query per enforced edge and expects 0.
- A conditional edge can have no other columns. It is then only a filter: the child's key must also exist in that parent.

### Which edge drives

The first rule that matches decides:

1. The child has one enforced edge inside the model.
2. One edge has `drives: true`.
3. One parent descends from each other candidate parent. There must be two different parents.
4. No rule matched: the **first declared** edge drives. The launcher logs the WARNING `fk_driving_edge_defaulted`.

To choose another parent, add `drives: true` or change the order of the `fk:` list. Two edges with `drives: true` stop the launch.

### Widened edges: how a grandchild inherits columns

A child can copy columns that its parent took from its own parent. The edge between those two must then carry them:

| Edge | Columns |
| :-- | :-- |
| `C_TABLE` → `B_TABLE`, as declared | `D_COL_001` |
| The same edge, widened | `D_COL_001`, `D_COL_024`, `D_COL_025`, `C_COL_009` |

`A_TABLE`, driven by `C_TABLE`, now copies the extra columns, so its own edge to `B_TABLE` is `implied`. You can write the wide edge yourself. Otherwise rule 3 widens it and logs `fk_edge_widened`.

### Two edges that do not drive cannot write the same column

The second edge would overwrite the first and leave a key that its parent never held. The launch stops with this message:

```text
child: edges (X,Y)->pa [independent] and (X,Z)->pb [independent] both write (X) — one child column cannot be owned by two edges: the second draw overwrites the first, landing a tuple its parent never held. Make one edge's columns a SUBSET of the other's so it is implied, mark the edge this table is generated from `drives: true`, document one edge (`enforced: false`, so no keys are drawn from it), or disable one parent (`enabled: false`).
```

There are four ways out:

1. Make the columns of one edge a subset of the other's, so that it becomes `implied`.
2. Mark the edge that the table follows with `drives: true`.
3. Document one edge with `enforced: false`.
4. Disable one of the two parents with `enabled: false`.

**An `external` edge warns instead of stopping.** The log says `fk_edge_overlap_external` and names both edges, also in a launch of one table. The last edge that writes keeps the column, so the other key may not exist in its parent. Bring the parent into the launch to solve it.

### `--fk_candidate_cap` (default 64)

A conditional edge keeps at most this many parent tuples per shared value.

- When the PK has no free member, a parent key cannot have more children than its combinations allow. The rest is not generated, and `fanout_rows_capped` says so.
- When a member such as a pattern, a number or a date completes the PK, nothing is cut. Candidates then repeat.
- **A higher cap helps only when the parent has more candidates than the cap.** The [figure in ADR 0037](../../docs/adr/0037-multi-parent-children.md) shows the limit.

### When the parent has no candidate for a key

| The columns of the edge that are not shared | Result |
| :-- | :-- |
| All NULLABLE in the landing and the generation schema, and none in the `pk:` | The row lands with NULL there. The orphan query leaves it out. |
| Any other case, or no such column | The key is dropped before generation and goes to the DLQ as `fk.unmatched`. |

- When a schema or the `pk:` prevents the NULL, the log says `fk_nullable_schema_mismatch`.
- `fk.unmatched` is a fact of the source: that branch does not exist there. `fk.orphan` is a defect of the generator.
- **Neither rule trips the blocker gate today.** Read both counts in `validation_runs.dlq_by_rule`.

### Example: a star

Both examples are in `example_star_diamond.yaml`.

```yaml
  dim_a:
    pk: [A_KEY]
  dim_b:
    pk: [B_KEY]
  fact:
    pk: [A_KEY, B_KEY, LINE_NO]
    fk:
      - cols: [A_KEY]   # first declared -> DRIVES (rule 4)
        ref: dim_a
        ref_cols: [A_KEY]
      - cols: [B_KEY]   # no shared column -> independent
        ref: dim_b
        ref_cols: [B_KEY]
```

```text
 wave 2 | fact                     pk(A_KEY,B_KEY,LINE_NO)
        |   +- (A_KEY) --> dim_a (A_KEY)   [enforced, DRIVES (first declared — mark drives: true to choose)]
        |   +- (B_KEY) --> dim_b (B_KEY)   [enforced, independent]
```

With `drives: true` on the `dim_b` edge, the WARNING disappears and the roles change places.

### Example: a diamond

`bottom` reaches `top` through `left` and through `right`, so `T` must be one value that fits both.

```yaml
  top:
    pk: [T]
  left:
    pk: [T, L]
    fk: [{cols: [T], ref: top, ref_cols: [T]}]
  right:
    pk: [T, R]
    fk: [{cols: [T], ref: top, ref_cols: [T]}]
  bottom:
    pk: [T, L, R]
    fk:
      - cols: [T, L]    # DRIVES: bottom is generated from left's keys
        ref: left
        ref_cols: [T, L]
        drives: true
      - cols: [T, R]    # shares T -> conditional on (T); R is joined in
        ref: right
        ref_cols: [T, R]
```

```text
   --   | bottom                   pk(T,L,R)
        |   +- (T,L) --> left (T,L)   [enforced, DRIVES]
        |   +- (T,R) --> right (T,R)   [enforced, conditional on (T)]
```

`T` and `L` come from the driving key, and `R` from a `right` row with the same `T`. The two branches are independent for each `T`, so the joint shares of `L` and `R` are not copied.

## What a launch does with it

![What each scenario generates](../../docs/designs/assets/relationships-scenarios.png)

*One model, four launches (`run_pipeline.py::plan_launch`).*

| Targets | `--generate_fk_relationships` | Result |
| :-- | :-- | :-- |
| one table | `false` | That table only. A WARNING names the enforced edges that it ignores. |
| one table | `true` (default) | Its whole enabled component, parents first, in one Dataflow job. |
| several tables | `false` | Each table on its own. |
| several tables | `true` | The union of their components. It is rare and expensive, and the launcher says so. |

- **A table in no model** generates alone. Its keys come from `--pk_cols` and `--identity_cols`.
- **A table in a model** takes its keys from the model. The launcher ignores a different `--pk_cols` and logs a WARNING.

## Whole-model launches (`tables: all`, ADR 0045)

`--tables=all` (config: `launch.tables: all`) generates each table with `enabled: true` of one model file.

- `--relationships_uri` must name the file, not a folder.
- Each source is the table with the same name in `--source_dataset`. It lands in `--landing_dataset`.
- The launch runs batch jobs of at most `launch.max_tables_per_job` tables (default 10). A component is never split, so a larger one runs whole in its own job.
- **A global `--pk_cols` or `--identity_cols` is refused.** Declare keys per table.
- `--reference_table`, `--landing_table` and `--ddl_uri` are not read. Each one that you give logs `launch_option_unused`.

```yaml
model: isolated_forest_example
description: Unrelated landing tables, generated together.
tables:
  T_ACCOUNTS: {pk: [ACC_ID]}                                # source: <source dataset>.T_ACCOUNTS
  T_EVENTS_LOG: {}                                          # no PK: pk.duplicate idle
  T_RATES: {source_table: other_ds.RATES_V2, num_rows: 5000}
  T_LEGACY: {enabled: false}                                # skipped by `tables: all`
```

Two keys change one table. Explicit launches read them too.

| Key | Meaning | Rules |
| :-- | :-- | :-- |
| `source_table` | where the source of the table is | `[project.]dataset.table`. Without a project, it takes the one of `--source_dataset`, or of the reference table in an explicit launch. |
| `num_rows` | the rows of this table | A whole number from 1: `5000`, never `"5000"` or `true`. A table that a parent drives cannot set it: the load stops. |

The log announces each such table once, before its job reads a table:
`SDFB_MILESTONE name=table_override num_rows=5000 source_table=<project>.other_ds.RATES_V2 table=T_RATES`.
A model without these keys keeps its digest, and so its caches.

### Launch it

**In the source repository**, look at the plan first. This command launches nothing:

```bash
# source repository only
uv run --no-sync python3 scripts/launch/run_model.py --dry_run \
  --relationships_uri=<the model file> --source_dataset=<P>.<SRC> \
  --landing_dataset=<P>.<LAND> --dlq_table=<P>.synthetic_data_quality.dlq \
  --num_rows=1000 --run_id=plan --model_uri=gs://<B>/synthetic/models/<f>/<m>/<v>/
```

Then launch with `run_model.py`, or with the Composer DAG and `tables` = `all`.

- In the DAG, an empty `source_dataset` or `landing_dataset` takes the dataset of the deployment's default table.
- A `launch.tables` value in a `config_uri` file wins over the trigger.

**In the Dataflow Solution Guides copy**, `run_model.py` and the DAG do not exist. Run the launcher from a checkout. **It has no dry run: this command launches.**

```bash
uv run --no-sync python3 -m sdfb_beam.cli.run_pipeline --tables=all \
  --relationships_uri=<the model file> --source_dataset=<P>.<SRC> \
  --landing_dataset=<P>.<LAND> --dlq_table=<P>.synthetic_data_quality.dlq \
  --num_rows=1000 --run_id=<run id> --model_uri=gs://<B>/synthetic/models/<f>/<m>/<v>/ \
  --validation_runs_table=<P>.synthetic_data_quality.validation_runs \
  --sdk_container_image=<the GPU image> <Beam's other options>
```

It logs the plan (`model_launch_plan`) and runs the batches one after another. A failed batch does not stop the next one. At the end, it exits 1 and names each skipped table.

A Flex Template runs one job. It takes a plan of one batch, or one `batch_index` with its `batch_count`.

### When a table fails

With `tables: all`, a failed table does not fail its batch job. Its row in `validation_runs` holds the verdict, and `status_reason` holds the cause.

| The row | What happened | The batch job |
| :-- | :-- | :-- |
| `FAILED_PREFLIGHT` | Skipped before generation. The table, or another table of its component, failed a check or a read. | continues with the other tables |
| `FAILED_BLOCKER` | Generated and landed, then the blocker gate tripped. | ends `DONE` |
| `FAILED_NO_ROWS` | None of the planned rows is valid. `no_rows:` means that the engine made none. `parent_empty:` means that the driving parent landed none. A landing table in `overwrite` mode is emptied. | ends `DONE` |
| no row | The job failed, or no `validation_runs_table` was given. The job also fails when each table of the batch is skipped, or when the only table of a batch stops at preflight. | failed, or the record is off |

In the source repository, the DAG task `fail_if_a_table_failed` then fails the run and names each table. Each batch that reached `DONE` is still evaluated.

**An explicit launch is different.** One preflight stop stops the launch, and a tripped gate fails the job.

## `pk:` must actually BE a key

Preflight checks the declared PK in the reference sample. **It stops the launch when half of the rows or more repeat a key** and the launch asks for more rows than there are keys. Most rows would go to the DLQ. In one run, 99.4% of the sample repeated, and 74 of 1,000,000 rows landed.

To solve it, do one of these:

- Add the missing column to `pk:`. This is the usual cause.
- Ask for fewer rows.
- Move the column to `identity:` if it was never a key.

### …but if the SOURCE disagrees, the source wins (ADR 0038)

For a child that follows its parent, the launch measures the declared `pk:` on the **full source**. That measurement decides, and the sample does not.

| The source's share of repeated keys | What the launch does |
| :-- | :-- |
| would pass the blocker gate | It keeps the key. The few repeats count as `pk.duplicate`, and `preflight_pk_source_repeats` gives the share. |
| would fail the blocker gate | It drops the key for this run and continues. |

A share `s` in the source becomes `s / (1 + s)` at the gate. A gate of 0.2 therefore refuses a source above 0.25.

When the launch drops a key:

1. The table still follows its parent, so it repeats keys like the source.
2. The log shows a `MODEL ADJUSTED` banner and one `model_adjusted` WARNING per change.
3. **The log holds the corrected YAML** (`model_adjustment_model`), and a copy is next to the staged files of the job. Paste it here to make the change permanent.
4. The run still counts `pk.duplicate` on that table, but the gate leaves it out. `validation_runs.excluded_blocker_rules` names the rule. Each other rule still blocks.
5. `validation_runs` compares `source_repeat_share` with `landing_repeat_share`. The tolerance is ±0.05. A run without a measured share writes no verdict.
6. The children of that table are sized from its distinct keys, not its rows (`model_adjustment_descendant_rows`).

- **The launch never edits this file.** Each launch measures again, or reads the cache.
- The measurement costs one query when the `pk:` is not the driving edge, and none when it is.
- A sample never drops a key. It is too small: one table had 40 duplicates in 10,000 sample rows, and 50.25% in its source.
- `--on_model_conflict=stop` stops the launch instead of dropping the key.
- **A model that contradicts itself always stops.** Examples are an unknown column, two edges with `drives: true` and two edges that write one column.

## A tuple that drives a grandchild is a key of its owner (ADR 0046)

There is no `unique:` key, and you do not need one. Take `D`, driven by `B` on columns that `B` copied from `A`. `D` can use only the distinct tuples that `B` offers. The launch therefore treats the tuple as a possible key of `A` and measures it on the source of `A`:

| The source says | The launch does | Log line |
| :-- | :-- | :-- |
| one tuple per PK value, within 0.1% | each row of `A` gets its own tuple, and no source value is copied | `candidate_key_adopted` |
| keys share a tuple, or one key has several | the columns are drawn one by one | `candidate_key_rejected reason=not_one_to_one` |
| one tuple per key, but too few free values | the same | `candidate_key_rejected reason=capacity` |
| one tuple per key, but no whole-number column without NULL | the same | `candidate_key_rejected reason=no_integral_discriminator` |
| not measured: `A` has a parent that drives it | the same | `candidate_key_rejected reason=owner_is_driven` |

`fk_parent_key_collapse` then compares the parent keys expected and offered, for each driving edge. It is a WARNING below 0.99.

## Rules the loader enforces at launch

A file that does not parse stops the launch. So does each broken rule:

- An unknown key is an error.
- Each `ref` is a table of the model, or `dataset.table`.
- `cols` and `ref_cols` have the same number of columns, and at least one.
- A table does not reference itself.
- A table belongs to one model file only.
- One table does not declare the same edge twice.
- The enforced edges have no cycle.
- `source_table` and `num_rows` follow the [rules above](#whole-model-launches-tables-all-adr-0045).
- Each column in `pk`, `identity` and an enforced `cols` exists in the real table. Preflight P2 checks this before any GPU starts.

## Real names stay out of git

**Use aliases such as `X_TABLE` and `COL_XXX` in each file that you commit.** Only the public `thelook_ecommerce` example has real names. Git ignores this folder except the samples and this README. An ignored model still ships in an image that you build from your clone. A `gs://` path keeps real names off the disk.

## After editing

```bash
# see what a launch will do, without launching
uv run --no-sync python3 scripts/relationships/card.py --table A_TABLE

# the committed samples (a directory scan skips them; name the FILE)
uv run --no-sync python3 scripts/relationships/card.py \
  --relationships-uri config/relationships/example_star_diamond.yaml --all

# check every table the models reference actually exists
uv run --no-sync python3 scripts/deployment_prerequisites.py --project <p>
```

`card.py --mermaid` also prints the diagram source.
