# Glossary

The terms as this project uses them. The design behind them is in [`DESIGN.md`](DESIGN.md).

## Data and generation

| Term | Meaning |
| :-- | :-- |
| **Source table** | The real BigQuery table to imitate. The job copies a bounded sample of it, and measures the whole table with aggregate queries. |
| **Reference sample** | The first rows of the source in a fixed hash order, 10,000 by default. |
| **Reference digest** | The SHA-256 of the sample. It is in the key of every stored artifact and in every summary row. |
| **Landing table** | The BigQuery table that receives the synthetic rows. |
| **Generation plan** | One log line per run with the strategy of each column. |
| **Free-text column** | Text with many distinct values. The LLM writes its values. |
| **Pool** | The set of values the LLM wrote for one column. Rows draw from it, and later runs reuse it. |
| **Pool ladder** | The rounds of requests that fill a pool, each with a wider sampling level. |
| **Pool starvation** | A pool too small for the column, so the synthetic table repeats its values. |
| **Guided JSON** | vLLM limits each token so that the answer matches a JSON schema. |
| **Prefix caching** | vLLM reuses its work for a prompt that starts with the same bytes. |
| **Constraint router** | The code that decides if sampling can satisfy a column rule or the prompt must carry it. |
| **Identity column** | A column with a unique value per row, such as a UUID. The value is a hash of the run, the batch and the row. |
| **Sentinel value** | A placeholder such as year 9999. The engine keeps its frequency and leaves it out of the range. |
| **Similarity** | A setting from 0 to 1. `b2_library` maps it to sampling temperatures. `b1_rag` uses it only for dates and times. |
| **Embedding** | A vector of 384 numbers that stands for a row or a value. |
| **RAG** | Retrieval-augmented generation: the prompt holds examples that a vector search found. |

## Related tables

| Term | Meaning |
| :-- | :-- |
| **Relationship model** | The YAML files in `config/relationships/` that declare tables, keys and edges. |
| **Relationship card** | The log block that shows the keys a run enforces. |
| **Component** | Tables connected by edges. One job generates a whole component. |
| **Driving edge** | The edge whose parent keys become the rows of the child. |
| **Edge role** | `driving`, `implied`, `conditional`, `independent` or `external` ([DESIGN §4.2](DESIGN.md#42-several-parents-every-edge-gets-a-role)). |
| **Fan-out** | The number of children per parent key, measured on the full source. |
| **Cell table** | The key values that complete a child's primary key inside one parent key. |
| **Joint key draw** | A draw of a whole parent key, not of one column at a time. |
| **IPF** | Iterative proportional fitting: weights that keep each column's distribution in a joint draw. |
| **Orphan** | A child row whose foreign key has no parent. It goes to the DLQ as `fk.orphan`. |
| **`fk.unmatched`** | A driving key that a conditional parent cannot complete. The job drops it before it generates the row. |
| **Model adjustment** | The launch drops a declared primary key that is not unique in the source, for that run only. |

## Validation and evaluation

| Term | Meaning |
| :-- | :-- |
| **DLQ** | The dead-letter queue: the table `synthetic_data_quality.dlq`, one row per rejection with its rule. |
| **Blocker gate** | The check that fails the job when too many rows break a blocker rule. |
| **Fidelity** | How close the statistics of the synthetic data are to the source. |
| **Memorization** | Synthetic data that repeats real rows or values. |
| **Copy ratio** | The share of a column's synthetic values that also exist in the source. The post-run probes measure it. |
| **Holdout** | Source rows that the generator never saw. |
| **Memorization lift** | Matches with the reference sample, divided by matches with an equal holdout. A value of 1 is chance. |
| **Exposure set** | The reference rows that could reach a prompt: the first 1,024 by default. |
| **Baseline** | The score that a perfect copy of the reference sample would get. |
| **Noise floor** | The sampling noise of a metric at its number of rows. |
| **Matched n** | The same number of rows on both sides of a metric that depends on size. |
| **DCR, NNDR** | Distance to the closest record, and the ratio of the two nearest distances. Low values mean rows close to real ones. |
| **PSI** | Population stability index: how far a distribution moved between two tables. |

## Statistics

| Term | Meaning |
| :-- | :-- |
| **`source_table_stats`** | The stored profile of each source column: entropy, deciles, NULL share, dates. |
| **Stats tier** | `--source_stats=sample` profiles the sample. `exact` adds one aggregate query on the full table. |
| **Entropy** | `H = −Σ p·log₂ p`: how evenly the values spread. `entropy_norm` divides it by `log₂(distinct)`, so 1 is uniform. |
| **`top1_share`** | The share of rows with the most frequent value. |
| **Mode collapse** | A synthetic column with far less entropy than its source. |
| **Decile vector** | The 11 values that cut a column into ten equal parts. |
| **Inverse transform sampling** | Draw a uniform number and map it through the inverse CDF, so values land where the source is dense. |
| **HyperLogLog++** | The sketch behind `APPROX_COUNT_DISTINCT`: it estimates distinct counts in one scan. |
| **DKW bound** | The Dvoretzky–Kiefer–Wolfowitz inequality. A sample of 10,000 rows gives each fraction to about ±1.4 points at 95 % confidence, whatever the table size. It says nothing about distinct counts. |

The sources for the statistical methods are in [ADR 0022](adr/0022-stats-driven-generation.md).
