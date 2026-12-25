#  Copyright 2026 The synthetic-llm-dataflow-bigquery Authors
#
#  Licensed under the Apache License, Version 2.0 (the "License");
#  you may not use this file except in compliance with the License.
#  You may obtain a copy of the License at
#
#      https://www.apache.org/licenses/LICENSE-2.0
#
#  Unless required by applicable law or agreed to in writing, software
#  distributed under the License is distributed on an "AS IS" BASIS,
#  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
#  See the License for the specific language governing permissions and
#  limitations under the License.
"""Base models `b5_nemo_safe_synthesizer` can fine-tune: pinned, probed,
fetched and verified.

    list     the candidates: where each goes in the models bucket, its size,
             licence, context and what is known of it
    probe    which candidates this network reaches, from which source,
             without downloading weights
    fetch    download candidates into a directory laid out as the models
             bucket (<dest>/<family>/<model>/<version>/), each from the first
             source that serves it: Hugging Face at the pinned revision (or
             the mirror HF_ENDPOINT names), then ModelScope. Every weight file
             is checked against its pinned sha256 whatever the source; a file
             that does not match is deleted, never kept
    verify   hash a directory already fetched against the pins

    python3 scripts/weights/nemo_bases.py list
    python3 scripts/weights/nemo_bases.py probe
    python3 scripts/weights/nemo_bases.py fetch --dest models/nemo \\
        --models smollm3_3b tinyllama_1_1b_chat
    python3 scripts/weights/nemo_bases.py verify --dest models/nemo
    gcloud storage cp -r models/nemo/smollm3 models/nemo/tinyllama \\
        gs://<models bucket>/synthetic/models/

The standard library only, so it runs on a build runner, a workstation or a
Cloud Build step with nothing installed. A proxy and a corporate CA are read
the way every OpenSSL client reads them: HTTPS_PROXY, SSL_CERT_FILE. A gated
repository is fetched from Hugging Face with HF_TOKEN.

A one-off setup download (CLAUDE.md, hard constraint 2): nothing at run time
reads a hub. The bucket path of each candidate names the family NVIDIA NeMo
Safe Synthesizer picks its prompt template by (ADR 0054), which a test holds
against the engine's own resolver.
"""

from __future__ import annotations

import argparse
import dataclasses
import hashlib
import json
import os
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

HUGGING_FACE = "https://huggingface.co"
MODELSCOPE = "https://modelscope.cn"
SOURCES = ("huggingface", "modelscope")
USER_AGENT = "sdfb-model-stage/1"
_CHUNK = 1 << 22
_TIMEOUT_S = 60
REPORT = "fetch_report.json"


@dataclasses.dataclass(frozen=True)
class Base:
  """One base model, pinned."""

  key: str
  hf_repo: str
  revision: str
  modelscope_repo: str
  # Under `synthetic/models/` of the models bucket; names the family.
  path: str
  family: str
  # Weight file -> sha256, the same on every source (checked 2026-12-14).
  weights: Mapping[str, str]
  # Config and tokenizer files: fetched with the weights, checked non-empty.
  files: tuple[str, ...]
  licence: str
  gated: bool
  context: int
  size_gb: float
  # The GPU profiles a fit is expected to fit on, by the weights' size alone:
  # nothing of this list has been measured on CUDA.
  gpus: str
  known: str


_SAFETENSORS_INDEX = "model.safetensors.index.json"

