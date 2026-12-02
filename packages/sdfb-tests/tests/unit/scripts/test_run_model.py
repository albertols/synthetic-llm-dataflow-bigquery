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
"""`scripts/launch/run_model.py` (ADR 0045): plan like the launcher, run one
launcher per batch at most `max_parallel_jobs` at a time, report each job
and the evaluation that covers the landed ones. The launcher processes are
faked; nothing reaches GCP.

Design: docs/DESIGN.md §4 Relational generation
(ADR 0045).
"""
from __future__ import annotations

import importlib.util
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[5]
_FOREST = """model: forest_test
tables:
  T_ACCOUNTS: {pk: [ACC_ID]}
  T_EVENTS_LOG: {}
  T_RATES: {source_table: other_ds.RATES_V2, num_rows: 7}
  T_LEGACY: {enabled: false}
"""


def _load():
  spec = importlib.util.spec_from_file_location(
      "run_model", _REPO / "scripts" / "launch" / "run_model.py")
  module = importlib.util.module_from_spec(spec)
  sys.modules["run_model"] = module
  spec.loader.exec_module(module)
  return module


RM = _load()


@pytest.fixture(name="argv")
def fixture_argv(tmp_path):
  logs = tmp_path / "logs"
  model = tmp_path / "forest.yaml"
  model.write_text(_FOREST, encoding="utf-8")
  return [
      "--dlq_table=p.q.dlq", "--num_rows=10", "--run_id=r1",
      "--model_uri=gs://b/synthetic/models/m/v1/", "--source_dataset=p.src",
      "--landing_dataset=p.land", f"--relationships_uri={model}",
      "--validation_runs_table=p.synthetic_data_quality.validation_runs",
      "--project=p", "--runner=DataflowRunner", f"--log_dir={logs}"
  ]


@pytest.fixture(autouse=True)
def _own_sigint_handler():
  """Python's own Ctrl-C handler while a test here runs.

  Several of these tests send this process a SIGINT. A Beam job server
  started by any earlier test leaves its handler on that signal for the rest
  of the process (`StopOnExitJobServer.start`), so the stop would first shut
  that server down under the pipeline tests still to come, and only then
  reach the handler it wrapped."""
  previous = signal.signal(signal.SIGINT, signal.default_int_handler)
  yield
  signal.signal(signal.SIGINT, previous)


class _Proc:
  """A fake launcher process: it exits when first waited for, writing Beam's
  job-created line and taking the batch's code; a hung one blocks until
  `terminate()`. As with a real process, waiting for it again returns the
  same code and writes nothing more."""

  def __init__(self, owner, cmd, stdout, index):
    self.owner = owner
    self.cmd = cmd
    self.stdout = stdout
    self.index = index
    self.returncode = None
    self.terminated = False
    self.killed = False
    self._ended = threading.Event()
    # `Fleet.stop()` waits for a launcher that its own batch thread is also
    # waiting for, and that thread closes the log the moment its wait
    # returns. So the process exits ONCE, under this lock: the second wait
    # finds it exited and only reads the code. Writing the job line on every
    # wait put the second write on a closed log whenever a stop arrived
    # while another launcher was still in `wait()`.
    self._exit = threading.Lock()
    self._exited = False

  def poll(self):
    return self.returncode

  def terminate(self):
    self.terminated = True
    self.returncode = -15
    self._ended.set()

  def kill(self):
    self.killed = True
    self.terminate()

  def wait(self, timeout=None):
    del timeout
    if self.index in self.owner.hang:
      self.owner.arrive()
      self._ended.wait(120)
      return self.returncode
    with self._exit:
      if not self._exited:
        self._exited = True
        time.sleep(self.owner.pause)
        if self.index not in self.owner.no_id:
          self.stdout.write(f"INFO Created job with id: [job-{self.index}]\n")
        for job_id in self.owner.more_ids.get(self.index, ()):
          self.stdout.write(f"INFO Created job with id: [{job_id}]\n")
        with self.owner.lock:
          self.owner.running -= 1
        self.returncode = self.owner.codes.get(self.index, 0)
    return self.returncode


