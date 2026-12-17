"""The acceptance drivers, unitcheck.drivers: the start, cost and browser checks through one session's launch.

Acceptance and test only; never imported by mu_spec. The start check's slice and the dashboard's slice
cannot import this one, so their runs take a Launcher and these drivers, which reach both the interposed
launch and those checks, hand it in. Each driver opens its own session, so the preflight runs before the
check's first start, calls the check's run with the session's launcher (mode 'off', the neighbour left
'present') and, for the cost check, the session's stand-in, judges the session's outbound after the run and
closes the session. PreflightError and every error a check's run raises propagate; no verdict is raised.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

from dashcheck.browser import BrowserReport
from dashcheck.browser import run as browser_run
from dashcheck.cost import CostReport
from dashcheck.cost import run as cost_run
from startcheck.judge import run as start_run
from startcheck.runner import UnitCommand
from startcheck.verdicts import RunReport
from unitcheck.session import CheckSession, open_session

DRIVEN_CHECKS = ("start", "cost", "browser")  # 3; the Ship check joins once it takes a Launcher


@dataclass(frozen=True)
class DriverVerdict:
    check: str  # one of DRIVEN_CHECKS
    report: RunReport | CostReport | BrowserReport  # the check's own report, unchanged
    outbound: tuple[str, ...]  # session.outbound() after the check's run
    standin_requests: int  # len(session.standin.log()) at the end; reported, never judged here
    passed: bool  # report.passed and outbound empty


def _drive(check: str, own_env: Mapping[str, str],
           run: Callable[[CheckSession], RunReport | CostReport | BrowserReport]) -> DriverVerdict:
    """Open a session, run the check in it, build the verdict from its report and outbound, close it."""
    session = open_session(own_env)
    try:
        report = run(session)
        outbound = tuple(session.outbound())
        return DriverVerdict(check=check, report=report, outbound=outbound,
                             standin_requests=len(session.standin.log()),
                             passed=bool(report.passed) and not outbound)
    finally:
        session.close()


def run_start_check(variants: tuple[str, ...], running: UnitCommand, rebuilt: UnitCommand, check_root: str,
                    pristine_store: str, pristine_prompts: str, own_env: Mapping[str, str]) -> DriverVerdict:
    return _drive("start", own_env, lambda session: start_run(
        variants, running, rebuilt, check_root, pristine_store, pristine_prompts, own_env,
        launcher=session.launcher()))


def run_cost_check(rebuilt: UnitCommand, check_root: str, pristine_store: str, pristine_prompts: str,
                   own_env: Mapping[str, str]) -> DriverVerdict:
    return _drive("cost", own_env, lambda session: cost_run(
        rebuilt, check_root, pristine_store, pristine_prompts, own_env,
        launcher=session.launcher(), standin=session.standin))


def run_browser_check(running: UnitCommand, rebuilt: UnitCommand, check_root: str, pristine_store: str,
                      pristine_prompts: str, own_env: Mapping[str, str]) -> DriverVerdict:
    return _drive("browser", own_env, lambda session: browser_run(
        running, rebuilt, check_root, pristine_store, pristine_prompts, own_env,
        launcher=session.launcher()))