CANDIDATES: tuple[Base, ...] = (
    Base(
        key="smollm3_3b",
        hf_repo="HuggingFaceTB/SmolLM3-3B",
        revision="a07cc9a04f16550a088caea529712d1d335b0ac1",
        modelscope_repo="HuggingFaceTB/SmolLM3-3B",
        path="smollm3/3b/v1",
        family="smollm3",
        weights={
            "model-00001-of-00002.safetensors":
                "e5eed4113a925264c33e3cdf76cd9f547c06a207ef2270914a7274a2bf685ffd",
            "model-00002-of-00002.safetensors":
                "6c3ad90646457295723e4da5ee8afac47006e20407b122df5174693dd8d68a43",
        },
        files=("config.json", "generation_config.json", "chat_template.jinja",
               "tokenizer.json", "tokenizer_config.json",
               "special_tokens_map.json", _SAFETENSORS_INDEX),
        licence="apache-2.0",
        gated=False,
        context=65536,
        size_gb=6.15,
        gpus="l4 a100; t4 at float16 with vllm_max_model_len 4096",
        known="NeMo's own default base; the local campaign's wide tables "
        "(Metal)",
    ),
    Base(
        key="tinyllama_1_1b_chat",
        hf_repo="TinyLlama/TinyLlama-1.1B-Chat-v1.0",
        revision="fe8a4ea1ffedaf415f4da2f062534de366a451e6",
        modelscope_repo="AI-ModelScope/TinyLlama-1.1B-Chat-v1.0",
        path="tinyllama/1.1b-chat/v1",
        family="tinyllama",
        weights={
            "model.safetensors":
                "6e6001da2106d4757498752a021df6c2bdc332c650aae4bae6b0c004dcf14933",
        },
        files=("config.json", "generation_config.json",
               "special_tokens_map.json", "tokenizer.json", "tokenizer.model",
               "tokenizer_config.json"),
        licence="apache-2.0",
        gated=False,
        context=2048,
        size_gb=2.20,
        gpus="t4 l4 a100",
        known="the local campaign's every table (Metal); a launch needs "
        "serving.vllm_max_model_len '2048'",
    ),
    Base(
        key="smollm2_1_7b_instruct",
        hf_repo="HuggingFaceTB/SmolLM2-1.7B-Instruct",
        revision="31b70e2e869a7173562077fd711b654946d38674",
        modelscope_repo="HuggingFaceTB/SmolLM2-1.7B-Instruct",
        path="smollm2/1.7b-instruct/v1",
        family="smollm2",
        weights={
            "model.safetensors":
                "f55217be716b6a997b97b9d8d7eb6fad02e00858f5010ec24f64603c3a98a0e8",
        },
        files=("config.json", "generation_config.json", "merges.txt",
               "special_tokens_map.json", "tokenizer.json",
               "tokenizer_config.json", "vocab.json"),
        licence="apache-2.0",
        gated=False,
        context=8192,
        size_gb=3.42,
        gpus="t4 l4 a100",
        known="a NeMo family, not run by this repository",
    ),
    Base(
        key="qwen2_5_1_5b_instruct",
        hf_repo="Qwen/Qwen2.5-1.5B-Instruct",
        revision="989aa7980e4cf806f80c7fef2b1adb7bc71aa306",
        modelscope_repo="Qwen/Qwen2.5-1.5B-Instruct",
        path="qwen2.5/1.5b-instruct/v1",
        family="qwen",
        weights={
            "model.safetensors":
                "dd924a11b4c220f385b51ffa522daea7c9f3d850e31b162bb5661df483c6d3ee",
        },
        files=("config.json", "generation_config.json", "merges.txt",
               "tokenizer.json", "tokenizer_config.json", "vocab.json"),
        licence="apache-2.0",
        gated=False,
        context=32768,
        size_gb=3.09,
        gpus="t4 l4 a100",
        known="a NeMo family, not run by this repository",
    ),
    Base(
        key="qwen3_4b_instruct_2507",
        hf_repo="Qwen/Qwen3-4B-Instruct-2507",
        revision="cdbee75f17c01a7cc42f958dc650907174af0554",
        modelscope_repo="Qwen/Qwen3-4B-Instruct-2507",
        path="qwen3/4b-instruct-2507/v1",
        family="qwen",
        weights={
            "model-00001-of-00003.safetensors":
                "75311d91bb08cf0b882913da464a1e722a31fb44db35208663487efb7a3d8ed6",
            "model-00002-of-00003.safetensors":
                "0b48adbb1f60e901153d91907ba11ce63bd4b8b584482e730f48808d055dfba1",
            "model-00003-of-00003.safetensors":
                "7dd39ccca5e4de123c74c14af44c9bf2eb75df33b4614382af0134528e060d5d",
        },
        files=("config.json", "generation_config.json", "merges.txt",
               "tokenizer.json", "tokenizer_config.json", "vocab.json",
               _SAFETENSORS_INDEX),
        licence="apache-2.0",
        gated=False,
        context=262144,
        size_gb=8.04,
        gpus="l4 a100",
        known="the registry's path (config/models.yml): a bucket that "
        "already holds it for b1_rag serves b5 as it is",
    ),
    Base(
        key="qwen2_5_7b_instruct",
        hf_repo="Qwen/Qwen2.5-7B-Instruct",
        revision="a09a35458c702b33eeacc393d103063234e8bc28",
        modelscope_repo="Qwen/Qwen2.5-7B-Instruct",
        path="qwen2.5/7b-instruct/v1",
        family="qwen",
        weights={
            "model-00001-of-00004.safetensors":
                "a1333e6293854747c481288ea83b348226af178dd565c49b6f9495ba1966aba7",
            "model-00002-of-00004.safetensors":
                "f5d25a2772cb825164a2a2c0fb6d51a87e282abf21e4dd75bc5cfb3cd0ea6185",
            "model-00003-of-00004.safetensors":
                "8efdec4c1bc12317ae1a38dc42b595ce777738a64deea3fcb8a0a91381bcdfd5",
            "model-00004-of-00004.safetensors":
                "1a72d403cdf0c1ec3cb7f289f17b394a01e64394c2e9b3c0f94dbce3faf879bd",
        },
        files=("config.json", "generation_config.json", "merges.txt",
               "tokenizer.json", "tokenizer_config.json", "vocab.json",
               _SAFETENSORS_INDEX),
        licence="apache-2.0",
        gated=False,
        context=32768,
        size_gb=15.23,
        gpus="a100 (l4 serves it; a fit beside 15 GB of weights is tight)",
        known="the registry's path (config/models.yml): a bucket that "
        "already holds it for b1_rag serves b5 as it is",
    ),
    Base(
        key="granite_3_3_2b_instruct",
        hf_repo="ibm-granite/granite-3.3-2b-instruct",
        revision="707f574c62054322f6b5b04b6d075f0a8f05e0f0",
        modelscope_repo="ibm-granite/granite-3.3-2b-instruct",
        path="granite/3.3-2b-instruct/v1",
        family="granite",
        weights={
            "model-00001-of-00002.safetensors":
                "12880d33c0ad4726af5cf8c07406905f9b496253c58ee46f52be8bde8ccf2254",
            "model-00002-of-00002.safetensors":
                "a8757c5bf7627933e7fddbd9bab0533491b4dc0962820e0617f356ca1a379ffa",
        },
        files=("added_tokens.json", "config.json", "generation_config.json",
               "merges.txt", "special_tokens_map.json", "tokenizer.json",
               "tokenizer_config.json", "vocab.json", _SAFETENSORS_INDEX),
        licence="apache-2.0",
        gated=False,
        context=131072,
        size_gb=5.07,
        gpus="l4 a100",
        known="a NeMo family, not run by this repository",
    ),
    Base(
        key="llama32_3b_instruct",
        hf_repo="meta-llama/Llama-3.2-3B-Instruct",
        revision="0cb88a4f764b7a12671c53f0838cd831a0843b95",
        modelscope_repo="LLM-Research/Llama-3.2-3B-Instruct",
        path="llama32/3b-instruct/v1",
        family="llama32",
        weights={
            "model-00001-of-00002.safetensors":
                "13cbd6d16e927a0c5bad54102514e6e18b4a47b3a6eb911e39d678d328d19f55",
            "model-00002-of-00002.safetensors":
                "7b770216613ac5c34d7c54bdff1fa616bc4e338a9d0b20af6303e48c295ee23c",
        },
        files=("config.json", "generation_config.json",
               "special_tokens_map.json", "tokenizer.json",
               "tokenizer_config.json", _SAFETENSORS_INDEX),
        licence="llama3.2 (Meta's community licence: needs a legal review)",
        gated=True,
        context=131072,
        size_gb=6.43,
        gpus="l4 a100",
        known="not run by this repository; NeMo 0.2.1's Llama32 metadata "
        "names <|im_start|> (id 151644), which Meta's tokenizer does not "
        "have: one table before a model",
    ),
    Base(
        key="mistral_7b_instruct_v0_3",
        hf_repo="mistralai/Mistral-7B-Instruct-v0.3",
        revision="c170c708c41dac9275d15a8fff4eca08d52bab71",
        modelscope_repo="LLM-Research/Mistral-7B-Instruct-v0.3",
        path="mistral/7b-instruct-v0.3/v1",
        family="mistral",
        # The three shards only: consolidated.safetensors holds the same
        # weights in Mistral's own layout, which vLLM does not need.
        weights={
            "model-00001-of-00003.safetensors":
                "ce6fb6f6f4d0183f4813cbf4ece24109da629a08d4210da46f77e1d8b0bd5c19",
            "model-00002-of-00003.safetensors":
                "8c0e72f148366b6a3709e002a98706a33d31aec8515090c856c95b2044f92ae0",
            "model-00003-of-00003.safetensors":
                "905dd405363e43d95779c1c1155a2dbfd36155914ae95dbd934e12e490cfb4ca",
        },
        files=("config.json", "generation_config.json",
               "special_tokens_map.json", "tokenizer.json", "tokenizer.model",
               "tokenizer_config.json", _SAFETENSORS_INDEX),
        licence="apache-2.0",
        gated=False,
        context=32768,
        size_gb=14.50,
        gpus="a100",
        known="a NeMo family, not run by this repository",
    ),
)

