# Synthetic Platform: branding

**Claim: the GUI has its own brand, dark with Beam orange and GCP blue. A deployment can add another one as a pack.** A pack changes surfaces, text and accents. It never changes the product's name, its mark or the chart colours.

## Name and mark

- **The product is Synthetic Platform.** Never use a name that suggests an Apache, Google or Orange product.
- **The mark is original:** a solid circle for the real sample, and a dashed twin for its synthetic copy (`apps/web/src/app/ProductMark.tsx`, `apps/web/public/favicon.svg`).
- **The CONFIG amp is original too:** a neutral dark console with text labels on its knobs. It does not copy the trade dress of Orange Amps: no legends with only pictograms, no orange tolex, no crest, wordmark or slogan.

### Third-party marks only identify

Each mark names its own owner and nothing else. Show it unaltered: no new colours, no crop, no distortion. Keep it apart from the product's mark and name. [Attribution](ATTRIBUTION.md) has the files, the sources and the terms.

| Mark                              | Where it may appear                                                                                     |
| :-------------------------------- | :------------------------------------------------------------------------------------------------------ |
| Apache Beam™ name, firefly mascot | only to identify Apache Beam, with the ™ notice in the footer; the mascot never stands for this product |
| Apache Beam logo                  | only as a link to <https://beam.apache.org/>: the top bar and the INTRO pipeline strip                  |
| Google Cloud icons                | only in diagrams: the repository's figures and the INTRO strip                                          |
| Dataflow                          | as text in the top bar                                                                                  |
| vLLM logo                         | the GPU stage of the INTRO strip                                                                        |
| the logo of a pack                | beside the product name, after a divider                                                                |

## Brands and modes

The palette button of the top bar has two independent choices, stored in the browser. Below 1180 px it is under "More".

| Choice    | Values                                      | On `<html>`  |
| :-------- | :------------------------------------------ | :----------- |
| **brand** | `beam-dataflow`, and each pack of the build | `data-brand` |
| **mode**  | dark, light, or the system's                | `data-theme` |

- `tokens.css` holds the tokens of `beam-dataflow`. A pack overrides some of them, for each mode.
- The build checks the packs and writes their list and tokens into `index.html`.
- `public/theme-init.js` sets both attributes before the first paint, so the default brand never flashes.

### The default brand

The first row that applies gives the default:

| Order | At build time                  | Default                                  |
| ----: | :----------------------------- | :--------------------------------------- |
|     1 | `VITE_DEFAULT_BRAND` is set    | that pack; an unknown id fails the build |
|     2 | one pack has `"default": true` | that pack; two or more fail the build    |
|     3 | neither                        | `beam-dataflow`                          |

The brand that a reader chose wins over the default. If the build no longer has that brand, the reader sees the default.

### Brand packs

A pack is a folder with `brand.json` and its logo files. **Put your own in `apps/web/src/brands/local/<id>/`:** git ignores it, so your brand never reaches the repository. The committed packs are in `apps/web/src/brands/<id>/`.

| Key          | Required | What                                                                                                        |
| :----------- | :------- | :---------------------------------------------------------------------------------------------------------- |
| `id`         | yes      | the name of the folder: lower-case letters, digits and hyphens, 40 characters at most                       |
| `name`       | yes      | the text in the menu and beside the logo, 40 characters at most                                             |
| `default`    | no       | `true` makes it the default brand of the build                                                              |
| `themeColor` | yes      | `{ "dark": "#rrggbb", "light": "#rrggbb" }`, the browser's `theme-color`                                    |
| `logo`       | no       | `{ "light": file, "dark": file, "plate"?: "#rrggbb", "wordmark"?: true }`: SVG, PNG or WebP, 64 KiB at most |
| `tokens`     | no       | `{ "dark": { "--token": colour }, "light": { … } }`: the page tokens it overrides                           |
| `nav`        | no       | the same shape, for the top bar only                                                                        |