class _Launchers:
  """A fake `subprocess.Popen`: records the commands, the processes and the
  peak number running at once."""

  def __init__(self,
               codes=None,
               pause=0.0,
               hang=(),
               refuse=(),
               no_id=(),
               signal_after=None,
               more_ids=None):
    self.codes = codes or {}
    self.no_id = set(no_id)
    # index -> the ids of the further jobs that batch logs creating
    self.more_ids = more_ids or {}
    # (signal, n): sent to this process once n hung launchers are waiting
    self.signal_after = signal_after
    self.arrived = 0
    self.pause = pause
    self.hang = set(hang)
    self.refuse = set(refuse)
    self.commands: list[list[str]] = []
    self.procs: list[_Proc] = []
    self.running = 0
    self.peak = 0
    self.lock = threading.Lock()

  def __call__(self, cmd, *, stdout, stderr):
    del stderr
    index = int(
        next(a for a in cmd if a.startswith("--batch_index=")).split("=")[1])
    if index in self.refuse:
      raise OSError("no such interpreter")
    with self.lock:
      self.commands.append(cmd)
      self.running += 1
      self.peak = max(self.peak, self.running)
      proc = _Proc(self, cmd, stdout, index)
      self.procs.append(proc)
    if index in self.hang and index not in self.no_id:
      # a hung launcher has already created its Dataflow job(s)
      stdout.write(f"INFO Created job with id: [job-{index}]\n")
      for job_id in self.more_ids.get(index, ()):
        stdout.write(f"INFO Created job with id: [{job_id}]\n")
    return proc

  def arrive(self):
    """A hung launcher is waiting: send the signal once all are. Sent from
    here, the main thread is certainly still inside `main`."""
    with self.lock:
      self.arrived += 1
      fire = (
          self.signal_after is not None and
          self.arrived == self.signal_after[1])
    if fire:
      os.kill(os.getpid(), self.signal_after[0])


def test_a_dry_run_prints_the_plan_and_launches_nothing(argv, monkeypatch,
                                                        capsys):
  monkeypatch.setattr(RM.subprocess, "Popen",
                      lambda *a, **k: pytest.fail("launched a batch"))
  assert RM.main([*argv, "--dry_run", "--max_tables_per_job=2"]) == 0
  out = capsys.readouterr().out
  assert "MODEL LAUNCH forest_test" in out
  assert "  b00 |   2 tables | T_ACCOUNTS, T_EVENTS_LOG" in out
  assert "  b01 |   1 tables | T_RATES" in out


def test_each_batch_runs_the_launcher_with_its_index(argv, monkeypatch, capsys):
  launchers = _Launchers()
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  commands = sorted(launchers.commands, key=str)
  assert len(commands) == 2
  for index, cmd in enumerate(commands):
    assert cmd[1:3] == ["-m", "sdfb_beam.cli.run_pipeline"]
    assert cmd[-3:] == [
        "--tables=all", f"--batch_index={index}", "--batch_count=2"
    ]
    assert "--dry_run" not in cmd
    assert not [a for a in cmd if a.startswith("--log_dir")]
  out = capsys.readouterr().out
  assert "r1-b00  OK  job job-0" in out and "r1-b01  OK  job job-1" in out
  assert ("sdfb-eval run --project=p --run_id=r1 "
          "--generation_job_ids=job-0,job-1 "
          "--output_dataset=synthetic_data_quality") in out
  assert " --scope=manual " in out


def test_at_most_max_parallel_jobs_run_at_once(argv, monkeypatch):
  launchers = _Launchers(pause=0.05)
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  assert RM.main([*argv, "--max_tables_per_job=1",
                  "--max_parallel_jobs=2"]) == 0
  assert len(launchers.commands) == 3 and launchers.peak == 2