BY_KEY: dict[str, Base] = {base.key: base for base in CANDIDATES}

# (url, headers) -> a response with .read(n) and .status, or an HTTPError /
# URLError raised. Injected by the tests.
Opener = Callable[[urllib.request.Request], object]


def _default_opener(request: urllib.request.Request) -> object:
  return urllib.request.urlopen(request, timeout=_TIMEOUT_S)


def source_url(base: Base,
               source: str,
               name: str,
               *,
               hf_endpoint: str = HUGGING_FACE,
               modelscope: str = MODELSCOPE) -> str:
  """Where ``source`` serves file ``name`` of ``base``: Hugging Face at the
    pinned revision; ModelScope at its own head, which the weights' sha256
    holds to the same bytes."""
  if source == "huggingface":
    root = hf_endpoint.rstrip("/")
    return f"{root}/{base.hf_repo}/resolve/{base.revision}/{name}"
  if source == "modelscope":
    root = modelscope.rstrip("/")
    return f"{root}/models/{base.modelscope_repo}/resolve/master/{name}"
  raise ValueError(f"unknown source {source!r}; one of {SOURCES}")


def _headers(base: Base, source: str) -> dict[str, str]:
  headers = {"User-Agent": USER_AGENT}
  token = os.environ.get("HF_TOKEN", "")
  if source == "huggingface" and base.gated and token:
    headers["Authorization"] = f"Bearer {token}"
  return headers