- **Colours** are `#rrggbb` or `rgb(r g b / a)`.
- **What a pack may override:** surfaces, text, accent, links, the focus ring, the frame of a chart and `--nav-bg`, the top bar. The lists are `PAGE_TOKENS` and `NAV_TOKENS` in `apps/web/src/brands/types.ts`. The build refuses anything else.
- **What every brand shares:** the chart slots, the colour ramps, the status hues, and Beam orange (`--beam`) for the Beam stages.
- **`plate`** puts a colour behind a logo that was drawn for a light background. **`wordmark: true`** hides the name when the logo spells it.
- **An SVG logo** with a script, an event handler or an external reference is refused.
- **`$comment`** is ignored.

An invented example, shortened from `apps/web/src/test/fixtures/brands/acme/brand.json`:

```json
{
  "id": "acme",
  "name": "Acme Analytics",
  "default": true,
  "logo": { "light": "acme-on-dark.svg", "dark": "acme-on-dark.svg" },
  "themeColor": { "dark": "#0f1d1d", "light": "#0f3b3a" },
  "tokens": {
    "light": { "--bg": "#f3f6f6", "--accent": "#0f766e", "--accent-fg": "#ffffff", "--nav-bg": "#0f3b3a" },
    "dark": { "--bg": "#0a1414", "--accent": "#2fbfad", "--accent-fg": "#0a1414", "--nav-bg": "#0f1d1d" }
  },
  "nav": { "light": { "--text-1": "#ffffff", "--text-2": "#d2e4e2", "--focus-ring": "#5fd3c4" } }
}
```

To add your own brand:

1. Create `apps/web/src/brands/local/<id>/` with `brand.json`, the logo files, and a note on their source and terms.
2. Run `npm test`. A wrong pack fails there, and so does a colour below a ratio in the next table. The message names the token and the ratio.
3. Make it the default: set `"default": true`, or build with `VITE_DEFAULT_BRAND=<id> npm run build`. An `apps/web/.env` file works too.
4. Build and start as usual: `npm run build && npm start`, or the `Dockerfile`.

### Contrast for every pack

`src/brands/brandContrast.test.ts` computes these ratios for each pack on the machine, in both modes (WCAG 2.2 AA):

| Check                                                                                                     | Minimum |
| :-------------------------------------------------------------------------------------------------------- | ------: |
| `--text-1/2/3` on the page and `--surface-1/2/3`                                                          | 4.5 : 1 |
| accent, link, CPU, GPU, Beam and status text on the page and `--surface-1/2`                              | 4.5 : 1 |
| the same text on its own tint, over the same three: `--accent-soft`, `--info-soft`, or 14 % of its colour | 4.5 : 1 |
| `--accent-fg` on `--accent`, the label of a button                                                        | 4.5 : 1 |
| the text of the top bar on the bar and on its `--surface-3`; its link on `--info-soft`                    | 4.5 : 1 |
| `--status-serious-text` on the bar's `--surface-3`                                                        | 4.5 : 1 |
| `--control-border` on the page and `--surface-1/2`                                                        |   3 : 1 |
| `--focus-ring` there, on `--surface-3` and on the bar                                                     |   3 : 1 |

A chart slot can be below 3 : 1 on the chart surface of a pack, as in light mode here. The "View data" table then has the values. `e2e/brand.spec.ts` also runs axe on INTRO and EVALUATION, in each brand and mode of the build.

## Palette (tokens: `apps/web/src/styles/tokens.css`)

These are the tokens of `beam-dataflow`. Its hues are Beam orange `#eb6834`, GCP blue `#2a78d6`, aqua `#1baf7a` (CPU, healthy), purple `#7a3fd1` (GPU) and slate `#6b7280`.

### Dark (default)

