---
title: "LLM and Statistical Synthetic Data with Dataflow — Part 4: b1_rag — retrieval that seeds the prompt and never touches a row"
series_index: 4
sources:
  - docs/adr/0005-live-select-reference-data.md
  - docs/adr/0013-distribution-estimator-spine.md
  - docs/adr/0017-custom-rag-layer-over-beam-ml-rag.md
  - docs/adr/0018-parallel-batched-freetext-pools.md
  - docs/adr/0019-rag-population-scoped-to-consumers.md
  - docs/adr/0020-freetext-pools-as-persisted-artifact.md
  - docs/adr/0023-source-domain-pool-rejection.md
  - docs/adr/0024-structured-prompt-constraint-templates.md
  - docs/adr/0028-constraint-router-relational-plan.md
  - docs/adr/0031-joint-fk-key-draws.md
  - docs/adr/0034-generation-throughput-single-barrier-shared-engines.md
  - docs/adr/0048-row-coherent-sampling.md
  - docs/adr/0050-llm-requests-sized-and-observable.md
  - docs/designs/2026-12-04-llm-requests-b1.md
  - packages/sdfb-core/src/sdfb_core/rag/
  - packages/sdfb-core/src/sdfb_core/engines/b1_rag/engine.py
  - packages/sdfb-core/src/sdfb_core/engines/b1_rag/profile.py
  - packages/sdfb-beam/src/sdfb_beam/rag/population.py
  - packages/sdfb-beam/src/sdfb_beam/pipeline.py
  - packages/sdfb-beam/src/sdfb_beam/dofns/generate.py
  - scripts/doc/b1_rag_walkthrough.py
figures:
  - docs/assets/diagrams/rag-branches.svg
  - docs/designs/assets/rag-great-serialization.png
  - docs/designs/assets/embed-cost-evolution.png
  - docs/designs/assets/embedding-geometry-topk.png
  - docs/designs/assets/rag-dense-vectors-3d.png
  - docs/designs/assets/rag-retrieval-sphere.gif
  - docs/assets/diagrams/seed-retrieval.svg
  - docs/designs/assets/rag-setup-cost.png
  - docs/designs/assets/rag-seed-pickers.png
  - docs/designs/assets/rag-seed-budget.png
  - docs/designs/assets/prefix-vs-kcenter-coverage.png
  - docs/assets/diagrams/pool-loop.svg
  - docs/designs/assets/rag-fidelity-originality.png
  - docs/designs/assets/rag-names-pes-map.png
  - docs/designs/assets/rag-names-pes-3d.gif
  - docs/designs/assets/centroid-vs-perquery.png
  - docs/assets/diagrams/sample-digest-keys.svg
  - docs/assets/diagrams/engines-overview.svg
medium_url: null
status: Draft
synced_at_commit: 0c15757
---

# LLM and Statistical Synthetic Data with Dataflow — Part 4: `b1_rag` — retrieval that seeds the prompt and never touches a row

*Self-hosted LLM generation on Apache Beam, Dataflow and BigQuery. This is Part 4
of the series behind the Apache Beam Summit 2025 session "Building Banking
Synthetic Data for a Lakehouse with Gemma".*

Most RAG systems answer a user. This one has no user and no question. It has a table with a
free-text column, and an open-weight model that has never seen that column. Before the
model invents five hundred fictional values, the engine makes one decision: **which eight real
ones may it look at first?**

The short version: **`b1_rag` retrieves once per free-text column, inside a Beam
`DoFn.setup()`, over at most 1,024 vectors in an exact in-memory index. The
retrieved values go into a prompt, never into a row.** The engine checks each value that the model
writes against the sample and the column's source domain before it enters a pool. The
rows then come from NumPy.

The labels are those of Part 2: **the run showed**, **the code now**, and **concept** for a figure
with invented data.

The data examples are the printed output of
[`scripts/doc/b1_rag_walkthrough.py`](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/scripts/doc/b1_rag_walkthrough.py).
The script calls the real functions on a fictitious 96-row table of card transactions. It
runs on a laptop with no GPU and no cloud. The embedder there is a small lexical
stand-in, and the "LLM" is a script. So the *checks* are real, and the *candidates* are not
a model's output.

## Why a `b1_rag` at all

Statistics can reproduce almost everything in a table without a model. They cannot
*invent a plausible merchant name*. For that column you have four options:

- **Resample the observed values.** Perfect fidelity and no originality. It is a leak with good
  statistics.
- **Ask an LLM with no examples.** The model cannot know that a till receipt reads
  `CAFE ARBOL*MADRID`.