def sha256_of(path: Path) -> str:
  digest = hashlib.sha256()
  with path.open("rb") as handle:
    for block in iter(lambda: handle.read(_CHUNK), b""):
      digest.update(block)
  return digest.hexdigest()


def _download(url: str, headers: Mapping[str, str], target: Path,
              opener: Opener) -> str:
  """``url`` into ``target`` through a `.part` file; its sha256."""
  part = target.with_name(target.name + ".part")
  digest = hashlib.sha256()
  request = urllib.request.Request(url, headers=dict(headers))
  try:
    with opener(request) as response, part.open(
        "wb") as out:  # type: ignore[attr-defined]
      for block in iter(lambda: response.read(_CHUNK), b""):
        digest.update(block)
        out.write(block)
  except BaseException:
    part.unlink(missing_ok=True)
    raise
  part.replace(target)
  return digest.hexdigest()


def _present(base: Base, folder: Path, name: str) -> bool:
  """A file already fetched and, for a weight, still its pinned bytes."""
  path = folder / name
  if not path.is_file() or path.stat().st_size == 0:
    return False
  return name not in base.weights or sha256_of(path) == base.weights[name]


def fetch_one(base: Base,
              dest: Path,
              sources: Sequence[str],
              *,
              opener: Opener = _default_opener,
              hf_endpoint: str = HUGGING_FACE,
              modelscope: str = MODELSCOPE,
              log: Callable[[str], None] = print) -> dict[str, object]:
  """Every file of ``base`` under ``dest/base.path``, from the first source
    that serves each; the outcome, for the report."""
  folder = dest / base.path
  folder.mkdir(parents=True, exist_ok=True)
  names = (*base.files, *base.weights)
  served: dict[str, str] = {}
  errors: dict[str, list[str]] = {}
  for name in names:
    if _present(base, folder, name):
      served[name] = "present"
      continue
    for source in sources:
      if source == "huggingface" and base.gated and not os.environ.get(
          "HF_TOKEN") and hf_endpoint == HUGGING_FACE:
        errors.setdefault(name, []).append("huggingface: gated, HF_TOKEN unset")
        continue
      url = source_url(
          base, source, name, hf_endpoint=hf_endpoint, modelscope=modelscope)
      started = time.monotonic()
      try:
        digest = _download(url, _headers(base, source), folder / name, opener)
      except (urllib.error.URLError, OSError, TimeoutError) as e:
        errors.setdefault(name, []).append(f"{source}: {e}")
        continue
      expected = base.weights.get(name)
      if expected and digest != expected:
        (folder / name).unlink()
        errors.setdefault(name, []).append(
            f"{source}: sha256 {digest} != pinned {expected}; deleted")
        continue
      if (folder / name).stat().st_size == 0:
        (folder / name).unlink()
        errors.setdefault(name, []).append(f"{source}: empty file")
        continue
      served[name] = source
      log(f"  {base.key}/{name}: {source} "
          f"({time.monotonic() - started:.0f} s)")
      break
  missing = [name for name in names if name not in served]
  return {
      "model": base.key,
      "path": base.path,
      "ok": not missing,
      "served": served,
      "missing": missing,
      "errors": {
          name: errors[name] for name in missing if name in errors
      },
  }