| Token                       | Hex                               | Contrast (on surface-1 `#12151b`) | Use                                                                |
| :-------------------------- | :-------------------------------- | --------------------------------: | :----------------------------------------------------------------- |
| `--bg`                      | `#0b0d12`                         |                                 — | page                                                               |
| `--surface-1/2/3`           | `#12151b` / `#181c24` / `#20252f` |                                 — | cards / popovers / hover                                           |
| `--text-1`                  | `#f2f4f7`                         |                              16.6 | primary text                                                       |
| `--text-2`                  | `#b8bfcc`                         |                               9.9 | secondary text                                                     |
| `--text-3`                  | `#939aa7`                         |            6.5 (5.4 on surface-3) | muted text, axis labels                                            |
| `--accent`                  | `#eb6834`                         |                               5.7 | primary action, focus, active tab (fills, rings)                   |
| `--accent-text`             | `#f07a4a`                         |                               6.6 | orange text; 5.1 on `--accent-soft` (its 14 % tint) over surface-2 |
| `--accent-fg` on `--accent` | `#0b0d12`                         |                               6.1 | text on orange buttons                                             |
| `--link`                    | `#6da7ec`                         |                               7.3 | links                                                              |
| `--control-border`          | `#737b8d`                         |            4.3 (4.0 on surface-2) | input boundaries (WCAG 1.4.11)                                     |
| `--gpu-text`                | `#a37ae6`                         |                               5.6 | GPU labels (`--gpu` `#7a3fd1` is for marks, 3.0)                   |
| `--status-good`             | `#1baf7a`                         |                               6.5 | good (icon + label)                                                |
| `--status-warn`             | `#fab219`                         |                              10.0 | warning                                                            |
| `--status-serious`          | `#ec835a`                         |                               6.9 | serious                                                            |
| `--status-critical-text`    | `#f07373`                         |                               6.4 | critical text (`--status-critical` `#d03b3b` for marks, 3.8)       |

### Light (accessibility toggle)

| Token                                        | Hex                                           | Contrast (on surface-1 `#fcfcfb`) |
| :------------------------------------------- | :-------------------------------------------- | --------------------------------: |
| `--text-1/2/3`                               | `#0b0d12` / `#454b57` / `#5d6470`             |                  18.9 / 8.5 / 5.8 |
| `--accent-text`                              | `#9c3d18`                                     |                               6.6 |
| `--link`                                     | `#1c5cab`                                     |                               6.5 |
| `--control-border`                           | `#7d8492`                                     |                               3.7 |
| status text good / warn / serious / critical | `#0d6e4b` / `#8a5a00` / `#a3401a` / `#b42b2b` |             6.1 / 5.8 / 6.2 / 6.2 |

Status text also has 4.6 : 1 or more on its own 10–14 % tint, in both modes. The tint is what the text of a pill or a callout sits on.

The ratios are WCAG 2.x relative-luminance ratios, computed on 2026-09-28. These two tables are their only home. `apps/web/src/styles/branding.contrast.test.ts` computes each one again and fails when a colour change makes a number wrong.

### Chart palette

The categorical slots have a **fixed order**:

|      Slot | Dark      | Light     |
| --------: | :-------- | :-------- |
|    1 blue | `#3987e5` | `#2a78d6` |
|  2 orange | `#d95926` | `#eb6834` |
|    3 aqua | `#1baf7a` | `#1baf7a` |
|  4 yellow | `#c98500` | `#eda100` |
| 5 magenta | `#d55181` | `#e87ba4` |
|   6 green | `#008300` | `#008300` |
|  7 purple | `#7a3fd1` | `#7a3fd1` |
|     8 red | `#e66767` | `#e34948` |

`validate_palette.js`, from the dataviz skill, checked them (adjacent pairs, Machado 2009 simulation of colour blindness):

| Check                                                | Result                                                                                                    |
| :--------------------------------------------------- | :-------------------------------------------------------------------------------------------------------- |
| dark on `#12151b`                                    | all checks pass: worst adjacent CVD ΔE 9.3 (aqua and orange), normal-vision ΔE ≥ 19.3, every slot ≥ 3 : 1 |
| light on `#fcfcfb`                                   | pass, with a contrast warning: aqua, yellow and magenta are below 3 : 1                                   |
| `--pairs all`, for scatter plots and small multiples | the first **three** slots pass (worst CVD ΔE 9.3, normal-vision 22.4)                                     |

- **In light mode the "View data" table is mandatory,** because three slots are below 3 : 1.
- **Past three slots** in a scatter plot, use "Other" or small multiples.
- **Charts use `#d95926` in dark mode.** Beam orange is just above the lightness band there (L 0.671 against 0.67). The rest of the page keeps `#eb6834`.
- **Aqua is both "good" and slot 3,** so one chart never uses both ([UX, Charts](docs/UX.md#charts--chartframe)).

## Type

The fonts are **Inter Variable** (text) and **JetBrains Mono Variable** (code, ids, tab labels). Both are open fonts, served by the GUI itself. Use proportional figures for a number on its own, and `tabular-nums` in tables and axes.
