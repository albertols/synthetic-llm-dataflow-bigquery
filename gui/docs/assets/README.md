# GUI screenshots: where they come from

**Every PNG here is a crop of a screenshot that the GUI's own Playwright tests took, in mock mode, from invented data.** Nothing is edited by hand. [The GUI README](../../README.md) and [UX](../UX.md#adjusted-keys-adr-0038) show them.

## Files

| File                                | Captured by (test → file)                                  | Crop box (px)     | Captured at     | Shows                                                                                                  |
| :---------------------------------- | :--------------------------------------------------------- | :---------------- | :-------------- | :----------------------------------------------------------------------------------------------------- |
| `evaluation-run-1440.png`           | `evaluation.spec.ts` → `evaluation-run-1440.png`           | 0, 0, 1440, 1650  | `8d06292`       | the run view of `eval-0039`: header, tables in scope, the model summary card, scorecards               |
| `evaluation-compare-1440.png`       | `evaluation.spec.ts` → `evaluation-compare-1440.png`       | 0, 0, 1440, 1750  | `8d06292`       | `eval-0005` · `eval-0035` · `eval-0037` compared, with the "not directly comparable" notice            |
| `evaluation-run-390.png`            | `evaluation.spec.ts` (mobile) → `evaluation-run-390.png`   | 0, 0, 780, 3205   | `8d06292`       | the same run view at phone width, down to the model summary card                                       |
| `evaluation-adjusted-keys-1440.png` | `evaluation.spec.ts` → `evaluation-adjusted-keys-1440.png` | — (element shot)  | `9babc22`       | the adjusted-keys strip of `eval-0041` (Relational tab): source share, tolerance, synthetic share      |
| `intro-1440.png`                    | `intro.spec.ts` → `intro-1440-dark-hero.png`               | — (viewport shot) | `8d06292`       | the INTRO hero and the nine-step pipeline tour                                                         |
| `rag-explorer-1440.png`             | `rag.spec.ts` → `rag-explorer-3d-1440.png`                 | — (element shot)  | `52c1eb6`       | the 3-D vector space after the query "country is Brasil,"                                              |
| `config-amp-1440.png`               | `config.spec.ts` → `config-amp-1440.png`                   | 0, 0, 1440, 1400  | `52c1eb6`       | the Pipeline amp: meter bridge, SAMPLING and GENERATION channels                                       |
| `config-scenario-1440.png`          | `config.spec.ts` → `config-scenario-90m-1440.png`          | 0, 0, 1440, 2310  | `52c1eb6`       | the scenario calculator on the 90M-from-1M preset, the fidelity maths and a "Docs differ" note         |
| `finetuning-adapters-1440.png`      | `finetuning.spec.ts` → `finetuning-adapters-1440.png`      | 0, 0, 1440, 1330  | after `8d6a0d6` | an engine's adapters: the tiles, the list of nine adapters, steps done against steps planned           |
| `finetuning-adapter-1440.png`       | `finetuning.spec.ts` → `finetuning-adapter-1440.png`       | 0, 0, 1440, 1420  | after `8d6a0d6` | one adapter that the time cap cut: the notice, the loss curve with the steps not run, fit, shape, card |
| `finetuning-job-1440.png`           | `finetuning.spec.ts` → `finetuning-job-1440.png`           | 0, 0, 1440, 1385  | after `8d6a0d6` | one job of five tables: its phases, what it did about each adapter, the requests by table              |

**The older files show an older mock.** The mock now has 60 evaluations and the catalogue 81 metrics. `intro-1440.png` shows 43 and 79.

## How they were made

| Captured at     | Date       | Branch                            |
| :-------------- | :--------- | :-------------------------------- |
| `52c1eb6`       | 2026-10-07 | `interim-evaluation-and-gui`      |
| `9babc22`       | 2026-10-13 | `task/gui-adr0038-adjustments`    |
| `8d06292`       | 2026-10-22 | `feat/config-record-model-launch` |
| after `8d6a0d6` | 2026-12-18 | `feat/fine-tuning-telemetry`      |

Each time, Playwright 1.63.0 drove the installed Google Chrome 150 (`channel: "chrome"`) in the dark colour scheme:

```bash
cd gui
npm ci && npm run build
GUI_SHOTS_DIR=/path/to/scratch npx playwright test -g screenshots --workers=2
```

- **The tests** are the `screenshots of …` tests in `e2e/`. They skip without `GUI_SHOTS_DIR`.
- **The data** comes from `packages/mock`, through the real BFF with `DATA_SOURCE=mock`. Nothing reads BigQuery.
- **The sizes** are 1440 × 900 at scale 1 for `desktop`, and 390 × 844 at scale 2 for `mobile`. So a mobile PNG is 780 px wide.
- **The crop** uses Pillow, with a palette of 256 colours and no dithering:

```python
from PIL import Image
im = Image.open(src).convert("RGB").crop(box)  # box = (left, top, right, bottom); none for a full frame
im.quantize(colors=256, method=Image.Quantize.MEDIANCUT, dither=Image.Dither.NONE).save(out, optimize=True)
```

## What is on screen

- The numbers in `evaluation-adjusted-keys-1440.png` are the mock's, from the `LAUNCH` block of [`adjusted.ts`](../../packages/mock/src/adjusted.ts).
- The CONFIG crops show knob values from the commit on the amp (`values from the code at …`), not from the capture commit.
- The top bar shows the Apache Beam logo and the Dataflow name in the `8d06292` files. The INTRO strip shows the Beam and vLLM logos and two Google Cloud icons, BigQuery and Data Analytics. [Attribution](../../ATTRIBUTION.md) covers them.
- The `finetuning-*` files show five invented launches from [`finetuning.ts`](../../packages/mock/src/finetuning.ts). Their steps, losses and tokens follow the rules in that file and are not measurements. The base model's card is the real entry of the compatibility registry. [The design document](../../../docs/designs/2026-12-17-fine-tuning-telemetry.md) has what real launches showed.
- No crop has the footer or the Beam mascot.

## Take one again

Do it when a view changes shape. Run the command above and crop with the same box. If the layout moved, change the box and update the table. Keep each file under 300 KB.