def probe_one(base: Base,
              sources: Sequence[str],
              *,
              opener: Opener = _default_opener,
              hf_endpoint: str = HUGGING_FACE,
              modelscope: str = MODELSCOPE) -> dict[str, str]:
  """Per source, whether its config and first weight file answer: `ok`, or
    why not. Nothing is downloaded beyond the headers."""
  out = {}
  first_weight = next(iter(base.weights))
  for source in sources:
    status = "ok"
    for name in ("config.json", first_weight):
      url = source_url(
          base, source, name, hf_endpoint=hf_endpoint, modelscope=modelscope)
      request = urllib.request.Request(
          url, headers=_headers(base, source), method="HEAD")
      try:
        with opener(request):  # type: ignore[attr-defined]
          pass
      except (urllib.error.URLError, OSError, TimeoutError) as e:
        status = f"{name}: {e}"
        break
    out[source] = status
  return out


def verify_one(base: Base, dest: Path) -> list[str]:
  """What is wrong with ``dest/base.path``: missing, empty or foreign files."""
  folder = dest / base.path
  problems = []
  for name in (*base.files, *base.weights):
    path = folder / name
    if not path.is_file() or path.stat().st_size == 0:
      problems.append(f"{name}: missing or empty")
    elif name in base.weights and sha256_of(path) != base.weights[name]:
      problems.append(f"{name}: sha256 differs from the pin")
  return problems


def _selected(args: argparse.Namespace) -> list[Base]:
  if args.all:
    return list(CANDIDATES)
  unknown = [key for key in args.models if key not in BY_KEY]
  if unknown:
    raise SystemExit(f"unknown model(s) {unknown}; one of {sorted(BY_KEY)}")
  return [BY_KEY[key] for key in args.models]


