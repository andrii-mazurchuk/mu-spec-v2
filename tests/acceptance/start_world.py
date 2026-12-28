"""The start_check harness, tests.acceptance.start_world: both units in turn at one port chosen per session (S-871).

Started product processes, both units in turn (running first), each from its own install root and never
both alive, only through the runner's start_at with the launcher the test passes; neither is imported
here. start_world builds the two commands, the pristine copies, own_env() and the session's one port,
chosen by free_port() before either unit starts; the session fixture that calls it lives with its tests,
and the check session the launcher comes from is opened by the test, never here. judge and run_variants
hand the world's fields to startcheck.judge with healthy_port=world.port; started starts one unit on
restored copies and stops it on every path.

No port is written here: the healthy one is world.port, and a missing port falls to the product default
the runner knows. Nothing here raises of its own: NotAUnit, RunnerError and ValueError fail the test that
meets them, never skip it.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, fields

from startcheck.inputs import unit_commands
from startcheck.judge import judge_variant, run
from startcheck.ownenv import own_env
from startcheck.runner import (
    Launcher,
    Started,
    UnitCommand,
    alive,
    free_port,
    restore,
    start_at,
    stop,
)
from startcheck.variants import QUICK
from startcheck.verdicts import RunReport, VariantVerdict
from tests.acceptance.conftest import REFERENCE_INSTALL_VAR, AcceptanceInputs


@dataclass(frozen=True)
class StartWorld:
    running: UnitCommand
    rebuilt: UnitCommand      # unit_commands(inputs, REFERENCE_INSTALL_VAR)
    check_root: str           # a session scratch folder, empty at set-up; laid by restore
    pristine_store: str       # inputs.staged_store; never written
    pristine_prompts: str     # inputs.pristine_prompts; never written
    own_env: dict[str, str]   # own_env()
    port: int                 # chosen once per session, shared by both units


def start_world(inputs: AcceptanceInputs, check_root: str) -> StartWorld:
    running, rebuilt = unit_commands(inputs, REFERENCE_INSTALL_VAR)
    return StartWorld(running, rebuilt, check_root, inputs.staged_store, inputs.pristine_prompts,
                      own_env(), free_port())


def judge(world: StartWorld, variant: str, launcher: Launcher) -> VariantVerdict:
    """One variant judged over both units at the world's port, the launcher passed on unchanged."""
    return judge_variant(variant, world.running, world.rebuilt, world.check_root, world.pristine_store,
                         world.pristine_prompts, world.own_env, launcher=launcher, healthy_port=world.port)


def run_variants(world: StartWorld, launcher: Launcher, variants: tuple[str, ...] = QUICK) -> RunReport:
    """The variants judged in order at the world's port; run raises ValueError for a None launcher."""
    return run(variants, world.running, world.rebuilt, world.check_root, world.pristine_store,
               world.pristine_prompts, world.own_env, launcher=launcher, healthy_port=world.port)


@contextmanager
def started(world: StartWorld, cmd: UnitCommand, variant: str, launcher: Launcher | None) -> Iterator[Started]:
    """One unit started on restored copies at the world's port; stopped on leaving by any path."""
    restore(world.check_root, world.pristine_store, world.pristine_prompts)
    s = start_at(cmd, variant, world.check_root, world.own_env, world.port, launcher)
    try:
        yield s
    finally:
        if alive(s):
            stop(s)


def _false_terms(v: VariantVerdict) -> list[str]:
    """The verdict's boolean fields that hold False, in declared order; prediction_fault and passed aside."""
    return [f.name for f in fields(v)
            if f.name not in ("prediction_fault", "passed") and getattr(v, f.name) is False]


def report_text(report: RunReport) -> str:
    """One line per failing verdict, then the missing ids and the prediction faults; for messages only."""
    lines = [f"{v.variant}: {' '.join(_false_terms(v))}" for v in report.verdicts if not v.passed]
    lines.append(f"missing: {' '.join(report.missing)}")
    lines.append(f"prediction faults: {' '.join(report.prediction_faults)}")
    return "\n".join(lines)