def test_three_at_a_time_by_default(argv, monkeypatch):
  """generator.yaml's launch.max_parallel_jobs is 3 (ADR 0045 D5, revised
  2026-11-04); --max_parallel_jobs=1 runs one at a time."""
  launchers = _Launchers(pause=0.02)
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  assert RM.main([*argv, "--max_tables_per_job=1"]) == 0
  assert 1 <= launchers.peak <= 3
  serial = _Launchers(pause=0.02)
  monkeypatch.setattr(RM.subprocess, "Popen", serial)
  assert RM.main([*argv, "--max_tables_per_job=1",
                  "--max_parallel_jobs=1"]) == 0
  assert serial.peak == 1


def test_a_failed_batch_exits_1_and_the_rest_run(argv, monkeypatch, capsys):
  launchers = _Launchers(codes={1: 1})
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  assert RM.main([*argv, "--max_tables_per_job=1"]) == 1
  assert len(launchers.commands) == 3
  out = capsys.readouterr().out
  assert "r1-b01  FAILED rc=1" in out
  assert "--generation_job_ids=job-0,job-2 " in out


def test_a_launcher_that_cannot_start_fails_only_its_batch(
    argv, monkeypatch, capsys):
  launchers = _Launchers(refuse={0})
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  assert RM.main([*argv, "--max_tables_per_job=1"]) == 1
  assert len(launchers.commands) == 2
  assert "r1-b00  FAILED rc=127" in capsys.readouterr().out


def test_ctrl_c_terminates_every_running_launcher(argv, monkeypatch, capsys):
  launchers = _Launchers(hang={0, 1}, signal_after=(signal.SIGINT, 2))
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  with pytest.raises(KeyboardInterrupt):
    RM.main([*argv, "--max_tables_per_job=1", "--max_parallel_jobs=2"])
  # two ran and were stopped; the third never started
  assert len(launchers.procs) == 2
  assert all(p.terminated and p.returncode is not None for p in launchers.procs)
  # their Dataflow jobs outlive the launchers: the operator is told
  out = capsys.readouterr().out
  assert "job-0" in out and "job-1" in out and "b00.log" in out
  assert "may still be running" in out
  assert "gcloud dataflow jobs cancel" in out


def test_sigterm_takes_the_same_stop_path_and_restores_the_handler(
    argv, monkeypatch):
  before = signal.getsignal(signal.SIGTERM)
  launchers = _Launchers(hang={0, 1}, signal_after=(signal.SIGTERM, 2))
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  with pytest.raises(KeyboardInterrupt):
    RM.main([*argv, "--max_tables_per_job=1", "--max_parallel_jobs=2"])
  assert all(p.terminated for p in launchers.procs)
  assert signal.getsignal(signal.SIGTERM) == before


def test_an_interrupt_starts_no_further_batch(argv, monkeypatch):
  launchers = _Launchers(hang={0}, signal_after=(signal.SIGINT, 1))
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  with pytest.raises(KeyboardInterrupt):
    # One at a time: under the default cap (3) batches 1 and 2 start
    # beside batch 0, before the interrupt.
    RM.main([*argv, "--max_tables_per_job=1", "--max_parallel_jobs=1"])
  assert [p.index for p in launchers.procs] == [0]
  assert launchers.procs[0].terminated


def test_stop_gives_every_launcher_one_shared_grace_period(monkeypatch):
  grace = 0.3

  class Slow:
    """Outlives the grace period; only kill() ends it."""
    returncode = None
    killed = False

    def poll(self):
      return self.returncode

    def terminate(self):
      pass

    def kill(self):
      self.killed = True
      self.returncode = -9

    def wait(self, timeout=None):
      if self.killed:
        return self.returncode
      time.sleep(timeout)
      raise subprocess.TimeoutExpired("x", timeout)

  procs = [Slow(), Slow(), Slow()]
  fleet = RM.Fleet()
  monkeypatch.setattr(RM, "_TERMINATE_GRACE_SECONDS", grace)
  monkeypatch.setattr(RM.subprocess, "Popen", lambda *a, **k: procs.pop())
  started = [fleet.start(["x"], stdout=None) for _ in range(3)]
  begin = time.monotonic()
  fleet.stop()
  elapsed = time.monotonic() - begin
  assert all(p.killed for p in started)
  assert elapsed < 2 * grace


