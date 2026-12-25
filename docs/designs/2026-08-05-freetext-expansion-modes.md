# `freetext_expansion`: where a text value comes from

**Status:** Shipped in v0.1.0 (2026-08-05). **Default:** `identifiers`.
**Decisions:** [ADR 0026](../adr/0026-measurement-first-mask-integrity.md) (D4, D6) and [ADR 0028](../adr/0028-constraint-router-relational-plan.md) (columns with a constraint).
**Set it with:** `--freetext_expansion`, the DAG and Flex parameter `freetext_expansion`, or the key `free_text.freetext_expansion`.

A pool holds at most 512 model values (`free_text.free_text_pool_max`), and rows draw from it with replacement. This flag decides which columns skip the pool and fill an observed **shape** instead. In a shape, `U900001` becomes `A999999`: some positions are fixed, and the others get new characters.

![off draws every column from its pool; identifiers fills shapes for code-like columns; all fills shapes for every column and can repeat source text](../assets/diagrams/freetext-expansion-modes.svg)

## The three values

| | `off` | `identifiers` (default) | `all` |
| :-- | :-- | :-- | :-- |
| Code-like column | pool | shape | shape |
| Other text | pool | pool | shape |
| Distinct values | at most the pool size | grow with the rows for code-like columns | grow only where a shape has varying positions |
| Model use | one pool build per column | none for code-like columns | none |
| Use it for | comparison with old runs | every launch | codes only: see the warning |

- **Code-like** means that the shapes have at least two varying positions, weighted by their rows (`shape_mix_is_identifier_like`).
- **NULL and empty values** keep their source rates with every value.
- **Not affected:** numbers, dates, categories, and strict identifiers. The last ones follow their format with every value.
- **A column with a prompt constraint** never fills shapes in `b1_rag`, because the constraint acts on the pool. `b2_library` has no such test.

> **Do not use `all` on prose.** A text whose shape occurs once has no varying position, so its shape is the text itself. The engine then repeats source values.
> Checked on 2026-12-24 with 400 invented texts of different shapes and 2,000 rows: every row was a copy of a sample text. `b1_rag` repeated 32 texts and `b2_library` 8.

`all` was meant to change the digits inside pool texts. That code runs only for a column without shapes, and every column with a value has them.

## What was measured

| Measurement | Result | Source |
| :-- | :-- | :-- |
| Pool as a ceiling, 10M rows, 13 text columns (2026-08-04) | distinct values = pool size on **all 13**: 95 to 512, where the source had 4,000 to 146,000 | `scripts/e2e/freetext_crosscheck.py` |
| Cost of a larger pool | about 574 s of model service for each column | [2026-07-26 run](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-07-27-ws6-pipeline-shape.md) |
| `identifiers` on `U` + 6 digits, 55 values in the sample, 4,000 draws | more than 1,200 distinct values, all in the source's format | `test_freetext_sampling_fidelity.py` |
| Collisions with the sample in that test | below 2 % | the same test |
| Launches with stored pools, 1M and 10M rows | no vLLM start, 12.6 and 26.4 minutes | the 2026-07-26 link, §11 |

The two launches ran before this flag existed. They show the cost of the pool path.

## Limits

- **The shape sets the keyspace.** A long fixed prefix with few varying digits gives few values.
- **A collision can pass.** `b1_rag` draws the characters again up to 8 times in the same shape. `b2_library` tries 3 times, and each try can pick another shape. When all tries fail, the value lands.
- **Shapes hold no meaning.** Short texts that share a shape count as code-like, because spaces are always fixed. Their words then become random letters.
- **The number of shapes is capped**, at 32 in `b1_rag` and 8 in `b2_library`.

## Check what ran

| Look at | It shows |
| :-- | :-- |
| `freetext_pool_skipped_expandable` in the log | a column that fills shapes and gets no pool (`b1_rag`) |
| `generation_plan`, field `expandable` | the columns that `identifiers` fills from shapes |
| `freetext.distinct_floor` in the post-run probe | a column with too few distinct values |

Code: [`b1_rag/engine.py::_draws_from_expansion`](../../packages/sdfb-core/src/sdfb_core/engines/b1_rag/engine.py), [`b2_library/freetext.py::_generate_fill`](../../packages/sdfb-core/src/sdfb_core/engines/b2_library/freetext.py), [`text_shapes.py`](../../packages/sdfb-core/src/sdfb_core/engines/text_shapes.py).
**Full text:** [this page at v0.14.0](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/v0.14.0/docs/designs/2026-08-05-freetext-expansion-modes.md).