_GATED = " · GATED on Hugging Face"


def _cmd_list(_: argparse.Namespace) -> int:
  for base in CANDIDATES:
    gated = _GATED if base.gated else ""
    print(f"{base.key}\n  {base.hf_repo}@{base.revision[:12]} "
          f"(ModelScope: {base.modelscope_repo})\n"
          f"  gs://<models bucket>/synthetic/models/{base.path}/\n"
          f"  family {base.family} · {base.size_gb:.2f} GB · context "
          f"{base.context} · {base.licence}"
          f"{gated}\n"
          f"  GPUs: {base.gpus}\n  known: {base.known}")
  return 0


def _endpoints(args: argparse.Namespace) -> dict[str, str]:
  return {"hf_endpoint": args.hf_endpoint, "modelscope": args.modelscope}


def _cmd_probe(args: argparse.Namespace) -> int:
  rows = {}
  for base in _selected(args):
    rows[base.key] = probe_one(base, args.sources, **_endpoints(args))
    answers = (f"{source}=" + (status if status == "ok" else f"NO ({status})")
               for source, status in rows[base.key].items())
    print(f"{base.key:28s} " + "  ".join(answers))
  reachable = [k for k, row in rows.items() if "ok" in row.values()]
  print(f"\nreachable: {len(reachable)} of {len(rows)}")
  return 0 if reachable else 1


def _cmd_fetch(args: argparse.Namespace) -> int:
  dest = Path(args.dest)
  results = []
  for base in _selected(args):
    print(f"{base.key} -> {dest / base.path} ({base.size_gb:.2f} GB)")
    results.append(fetch_one(base, dest, args.sources, **_endpoints(args)))
    print("  OK" if results[-1]["ok"] else "  FAILED")
  dest.mkdir(parents=True, exist_ok=True)
  (dest / REPORT).write_text(json.dumps(results, indent=2) + "\n")
  failed = [r["model"] for r in results if not r["ok"]]
  named = "; FAILED: " + ", ".join(map(str, failed)) if failed else ""
  print(f"\nfetched {len(results) - len(failed)} of {len(results)}{named}"
        f"\nreport: {dest / REPORT}")
  return 1 if failed else 0


def _cmd_verify(args: argparse.Namespace) -> int:
  dest = Path(args.dest)
  bad = 0
  for base in _selected(args):
    if not (dest / base.path).is_dir():
      continue
    problems = verify_one(base, dest)
    bad += bool(problems)
    verdict = "; ".join(problems) if problems else "OK"
    print(f"{base.key:28s} {verdict}")
  return 1 if bad else 0


def main(argv: Sequence[str] | None = None) -> int:
  parser = argparse.ArgumentParser(
      description=__doc__.split("\n\n", maxsplit=1)[0],
      formatter_class=argparse.RawDescriptionHelpFormatter)
  sub = parser.add_subparsers(dest="command", required=True)
  sub.add_parser("list")
  for name in ("probe", "fetch", "verify"):
    command = sub.add_parser(name)
    pick = command.add_mutually_exclusive_group(required=name == "fetch")
    pick.add_argument("--models", nargs="+", default=[])
    pick.add_argument("--all", action="store_true")
    if name != "verify":
      command.add_argument(
          "--sources", nargs="+", choices=SOURCES, default=list(SOURCES))
      command.add_argument(
          "--hf_endpoint",
          default=os.environ.get("HF_ENDPOINT", HUGGING_FACE),
          help="a Hugging Face mirror (an Artifactory remote, ...); "
          "default HF_ENDPOINT or huggingface.co")
      command.add_argument("--modelscope", default=MODELSCOPE)
    if name != "probe":
      command.add_argument("--dest", required=True)
  args = parser.parse_args(argv)
  if args.command in ("probe", "verify") and not args.models:
    args.all = True
  return {
      "list": _cmd_list,
      "probe": _cmd_probe,
      "fetch": _cmd_fetch,
      "verify": _cmd_verify,
  }[args.command](
      args)


if __name__ == "__main__":
  sys.exit(main())