- **Ask an LLM per row.** It is about 9,500 times slower than a sampler
  ([Yang et al. 2025](https://arxiv.org/abs/2507.19334)), and it flattens distributions
  ([Sidorenko 2025](https://arxiv.org/abs/2505.02659)).
- **Ask an LLM once per column, with a few well-chosen real examples, and check everything
  that it says.** This is `b1_rag`.

Two disciplines make the last option work. **Retrieval** decides which examples to show, and the choice
matters. Random examples hamper the model
([TabGen-ICL](https://arxiv.org/abs/2502.16414)), and consistently formatted ones help
([EPIC](https://arxiv.org/abs/2404.12404)). **Curation** decides what survives
([CLLM](https://arxiv.org/abs/2312.12112)), because an echoed example is an extraction
([Carlini et al. 2021](https://arxiv.org/abs/2012.07805)).

## Where retrieval sits in the Beam job

*Retrieval happens once per column, inside the `setup()` of the pool branch. The
row path is NumPy, validation and a load job:*

![When nothing is stored for the sample, a population stage embeds rows and values, and a pool stage retrieves eight examples and calls vLLM; the generate stage uses NumPy only](../assets/diagrams/rag-branches.svg)

The **launcher** draws the reference sample and hashes it into the `reference_digest`. It
then asks whether that digest already has chunks and pools. The answers decide which branches the
graph contains:

| Branch | When it runs | What it costs |
|---|---|---|
| population: chunk and embed the sample | `rag_chunks` has nothing for this digest and embedder | one GPU embedding of at most 1,024 rows, and of the distinct free-text values |
| pools: retrieve examples, call the LLM | `freetext_pools` has nothing clean for this digest and model | one embedding, one index, and one LLM ladder per column |
| generate | every run | CPU, Shuffle and BigQuery |

**Side-input barriers** order the branches. The pools wait for the embeddings, and the
generate stage waits for the pools. The engine is built in **`setup()`**, once
per process, and shared.

## Step 1 — Chunking: a row becomes bytes, bytes become identity

A document RAG cuts text by token window. A table has better units, the **row** and the
**cell**, so `rag_chunks` holds two kinds:

- **`row_doc`:** one whole reference row, for the first 1,024 rows of the sample.
- **`free_text_col`:** one *distinct* value of a free-text column, at most 1,024 per column.

An embedder reads text, and a row is not text. [GReaT](https://arxiv.org/abs/2210.06280) has a
simple answer: say the row out loud. Each cell becomes a clause, *column is value*:

*A row becomes a sentence. Every clause keeps the color of its column, a missing
value is written down, and the order is the schema's:*

![GReaT serialization](../designs/assets/rag-great-serialization.png)

**Concept.** The column name travels with the value, so `amount is 4.5` and `shirt is 4`
are different sentences. The bottom half shows where this pipeline leaves the paper. GReaT
shuffles the clauses, because it *trains* a model on them. This pipeline *embeds* them, and
a shuffled sentence would give the same row another vector.

```text
row            : {"txn_id": "T00104", "channel": "pos", "amount": 4.5, "currency": "EUR", "merchant_name": "CAFE ARBOL*MADRID"}
row_doc text   : txn_id is T00104, channel is pos, amount is 4.5, currency is EUR, merchant_name is CAFE ARBOL*MADRID
reference_digest (all 96 rows): 8501fac8020ae56b0bd9b3b54886c77b2bcbcdf4d8a0cb3517f11d1576574a61
row_digest     : cd7e7c765a57e53bd3645f589caadb55ebf7a973a32d39c3e9b600fca5425ac5
chunk_id       : e4046e5727ad957fab2f9d052cd7d5a28cc22d86cd7edccf5cda2a76a15f858f

same row, keys in another order:
  naive str()  : 1d1ea0c2e250a227 vs 0a347edd51ffcb27 (differ)
  row_digest   : cd7e7c765a57e53b vs cd7e7c765a57e53b (identical)
  row_doc text identical: True

chunk_row() -> [(0, 'row_doc'), (1, 'free_text_col')]
deduped value chunk (what the population branch writes):
  chunk_text : CAFE ARBOL*MADRID
  row_digest : dd373607d3b97ea9 … (digest of {column, value} — no row, no PK)
  source_pk  : None  metadata: {'column': 'merchant_name'}
  96 rows -> 81 distinct values to embed (the head literal repeats 16 times)
```

**The engine computes the identity.** `row_digest` is SHA-256 over canonical JSON,
so the order of the keys does not matter. Any worker can recompute it, ask BigQuery for *this
row's* vector, and trust the answer.

**A value chunk carries no row.** Its digest covers `{column, value}`, and its
`source_pk` is `NULL`. That started as a cost decision and also became a privacy one:

*The population once embedded 33,610 chunks on CPU, for 60.8 % of a job's wall clock. About
90 % were duplicates or had no reader:*

![Embedding-phase cost](../designs/assets/embed-cost-evolution.png)

**The run showed**, on 2026-07-25, a chunk for every row and every *occurrence* of a value, while two
GPUs sat idle. **The code now** writes only what a reader needs
([ADR 0019](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0019-rag-population-scoped-to-consumers.md)): the row prefix and the distinct
values. The hatched bars are estimates, and the solid ones are measured.

## Step 2 — Embedding: text becomes a direction

An embedding model maps text to a point in space, so that similar texts land close together
([SBERT](https://arxiv.org/abs/1908.10084)). Here it is
[`bge-small-en-v1.5`](https://huggingface.co/BAAI/bge-small-en-v1.5): 384 dimensions, 33.4M
parameters, MIT license. The weights come from Cloud Storage, once per worker, and the process runs offline.

The engine averages the last hidden state over the tokens and normalizes the result to
length 1. One caveat: bge was trained for `[CLS]` pooling, and its model card says so.
The average has been good enough to pick eight typical values. Nobody has measured here
whether `[CLS]` picks better ones.

*On the unit sphere, the inner product of two vectors is the cosine of their angle. So "similar"
means "small angle":*

![Retrieval geometry](../designs/assets/embedding-geometry-topk.png)

**Concept.** Panel B is the query that `b1_rag` asks. It is not a user's question. It is the **mean
of all the vectors**, and its eight nearest neighbors are the eight most typical items.

In three dimensions instead of 384, a free-text column looks like this:

*Every chunk is a point on a sphere. The centroid's eight neighbors all sit in the main
group, and a k-center walk reaches all five groups:*

![Dense vectors on the sphere](../designs/assets/rag-dense-vectors-3d.png)

The same, in motion:

![Retrieval, animated](../designs/assets/rag-retrieval-sphere.gif)

The lexical stand-in shows the same geometry on a laptop:

```text
'CAFE ARBOL*MADRID' -> 384 floats, L2 norm 1.000
  non-zero components (index, value): [(84, -0.707), (186, -0.707)]
cosine similarity = inner product of unit vectors:
   0.50  'CAFE ARBOL*MADRID' · 'CAFE ARBOL*SEVILLA'
   0.00  'CAFE ARBOL*MADRID' · 'PANADERIA LUZ*MADRID'
   0.00  'CAFE ARBOL*MADRID' · 'METRO NORTE TRAVEL CH'
   0.50  'METRO NORTE TRAVEL CH' · 'TRANVIA SUR TRAVEL CH'
   0.25  'PAYLINK *BLUE FERN YOGA' · 'PAYLINK *TINY ROBOT TOYS'
```

**BigQuery stores one row per chunk,** with the text, the vector and the digests that
address it:

```json
{
  "chunk_id": "b323d3554dc2118d…",
  "source_fqn": "demo.card_transactions",
  "source_pk": null,
  "row_digest": "dd373607d3b97ea9…",
  "reference_digest": "8501fac8020ae56b…",
  "chunk_index": 0,
  "chunk_kind": "free_text_col",
  "chunk_text": "CAFE ARBOL*MADRID",
  "embedder_id": "bge-small-en-v1.5",
  "embedder_version": "v1",
  "embedding": "[… 384 floats, L2 norm 1.0 …]",
  "metadata": "{\"column\": \"merchant_name\"}",
  "created_at": "2026-09-21T00:00:00+00:00"
}
```

That row *is* a real value from the source table. Govern `rag_chunks` like the source. The table only
grows, because every new digest adds rows. Retention is your job.

Part 3 covers how the embedder shares the GPU with vLLM. It uses the card only if 512 MiB is free, and it
moves to the CPU before vLLM measures the free memory.

## Step 3 — FAISS: a matrix, asked a handful of questions

*The index is a matrix of at most 1.5 MB. Persistence, identity and privacy live
in the chunks, not in FAISS:*

![The distinct values of a column become vectors in a FAISS matrix, which picks the eight strings nearest to the centroid for the prompt; text and vectors are stored in rag_chunks](../assets/diagrams/seed-retrieval.svg)

[FAISS](https://github.com/facebookresearch/faiss) can search a billion vectors on GPUs
([Johnson et al. 2017](https://arxiv.org/abs/1702.08734)). Here it holds a thousand, on a CPU. We chose it for
one index type:

- **`IndexFlatIP` is only the vectors, stacked.** A search is one matrix product and a top-k. There
  is nothing to train or tune.
- **It is exact.** FAISS's own
  [guidelines](https://github.com/facebookresearch/faiss/wiki/Guidelines-to-choose-an-index)
  recommend direct computation when you run only a few searches.
- **It is never stored.** The *vectors* are in BigQuery. Each engine build stacks them again.
- **Two exist, and one matters.** Each column stacks its own vectors, asks one question and drops
  the index. That answer seeds the prompt. The index over whole rows is a fallback that cannot fire as
  the engine is wired today.
- **It is deterministic.** A pure-Python fallback with the same contract serves
  when FAISS is not installed.

*Per worker setup, the exact index cost a fraction of a second, reading the vectors
cost seconds, and the LLM cost minutes:*

![Setup cost](../designs/assets/rag-setup-cost.png)

**The run showed** this on 2026-07-26, over 43 engine builds of a 1M-row run. Retrieval was never the
expensive part.

The alternatives are good tools for other workloads:

| Alternative | Choose it when | Here |
|---|---|---|
| [HNSW](https://arxiv.org/abs/1603.09320) | many queries, and approximate is fine | a few queries never pay for the build |
| IVF with [product quantization](https://doi.org/10.1109/TPAMI.2010.57), [ScaNN](https://arxiv.org/abs/1908.10396) | the vectors do not fit in memory | 1.5 MB fits in a CPU cache |
| [Annoy](https://github.com/spotify/annoy) | many processes share one static index | it is cheaper to rebuild |
| [BigQuery `VECTOR_SEARCH`](https://docs.cloud.google.com/bigquery/docs/reference/standard-sql/search_functions#vector_search) | lookups against a large, growing table | a [vector index needs 10 MB](https://docs.cloud.google.com/bigquery/docs/vector-index), so it would scan too |
| a vector database | streaming ingestion and many readers | a second system to operate, for 1,024 vectors |

## Step 4 — Retrieval: eight seeds, three strategies, no query

Classic RAG ranks by *relevance to a query*. `b1_rag` has no query. It wants eight values
that stand for a whole column:

*Six ways to pick eight examples from one column. The pipeline has the bottom three:*

![Seed pickers](../designs/assets/rag-seed-pickers.png)

**Concept.** In the top row, **random** follows the mass. **Query top-k** is useless without a
query. **MMR** ([Carbonell & Goldstein 1998](https://doi.org/10.1145/290941.291025)) still
circles its query. The bottom row is `--pool_seed_strategy`:

| Value | What it picks | Same prompt every round? |
|---|---|---|
| `centroid` (default) | the 8 values nearest the mean: *typical* ones | yes, so the prefix cache works |
| `kcenter` | the most central value, then 7 times the one farthest from all picked: *coverage* | yes |
| `kcenter_rotate` | the same walk from another start each round | no, so it loses most of the cache |

`kcenter` is farthest-point traversal
([Gonzalez 1985](https://doi.org/10.1016/0304-3975(85)90224-5)), which others use to pick training
subsets ([Sener & Savarese 2018](https://arxiv.org/abs/1708.00489)). On the 81 distinct
merchant names of the toy table:

```text
--pool_seed_strategy=centroid
    name*city   CAFE ARBOL*MADRID
    name*city   CAFE ARBOL*VALENCIA
    name*city   CAFE ARBOL*BILBAO
    name*city   CAFE ARBOL*MALAGA
    name*city   CAFE ARBOL*VIGO
    name*city   CAFE PINO*MADRID
    name*city   CAFE PINO*VALENCIA
    name*city   CAFE PINO*BILBAO
    formats reached: ['name*city']

--pool_seed_strategy=kcenter
    name*city   CAFE ARBOL*BILBAO
    name*city   FARMACIA RIO*MADRID
    aggregator  PAYLINK *BLUE FERN YOGA
    web         WWW.NUBEBOOKS.EXAMPLE
    transport   METRO NORTE TRAVEL CH
    web         WWW.OSOTOOLS.EXAMPLE
    name*city   PANADERIA LUZ*MADRID
    name*city   FERRETERIA OSO*MADRID
    formats reached: ['aggregator', 'name*city', 'transport', 'web']
```

`centroid` is the only strategy that has run on Dataflow. A laptop experiment with a local model favors
`kcenter`. On one column of product titles, over three cold builds per embedder, the engine kept 0.82 to
0.85 of the values asked for. With `centroid` it kept 0.55 to 0.71
([design, §12](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/designs/2026-12-04-llm-requests-b1.md)). The
variety of the pool was no higher. The default stays until a Dataflow run confirms it.

**Why eight?**

*Spread examples cover every group of the toy column by k = 5. Typical ones never leave the
main group. Each extra example shows the model one more real value:*

![Seed budget](../designs/assets/rag-seed-budget.png)

**Concept.** Eight is not a theorem. Coverage has leveled off by then, the prompt stays short, and the
model reads only eight real values. The setting is `rag.rag_top_k`. If you change it, the pools are built again.

**Where do the candidates come from?** Normally from the pool branch, which embeds its own 1,024 rows and
picks among their distinct values. The branch does not read `rag_chunks`. Only a generate engine that has to build
a pool itself uses the stored value vectors. To give the pool branch that store is an obvious next change.

Another open question is *which 1,024 rows* to index:

*A prefix follows the mass, and a k-center selection would follow the space. Today the index holds
a prefix:*

![Prefix vs k-center](../designs/assets/prefix-vs-kcenter-coverage.png)

**Concept.** This is a candidate, not a feature. A prefix misses a rare group.

## Step 5 — Augment, generate, and the ladder in one paragraph

The eight strings, never the vectors, go into one prompt per column:

```text
You generate synthetic tabular data.
First identify the exact format of these example values for the column 'merchant_name' (e.g.
UUID, hexadecimal identifier, numeric code, date, timestamp, natural-language text), then generate 32 NEW, distinct, fictitious values in exactly that format.
Never copy an example verbatim.
Examples: ['CAFE ARBOL*MADRID', 'CAFE ARBOL*VALENCIA', 'CAFE ARBOL*BILBAO', 'CAFE ARBOL*MALAGA', 'CAFE ARBOL*VIGO', 'CAFE PINO*MADRID', 'CAFE PINO*VALENCIA', 'CAFE PINO*BILBAO'].
Return JSON {"values": [...]}.
Column constraint: format=short store name as printed on a till receipt; length=8-28; charset=upper-case letters, digits, spaces, dots and asterisks.

680 bytes, sha256 9d6210d43b15ccd1…
```

The engine builds that prompt once and sends it in every round. Part 2 owns the ladder, so here is only its
figure:

![The answer of each vLLM call goes through the checks; a pool that is not full asks again at the next sampling level, and a full pool is stored and feeds the rows](../assets/diagrams/pool-loop.svg)

Give the real checks a scripted reply, and they account for every candidate:

```text
request 1 sampling: {'n': 4, 'temperature': 0.7, 'top_p': None, 'top_k': None, 'max_tokens': 2048}
scripted reply : ['CAFE ROBLE*MADRID', 'CAFE ARBOL*MADRID', 'HELADERIA COPO*CADIZ', 'FARMACIA RIO*MALAGA',
                  'PAYLINK *RED KITE CYCLES', 'TRANVIA ESTE TRAVEL CH', 'merchant_name: CAFE', 'Here are some values!',
                  'BODEGA CLARETE*LOGRONO', 'ZAPATERIA PASO*TOLEDO', 'WWW.ROBLEHOME.EXAMPLE', 'QUESERIA PRADO*OVIEDO']
gate outcome   : parsed 12 | format_rejected 2 | copies 2 | seed echoes 1 | attempts 1
pool           : ['CAFE ROBLE*MADRID', 'HELADERIA COPO*CADIZ', 'PAYLINK *RED KITE CYCLES', 'TRANVIA ESTE TRAVEL CH',
                  'BODEGA CLARETE*LOGRONO', 'ZAPATERIA PASO*TOLEDO', 'WWW.ROBLEHOME.EXAMPLE', 'QUESERIA PRADO*OVIEDO']
```

Two were off-format. Two were copies, of different kinds. `CAFE ARBOL*MADRID` was in the prompt, so it is an
**echo**. `FARMACIA RIO*MALAGA` is a real value that the prompt never showed. That is why the
engine rejects the column's **full source domain**, up to 1M distinct values, and not only the sample
([ADR 0023](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0023-source-domain-pool-rejection.md)). Above that limit the filter switches off, with a
warning.

**The run showed** the need on 2026-08-05. A 1M-row run reported 33 to 99 % verbatim source values on ten columns,
while its summary said `PASSED`. The check knew only the 10k sample. (On mostly empty columns, the probe
overstated it.)

*Fidelity pulls to the right, and originality stops at the wall. A candidate may sit near a real value, never
on one:*

![Fidelity vs originality](../designs/assets/rag-fidelity-originality.png)

**Concept.** The check is **an exact-match wall, not a distance threshold**. `TRANVIA ESTE TRAVEL CH` sits
at 0.75 and enters the pool, because the column should contain operators that do not exist.
Distance to the closest record ([Park et al. 2018](https://arxiv.org/abs/1806.03384)) belongs to the
evaluation of a landed table (Part 10).

## Extra time — PES mode: the same path on a column of names

Merchant names are a polite example. The column that worries a privacy officer is a column of
**names**. So here is the same path in a format that anyone with a PlayStation around 2002 will
recognize. Pro Evolution Soccer had no license for most of its players, so Roberto Carlos took his free
kicks as *Roberto Larcos*. That is a synthetic-data system: real values in, plausible fictional
values out. It is also a *bad* one.

The toy table holds fifty famous Brazilian footballers. The constraint asks for a *fictional Brazilian footballer name with an Irish twist*:

```text
row_doc text   : player_name is Roberto Carlos, shirt is 8
50 distinct names, no clause      -> kind = categorical (re-emitted VERBATIM at source frequency)
50 distinct names, route: "llm"   -> kind = free_text (generated; every real name is rejected)

--pool_seed_strategy=centroid
    Roberto Carlos, Ronaldinho, Robinho, Edilson, Gerson, Carlos Alberto Torres, Emerson, Ricardinho

--pool_seed_strategy=kcenter
    Roberto Carlos, Branco, Garrincha, Zagallo, Dunga, Taffarel, Jorginho, Leonardo

prompt tail    : Examples: ['Roberto Carlos', 'Ronaldinho', 'Robinho', 'Edilson', 'Gerson', 'Carlos Alberto Torres', 'Emerson', 'Ricardinho']. Return JSON {"values": [...]}. Column constraint: format=fictional Brazilian footballer name with an Irish twist, as an unlicensed early-2000s football game would print it; charset=letters and spaces.
gate outcome   : parsed 22 | format_rejected 4 | copies 3 | seed echoes 2

candidate            verdict            nearest real name    cosine
Ronaldinho           COPY - rejected    Ronaldinho             1.00
Roberto Carlos       COPY - rejected    Roberto Carlos         1.00
Cafu                 COPY - rejected    Cafu                   1.00
Roberto Larcos       pooled (rename!)   Roberto Carlos         0.60
Ronarid              pooled (rename!)   Ronaldo                0.50
Naldorinho           pooled (rename!)   Ronaldinho             0.55
Facu                 pooled (rename!)   Falcao                 0.34
Fergalinho           pooled             Robinho                0.32
Oisinaldo            pooled             Ronaldo                0.45
Eoinilson            pooled             Edilson                0.56
Seamus da Silva      pooled             Leonidas da Silva      0.47
Cormac dos Santos    pooled             Djalma Santos          0.51
Padraig Peixoto      pooled             Pele                   0.22
Raphinha Keane       pooled             Robinho                0.27
Rivaldinho Doyle     pooled             Rivaldo                0.51
Thiago Gallagher     pooled             Zagallo                0.28
Ciaran Kelly         pooled (off-style) Cafu                   0.12
Declan Murphy        pooled (off-style) Denilson               0.27
Paddy O'Rivaldo      off-format         Rivaldo                0.53
Neymar O'Shea        off-format         Romario                0.19
RONALDO 9            off-format         Ronaldo                0.89
player_name: Pele    off-format         Pele                   0.53
```

*Fifty real names in embedding space. A copy lands on a real name, a rename lands beside one, and an
invention lands in a family:*

![PES mode](../designs/assets/rag-names-pes-map.png)

**Concept.** The candidates are scripted, and the laptop embedder reads groups of three letters. The map keeps *who sits
next to whom*, not the distances.

*The same names on a globe, one step at a time:*

![PES mode, animated](../designs/assets/rag-names-pes-3d.gif)

This column teaches five things:

- **A short list of names is an enum, and enums are copied.** Fifty distinct strings are under the
  free-text threshold. Without a constraint, the engine repeats the real names at their source frequency. This
  is where `route: "llm"` earns its place.
- **The examples set the style, and the constraint sets the twist.** No example can say "Irish".
  *Fergalinho* needs both.
- **The format check is strict, and it is right.** No source value has an apostrophe, so *Paddy O'Rivaldo* cannot
  land. *Seamus da Silva* passes only because Leônidas da Silva gave the column a lower-case particle. Sorry,
  Paddy.
- **A rename is not a synthesis.** The wall rejects `Ronaldinho` and pools `Roberto Larcos`, `Ronarid` and
  `Facu`. A football fan identifies all three in a second. So the exact-match wall is the
  *floor* of the privacy work, not its ceiling. The cheapest defense is a prompt that leads the model away from the
  examples.
- **No check knows style.** Nothing in *Ciaran Kelly* is Brazilian, and he is the *safest* value in the pool.
  Fidelity is measured after the run.

PES fixed its names with licenses. Synthetic data cannot. It has to be *Fergalinho* from
the start.

## What lands: skew, cardinality, and which values travel together

The whole engine, end to end, on a laptop:

```text
12 generated rows (seed=2026):
  T34673 (novel id) atm    145.98 EUR ZAPATERIA PASO*TOLEDO     <- novel
  T24059 (novel id) ecom   195.94 EUR HELADERIA COPO*CADIZ      <- novel
  T10515 (novel id) ecom   570.28 EUR ZAPATERIA PASO*TOLEDO     <- novel
  T24179 (novel id) atm    344.73 EUR HELADERIA COPO*CADIZ      <- novel
  T49967 (novel id) ecom   130.82 EUR QUESERIA PRADO*OVIEDO     <- novel
  T46121 (novel id) ecom   229.17 EUR ZAPATERIA PASO*TOLEDO     <- novel
  T50074 (novel id) pos    559.35 EUR HELADERIA COPO*CADIZ      <- novel
  T11463 (novel id) pos    109.58 EUR CAFE ROBLE*MADRID         <- novel
  T55636 (novel id) pos    489.93 EUR ATM WITHDRAWAL            <- head literal, re-emitted at its source share
  T17727 (novel id) atm    685.61 EUR ATM WITHDRAWAL            <- head literal, re-emitted at its source share
  T28290 (novel id) pos    552.66 EUR HELADERIA COPO*CADIZ      <- novel
  T65643 (novel id) pos    344.92 EUR WWW.ROBLEHOME.EXAMPLE     <- novel
```

Only one of these columns involved retrieval. `currency` is a constant. `txn_id` comes from a shape, and the
engine draws again when it meets an observed id. `merchant_name` is a **head value** or a draw from the pool:

| The source column has | Route | Cardinality of the output | Skew of the output |
|---|---|---|---|
| few distinct strings, or short codes | categorical | the source's | the source's |
| an identifier shape | shape sampler | grows with the rows | the mix of the source's shapes |
| free text with a dominant literal | head value and pool | the pool and the heads | the head's exact share |
| free text with a long tail | pool | at most 512 | **uniform over the pool** |

A head value holds at least 5 % of the rows and at least 10 occurrences. `ATM WITHDRAWAL` is 16.7 % of the toy
column and returns at 16.7 %. The minimum count is a k-anonymity argument
([Sweeney 2002](https://doi.org/10.1142/S0218488502001648)): a value that many rows share is not an
identity. It is the only real value that this column emits, and it does so on purpose.

**The tail does not keep the source's frequencies.** The engine draws from the pool
uniformly. If a column needs a faithful long tail, give it a `pattern`, not a bigger pool.

**Which values travel together?** The typed columns do. One Gaussian copula links them, and the engine
computes a column that others determine
([ADR 0048](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0048-row-coherent-sampling.md)). A foreign key is one tuple from a parent row. A
pooled value, though, ignores the rest of its row. This idea could change that:

*One global centroid conditions every pool today. One query per cluster would condition
groups:*

![Centroid vs per-query](../designs/assets/centroid-vs-perquery.png)

**Concept.** Cluster the rows, build a pool per cluster, and draw each row's text from its own cluster. The
LLM calls grow with the *clusters*, not with the rows. It is a candidate, not a feature.

## `llm_prompt_constraint` and RAG: both, one, or neither

Does a column with a constraint still need an embedder?

| The column | Route | Examples? | LLM? |
|---|---|---|---|
| holds binary data and has any constraint | byte template | no | no |
| is free text with a `pattern` that can be sampled | pattern sampler | no | no |
| is free text with any other constraint | the ladder | yes | yes |
| is free text with no constraint | the ladder, or a shape before it | yes, on the ladder | yes, on the ladder |
| is a category, identifier or date | its typed route; `route: "llm"` changes that | no | no |

The combination is worth it when neither half is enough. A constraint says what a rule can say: length,
alphabet, a prefix. Examples say what it cannot: that the city follows an asterisk.

## Why not `apache_beam.ml.rag`?

[`apache_beam.ml.rag`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.rag.html) is a
well-shaped package. If your corpus is prose, your ingestion is continuous, and every element needs its own
neighbors, use it. This pipeline kept a few hundred lines of its own
([ADR 0017](https://github.com/albertols/synthetic-llm-dataflow-bigquery/blob/master/docs/adr/0017-custom-rag-layer-over-beam-ml-rag.md)), for reasons of *shape*:

*A document chunk is text with a label. A structured chunk is an address. The same sample gives
the same digest, which is the key of both stores, and the same prompt:*

![The digest of the sample is part of the key of rag_chunks and freetext_pools; the same sample also gives the same eight examples and prompt, so vLLM reuses its prefix](../assets/diagrams/sample-digest-keys.svg)

1. **The chunk is another type.** Its `id` defaults to a random UUID. Here a *worker* must recompute the id
   from the row and find its vector.
2. **The embedding handlers assume a hub or a managed service.** Neither is allowed here.
3. **The read side is inverted.** `Enrichment` looks up each element in a remote store. `b1_rag` retrieves once
   per column, from memory, with a query that is not an element.
4. **The engines must not import Beam,** so that a unit test runs them without a runner.

The identity pays off at the end of the chain. The same rows give the same digest, vectors, examples and
prompt. So [vLLM's prefix cache](https://docs.vllm.ai/en/stable/design/prefix_caching/) serves every
round after the first. Approximate retrieval would break the first link. That, more than speed, is why
the index is exact.

## Attaching and detaching an engine

*Every engine prepares once and then writes many rows. Only the opt-in `b5` calls the model for each
row. The checks and the sinks after them do not change:*

![b1_rag embeds, builds value pools and samples; b2_library fits a sampler, builds value pools and samples; b5 fine-tunes once per table and the model writes every row](../assets/diagrams/engines-overview.svg)

One string selects the engine. `--engine=b1_rag` resolves to a class with three methods: `setup`,
`generate_batch` and `teardown`. An optional one, `generate_for_keys`, serves child tables. The Beam
code never asks which engine it runs.

| | `b1_rag` | `b2_library` |
|---|---|---|
| typed columns | linked by a copula | each on its own |
| examples in the prompt | 8, picked by retrieval | the first 32 observed values |
| pools | at most 512 values, stored per digest | 32 values, per process |
| embedder and index | yes | no |
| where the LLM runs | before the first row | inside the generate stage, on first use |
| pattern sampler | yes | no: the constraint only steers the LLM |

A third engine, `b5_nemo_safe_synthesizer`, adds a stage that fine-tunes the model. If you switch to
`b2_library`, also leave `embedder_uri`, `build_rag_layer` and `build_pool_layer` empty. Otherwise the job
embeds chunks that nobody reads.

## Nuances that did not fit a section

- **Examples first, then parallel ladders.** Hugging Face's fast tokenizers are not thread-safe, so every
  embedding call happens before the first ladder starts.
- **Missing chunks are fine, and a failed query is not.** An empty or partial read means "embed locally". An
  error from the chunk store fails `setup()`. The pool store ignores its own errors and builds.

## What to remember

1. **RAG here has no query.** It answers "which eight real values may the model see".
2. **Retrieval runs once per column.** The row path never touches an index.
3. **The vectors are stored, and the index is not.**
4. **Only strings reach the LLM,** and a value of the source domain does not enter a pool.
5. **Heads keep the skew, and pools supply the meaning.**
6. **A rename is not a synthesis.** The wall is the floor. The prompt and the evaluation do the rest.

## Where this goes next

Part 5 opens the other engine, `b2_library`. Part 8 returns to the math behind the 10k sample, and
Part 10 judges a landed table by distance.

Do you run RAG on Beam? Do you know why averaging should lose to `[CLS]` on short strings? Tell me in the
comments. Three experiments are open: the seed strategies on Dataflow, k-center selection of the indexed rows, and
pools per cluster.

## References

**Retrieval and embeddings**

- Lewis et al. — *Retrieval-Augmented Generation for Knowledge-Intensive NLP Tasks*, NeurIPS 2020 —
  [arXiv 2005.11401](https://arxiv.org/abs/2005.11401).
- Reimers & Gurevych — *Sentence-BERT*, EMNLP 2019 — [arXiv 1908.10084](https://arxiv.org/abs/1908.10084).
- Xiao et al. — *C-Pack*, SIGIR 2024 — [arXiv 2309.07597](https://arxiv.org/abs/2309.07597).
- Johnson, Douze, Jégou — *Billion-scale similarity search with GPUs* — [arXiv 1702.08734](https://arxiv.org/abs/1702.08734).
- Douze et al. — *The Faiss library*, 2024 — [arXiv 2401.08281](https://arxiv.org/abs/2401.08281).
- Gonzalez — *Clustering to minimize the maximum intercluster distance*, TCS 1985 —
  [doi 10.1016/0304-3975(85)90224-5](https://doi.org/10.1016/0304-3975(85)90224-5).
- Sener & Savarese — *A Core-Set Approach*, ICLR 2018 — [arXiv 1708.00489](https://arxiv.org/abs/1708.00489).
- Carbonell & Goldstein — *MMR*, SIGIR 1998 — [doi 10.1145/290941.291025](https://doi.org/10.1145/290941.291025).

**LLMs for tabular synthesis**

- Borisov et al. — GReaT, ICLR 2023 — [arXiv 2210.06280](https://arxiv.org/abs/2210.06280).
- Xu et al. — *Why LLMs Are Bad at Synthetic Table Generation*, 2024 — [arXiv 2406.14541](https://arxiv.org/abs/2406.14541).
  It argues against shuffled columns.
- Fang et al. — TabGen-ICL, 2025 — [arXiv 2502.16414](https://arxiv.org/abs/2502.16414).
- Kim et al. — EPIC, NeurIPS 2024 — [arXiv 2404.12404](https://arxiv.org/abs/2404.12404).
- Seedat et al. — CLLM, ICML 2024 — [arXiv 2312.12112](https://arxiv.org/abs/2312.12112).
- Nguyen et al. — FASTGEN, 2025 — [arXiv 2507.15839](https://arxiv.org/abs/2507.15839).
- Yang et al. — *Doubling Your Data in Minutes*, 2025 — [arXiv 2507.19334](https://arxiv.org/abs/2507.19334).
- Sidorenko — *A Note on Statistically Accurate Tabular Data Generation*, 2025 —
  [arXiv 2505.02659](https://arxiv.org/abs/2505.02659).

**Privacy**

- Carlini et al. — *Extracting Training Data from Large Language Models*, USENIX Security 2021 —
  [arXiv 2012.07805](https://arxiv.org/abs/2012.07805).
- Park et al. — table-GAN, VLDB 2018 — [arXiv 1806.03384](https://arxiv.org/abs/1806.03384).
- Sweeney — *k-anonymity*, 2002 — [doi 10.1142/S0218488502001648](https://doi.org/10.1142/S0218488502001648).

**Apache Beam and BigQuery**

- Apache Beam — [`apache_beam.ml.rag`](https://beam.apache.org/releases/pydoc/current/apache_beam.ml.rag.html)
  · [Enrichment transform](https://beam.apache.org/documentation/transforms/python/elementwise/enrichment/).
- BigQuery — [vector indexes](https://docs.cloud.google.com/bigquery/docs/vector-index).

---

*Provenance (dropped on Medium): sources and figures are in the front-matter. Claims about the
code were verified at commit `0c15757`, and the data examples are the walkthrough's output there. The
section on names uses the public names of famous footballers in place of personal data. The renames
were written for this article. Pro Evolution Soccer is a trademark of Konami. The numbers of a generated
figure are typed once, in the `MEASURED` block of its `scripts/doc/` script. Beam facts were checked
against 2.76.0. The Apache Beam firefly mascot is © the Apache Software Foundation
(beam.apache.org/community/mascot/) and identifies Apache Beam. The GCP product icons are Google's official
diagram set. External links retrieved 2026-09-21.*