def test_the_evaluation_command_names_what_to_append_for_dataflow(
    argv, monkeypatch, capsys):
  """From a checkout the printed command needs the worker image, the disk
    and the worker options the tables=all branch's evaluation passes: the
    line under it says so (ADR 0045, RUN_PLAYBOOK §9d)."""
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  lines = capsys.readouterr().out.splitlines()
  command = next(i for i, line in enumerate(lines) if "sdfb-eval run" in line)
  assert lines[command + 1] == (
      "  # append --sdk_container_image=<image> --disk_size_gb=200 and the "
      "worker options: RUN_PLAYBOOK §9d")


def test_no_evaluation_command_when_no_batch_landed(argv, monkeypatch, capsys):
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers(codes={0: 1, 1: 1}))
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 1
  out = capsys.readouterr().out
  assert "sdfb-eval" not in out
  assert "no evaluation command" in out


def test_the_verdict_query_names_the_launch_two_ways(argv, monkeypatch, capsys):
  """A DONE batch may hold a failed table: the printed query reads the
  launch's `validation_runs` rows by base id and by batch id (ADR 0045)."""
  argv = [a for a in argv if not a.startswith("--validation_runs_table=")]
  argv.append("--validation_runs_table=p:q.validation_runs")
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  out = capsys.readouterr().out
  assert "Per-table verdicts (a DONE batch may hold a failed table, ADR 0045):" \
      in out
  assert (
      "  bq query --use_legacy_sql=false 'SELECT landing_table, status, "
      "status_reason FROM `p.q.validation_runs` WHERE (launch_run_id = "
      '"r1" OR STARTS_WITH(run_id, "r1-b")) AND status != "PASSED"\'') in out


def test_no_verdict_query_without_a_validation_runs_table(
    argv, monkeypatch, capsys):
  argv = [a for a in argv if not a.startswith("--validation_runs_table=")]
  argv.append("--validation_runs_table=")
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  out = capsys.readouterr().out
  assert "  # no validation_runs_table: verdicts are not recorded" in out
  assert "bq query" not in out


def test_the_failed_batches_are_named_in_the_closing_line(
    argv, monkeypatch, capsys):
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers(codes={0: 1, 2: 3}))
  assert RM.main([*argv, "--max_tables_per_job=1"]) == 1
  assert "2 batch(es) failed: r1-b00, r1-b02" in capsys.readouterr().out


def test_a_landed_batch_without_a_job_id_marks_the_command_partial(
    argv, monkeypatch, capsys):
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers(no_id={1}))
  assert RM.main([*argv, "--max_tables_per_job=1"]) == 0
  out = capsys.readouterr().out
  assert "r1-b01  OK" in out
  assert "# PARTIAL: r1-b01" in out
  assert "--generation_job_ids=job-0,job-2 " in out


def test_no_command_when_no_landed_batch_has_a_job_id(argv, monkeypatch,
                                                      capsys):
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers(no_id={0, 1}))
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  out = capsys.readouterr().out
  assert "sdfb-eval" not in out
  assert "no evaluation command" in out and "r1-b00" in out


def test_a_stubborn_launcher_is_killed(monkeypatch):
  fleet = RM.Fleet()

  class Stubborn:
    """Ignores terminate(); only kill() ends it."""
    returncode = None
    killed = False

    def poll(self):
      return self.returncode

    def terminate(self):
      pass

    def kill(self):
      self.killed = True
      self.returncode = -9

    def wait(self, timeout=None):
      if self.killed:
        return self.returncode
      raise subprocess.TimeoutExpired("x", timeout)

  proc = Stubborn()
  monkeypatch.setattr(RM, "_TERMINATE_GRACE_SECONDS", 0.01)
  monkeypatch.setattr(RM.subprocess, "Popen", lambda *a, **k: proc)
  assert fleet.start(["x"], stdout=None) is proc
  fleet.stop()
  assert proc.killed
  assert fleet.start(["x"], stdout=None) is None


