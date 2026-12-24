# Draw a diagram

Source and output share one name in `docs/assets/diagrams/`. Commit both.

## D2: modules, flows, decisions, sequences

```d2
# Claim: each table is fitted once, and generation waits for every fit.
# Code: sdfb_beam/pipeline.py::adapter_branch
...@_style
direction: right

store: "Adapter store\nCloud Storage" {
  class: [gcp; with-icon]
  icon: ../icons/Cloud_Storage-512-color.svg
}
fits: "One branch per table" {
  class: [beam; group]
  a: "orders/FitAdapter" {class: beam}
}
fits -> store: "adapter" {class: flow}
```

The first two comments are required: the claim, and the code to read when the
figure must change. `...@_style` brings the colours, the font sizes and the layout.

| Class | For |
| :-- | :-- |
| `beam` `gcp` `vllm` `nvidia` | a box of that technology |
| `code` | this repository's Python that is not a Beam stage |
| `data` | a value, a file, a decision or an outcome |
| `with-icon` | add it to a box that has an `icon`; the text gets room beside it |
| `group` | add it to a titled box around other boxes |
| `flow` | every arrow |
| `wait` | an arrow that carries no data: a gate or a wait |

- A sequence starts with `layout: sequence`. Group its steps with `shape: edge-group`.
- For panels that do not connect, set `grid-columns: 1` at the top level and
  give each panel one `group`.
- A decision is `shape: diamond` with class `data`. Label its arrows `yes` and `no`.
- An SVG wider than 900 px gets small on a page. Prefer `direction: down` then.

## draw.io: the main architecture figures

Use it when the position of the boxes carries meaning, or when a box needs more
than one icon. Embed each icon as an image from `docs/assets/icons/`: the check
compares the bytes. Use the fills and borders of `_style.d2`.

## Add an icon

1. Take it from the owner's site or media kit. Do not redraw or recolour a mark.
2. Read the owner's terms. If they need an approval, use a neutral Lucide shape.
3. Add it to `docs/assets/icons/icons.yaml` with source, date, terms and SHA-256.

## Look at it

Render, then open the figure at the width of a page, on white and on dark:

```bash
uv run python scripts/doc/render_diagrams.py --fix
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" --headless \
  --screenshot=<scratch>/figure.png --window-size=940,900 \
  "file://$PWD/docs/assets/diagrams/<name>.svg"
```

| You see | Do |
| :-- | :-- |
| An arrow crosses a label | shorten the label, or change `direction` |
| Text touches the icon | add `with-icon`, or set a larger `width` |
| Arrows cross each other | draw one arrow from the group, not one per box |
| Text is smaller than the page's text | remove boxes, or use `direction: down` |
| A fill you did not choose | the box has no class |
