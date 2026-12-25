# Deploy workflows

How a deployment builds the image, the Flex Template and the Composer files. These GitHub
workflows live in the deployment, not in this repository, so this page lists what they
must do. For a personal project, the scripts in
[`public_cloud/deploy/gcp/`](../public_cloud/deploy/gcp/README.md) do the same work.

![Workflow 1 builds the worker image and, for b5, a second image on top; workflow 2 points the Flex Template at the image; workflow 3 fills one overlay file and imports four files into the Composer folder](assets/diagrams/deploy-workflows.svg)

| Workflow | Builds | From |
| :-- | :-- | :-- |
| 1, `1_build_python_beam.yaml` | the one image for launcher and workers | `docker/Dockerfile` |
| 2, `2_deploy_flex_template_python_beam.yaml` | `sdfb-<version>-template.json` | that image and `docker/flex_template_metadata.json` |
| 3, `3_import_dag.yaml` | the generation DAG's four files | `composer/`, `config/generator.yaml` |
| 3e, `3_import_eval_dag.yaml` (optional) | the standalone evaluation DAG | `composer/evaluation_framework.py` |

**Run them in this order, from one commit.** An older template refuses parameters that a
newer DAG passes. For a release, build from the release tag: only that commit carries the
new version number.

## One version number

`GENERATOR_VERSION_BASE` in `packages/sdfb-core/src/sdfb_core/version.py` names the image,
the template and the DAGs ([ADR 0044](adr/0044-generation-record.md)). All four workflows
read it with the same line:

```bash
VER=$(grep -m1 '^GENERATOR_VERSION_BASE' packages/sdfb-core/src/sdfb_core/version.py | sed -E 's/.*"([^"]+)".*/\1/')
```

| Workflow | Change |
| :-- | :-- |
| 1 | Set `GENERATOR_VERSION` from that line, and use it as `RELEASE_VERSION` in a release build. Keep `PROJECT_VERSION` for the wheel. |
| 1 | Add `--build-arg SDFB_BUILD_BRANCH_ARG=${GITHUB_REF_NAME}` to `docker build`, after `GIT_COMMIT_ARG`. |
| 2, 3 and 3e | Use that line in place of the one that reads `packages/sdfb-beam/pyproject.toml`. |

Change all four together. With only 1 and 2 changed, a release DAG points at a template
that no build writes.

## Workflow 3: import the generation DAG

One DAG launches one table, a group of related tables or a whole model
([ADR 0045](adr/0045-whole-model-launches.md)). It reads its settings from two files in
its own folder, so the workflow never edits the DAG.

| File in the DAGs folder | Source | What the workflow does |
| :-- | :-- | :-- |
| `sdfb_batches.py` | `composer/sdfb_batches.py` | copies it |
| `generator.yaml` | `config/generator.yaml` | copies the file behind the link, byte for byte |
| `sdfb_env.yaml` | `composer/sdfb_env.yaml` | fills its 19 markers with `sed` |
| `synthetic_beam_bigquery.py` | `composer/synthetic_beam_bigquery.py` | copies it, **last** |

The DAG goes last, because Composer parses it as soon as it lands.

```bash
OUT=dags_out && mkdir -p "$OUT"
cp composer/synthetic_beam_bigquery.py composer/sdfb_batches.py composer/sdfb_env.yaml "$OUT/"
cp -L config/generator.yaml "$OUT/generator.yaml"      # the file, not the symlink
sed -i <one -e per marker> "$OUT/sdfb_env.yaml"
if grep -nE '\{\{[A-Z_]+\}\}' "$OUT/sdfb_env.yaml"; then echo "unfilled marker"; exit 1; fi
if grep -nE 'relationships_uri: ""' "$OUT/sdfb_env.yaml"; then echo "empty SDFB_RELATIONSHIPS_URI"; exit 1; fi
python3 -c 'import sys; sys.path.insert(0, sys.argv[1]); import sdfb_batches as b; d = b.param_defaults(b.load_layers(sys.argv[1])); print(d["table_fqn"], d["gpu"], d["engine"], d["write_disposition"], d["relationships_uri"], d["max_parallel_jobs"])' "$OUT"
for f in sdfb_batches.py generator.yaml sdfb_env.yaml synthetic_beam_bigquery.py; do
  gcloud composer environments storage dags import \
    --environment="$COMPOSER_ENV" --location="$REGION" --source="$OUT/$f"
done
```

The `python3` line prints the defaults that the DAG will show. It fails when the overlay
has an unknown key, broken YAML or an empty relationship model. It needs PyYAML.

- **To test the DAG before you import it**, run `scripts/composer/check_dags.py`. It loads the
  folder in a real Airflow, with every Google call replaced.
- **Use double quotes in each `-e`**, for example
  `-e "s|{{SDFB_RELATIONSHIPS_URI}}|${SDFB_RELATIONSHIPS_URI}|"`. Single quotes would write
  the variable's name into the file, and every check would pass.
- **A value must not contain a double quote.** Every marker sits inside quotes.
- **`SDFB_RELATIONSHIPS_URI` names one model file:**
  `gs://<bucket>/synthetic/relationships/<model>.yaml`. A `tables=all` launch cannot use a folder.
- **Delete `synthetic_model_launch.py`** from the DAGs folder if an early build put it there.
- **Workflow 3e still runs its own `sed`** on `composer/evaluation_framework.py`, which has
  seven markers.

### How many batches run at once

A `tables=all` launch runs at most `max_parallel_jobs` batch jobs together. Each job can
hold four GPUs, so divide the regional GPU quota by four. The first of these that is set wins:

1. the `max_parallel_jobs` parameter of the trigger
2. the Airflow Variable `SDFB_MAX_PARALLEL_JOBS`
3. `config: launch: {max_parallel_jobs: "2"}` in `sdfb_env.yaml`
4. `launch.max_parallel_jobs` in `generator.yaml`, which is `3`

Composer reads 2, 3 and 4 when it parses the DAG. The overlay has no marker for this key,
so a workflow input must add the line itself, below `launch:`.

### What the Composer service account needs

| Role | On | For |
| :-- | :-- | :-- |
| `roles/storage.objectViewer` | the bucket of the config and model files | a launch with `config_uri` or `tables=all` |
| `roles/bigquery.dataViewer` | the quality dataset | the task that judges each table |
| `roles/bigquery.jobUser` | the project | the evaluation registry callbacks |

## Workflow 1: the second image for fine-tuning

Only `b5_nemo_safe_synthesizer` needs it ([ADR 0054](adr/0054-b5-nemo-safe-synthesizer.md)).
The first image holds the name of the second, and the launcher picks it for b5 workers.

1. Add this to the main `docker build`:
   `--build-arg SDFB_NEMO_SDK_CONTAINER_IMAGE_ARG=${IMG}-nemo:${RELEASE_VERSION}`.
2. After the push of the main image, build and push the second one:

   ```yaml
      - name: "Build and push the NeMo worker image"
        run: |
          docker build -f docker/nemo/Dockerfile \
            --build-arg BASE_IMAGE=${IMG}:${RELEASE_VERSION} \
            -t ${IMG}-nemo:${RELEASE_VERSION} .
          docker push ${IMG}-nemo:${RELEASE_VERSION}
   ```

The suffix goes on the image **name**, not the tag. The build installs `packages/sdfb-nemo`
from its own lock file, so your package index must serve those wheels, torch included. It
ends with an import test, so a NeMo release that the code does not support fails the build.
Workflows 2 and 3 do not change.