@pytest.mark.parametrize(
    "flags", [["--batch_index=0"], ["--batch_count=2"], ["--job_name=m"],
              ["--batch_ind=0"], ["--batch_c", "2"], ["--job_n=x"]])
def test_the_script_owns_the_per_batch_flags(argv, flags, capsys):
  with pytest.raises(SystemExit) as exc:
    RM.main([*argv, *flags])
  assert exc.value.code == 2
  assert "set per batch by the launcher" in capsys.readouterr().err


def test_a_malformed_launch_is_a_usage_error(argv):
  with pytest.raises(SystemExit) as exc:
    RM.main([a for a in argv if not a.startswith("--source_dataset")])
  assert exc.value.code == 2


def _evaluation_line(out: str) -> str:
  lines = [line for line in out.splitlines() if "sdfb-eval run" in line]
  assert len(lines) == 1
  return lines[0]


def test_every_job_a_batch_created_is_evaluated(argv, monkeypatch, capsys):
  """Review M3: under `--multi_table_mode=sequential_jobs` a batch runs one
    Dataflow job per table. Every job id its log names reaches
    `--generation_job_ids`, in the log's order, each once."""
  monkeypatch.setattr(RM.subprocess, "Popen",
                      _Launchers(more_ids={0: ["job-0b", "job-0", "job-0c"]}))
  assert RM.main(
      [*argv, "--max_tables_per_job=2",
       "--multi_table_mode=sequential_jobs"]) == 0
  out = capsys.readouterr().out
  assert "r1-b00  OK  job job-0,job-0b,job-0c  " in out
  assert "r1-b01  OK  job job-1  " in out
  assert (" --generation_job_ids=job-0,job-0b,job-0c,job-1 "
          in _evaluation_line(out))


def test_a_stop_reports_every_job_a_batch_created(argv, monkeypatch, capsys):
  launchers = _Launchers(
      hang={0}, signal_after=(signal.SIGINT, 1), more_ids={0: ["job-0b"]})
  monkeypatch.setattr(RM.subprocess, "Popen", launchers)
  with pytest.raises(KeyboardInterrupt):
    RM.main([*argv, "--max_tables_per_job=1"])
  assert "  b00  job job-0,job-0b  " in capsys.readouterr().out


def test_the_evaluation_runs_in_the_launch_region(argv, monkeypatch, capsys):
  """Review M8: the region the batches ran in is the evaluation's."""
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main([*argv, "--max_tables_per_job=2",
                  "--region=europe-west3"]) == 0
  line = _evaluation_line(capsys.readouterr().out)
  assert " --region=europe-west3 " in line and "<REGION>" not in line


def test_the_region_stays_a_placeholder_when_the_launch_named_none(
    argv, monkeypatch, capsys):
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  assert " --region=<REGION> " in _evaluation_line(capsys.readouterr().out)


def test_the_evaluation_has_the_model_when_no_record_names_it(
    argv, monkeypatch, capsys, tmp_path):
  """Review M9: the Composer DAG's tables=all branch passes the planned
    model to its evaluation as the fallback for records that name none —
    when FK generation is on."""
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main([*argv, "--max_tables_per_job=2"]) == 0
  line = _evaluation_line(capsys.readouterr().out)
  model = tmp_path / "forest.yaml"  # the argv fixture's model file
  assert f" --relationships_uri={model} " in line


def test_without_fk_generation_the_evaluation_gets_no_model(
    argv, monkeypatch, capsys):
  monkeypatch.setattr(RM.subprocess, "Popen", _Launchers())
  assert RM.main(
      [*argv, "--max_tables_per_job=2",
       "--generate_fk_relationships=false"]) == 0
  assert "--relationships_uri" not in _evaluation_line(capsys.readouterr().out)
