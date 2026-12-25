# Release v0.14.0

**Date:** 2026-12-22

## Change summary

### Features
- feat(b5_nemo_safe_synthesizer): NeMo Safe Synthesizer fine-tunes a base model once per table inside the job, and the job's vLLM server writes the rows (ADR 0054) (#44)


## Before / after

- **Base:** no integration run landed for this release.
- **Head:** no integration run landed for this release.

Base job: `n/a` · Head job: `n/a`

### Performance

| Metric | Base | Head | Delta |
|---|---|---|---|
| execution_seconds | not measured | not measured | not measured |
| dominant_stage_seconds | not measured | not measured | not measured |
| counter_yielded | not measured | not measured | not measured |
| counter_failed | not measured | not measured | not measured |

### vLLM

| Metric | Base | Head | Delta |
|---|---|---|---|
| vllm_ignition_seconds | not measured | not measured | not measured |
| tokens_per_s | not measured | not measured | not measured |

### Quality

| Metric | Base | Head | Delta |
|---|---|---|---|
| dup_ratio_max | not measured | not measured | not measured |
| top_value_share_max | not measured | not measured | not measured |
| shape_recall_min | not measured | not measured | not measured |
| shape_precision_min | not measured | not measured | not measured |
| copy_fraction_max | not measured | not measured | not measured |
| entropy_gap_max | not measured | not measured | not measured |
| decile_ks_max | not measured | not measured | not measured |


## Charts

![Step time — before vs after](assets/step_time_before_after.png)

![Metric evolution across releases](assets/metric_evolution.png)

_Evolution chart spans 24 prior tagged release(s) plus this one (execution_seconds, lower is better)._

---
_Generated deterministically by `scripts/release/make_release_report.py` — insights layer: `.claude/skills/release-report/SKILL.md`._
