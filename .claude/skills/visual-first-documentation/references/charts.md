# Draw a chart

Load the `dataviz` skill for form, palette and marks. This page holds only what
is specific to this repository.

| Layer | Lives in | Rule |
| :-- | :-- | :-- |
| Raw evidence | `runs/<JOB_ID>/` (ignored by git) | never edited |
| Numbers | `MEASURED` block of `scripts/doc/make_<topic>_figures.py` | the only place a measured number is typed |
| Chart | `docs/designs/assets/<topic>-*.png` | made by the script only |
| Text | the document | cites the chart, repeats no number that is not in it |

- **When a new run replaces an old one**, edit `MEASURED` and run the script.
- **A concept figure** explains a mechanism. Its values live in a `CONCEPT` block,
  with a fixed seed. It has no measured number, and its caption says "Concept figure".
- Search `docs/designs/assets/` before you draw. Link a figure that exists.
- The caption has one sentence for the claim and one for the exact definition.
  It names the code (`module.py::function`).
- Hatch an estimate, and say so in the legend.
- Save at 160 dpi or more.

```bash
uv run --no-sync python3 scripts/doc/make_<topic>_figures.py
```
