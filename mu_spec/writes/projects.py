"""create_project and fork_project: the registry's create and fork handlers (S-642).

Each cites an initiate message, checked against the held inbox in the running unit's order, and forms
the new project's record with its stored files, and the cited message's produced state as the one
store-root line the registry appends after the manifest lands. A create holds an empty intent and
test file and the running unit's empty manifest; a fork carries its source's corpus and manifest,
repo and delegation cleared, and none of its project logs.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Mapping

from mu_spec.codec import (
    FILE_LINES,
    LogRecord,
    ProjectRecord,
    decode_stored_file,
    new_log_record,
)
from mu_spec.refusals import CheckContext, CheckOrder, refuse
from mu_spec.registry import ForkState, Runtime
from mu_spec.writer import INBOX_FILE, Built, RootLines, WriteCall
from mu_spec.writes import _change_line, _issues, _manifest_doc, _messages, _produced

_INITIATE = ("initiate",)
_NEW_FILES = ("intent.jsonl", "tests.jsonl")   # storage.create_project writes both empty
_FORK_NAME = re.compile(r"^[A-Za-z0-9_-]+$")
_FORKED_KIND = "forked"
_OPEN, _PENDING = "open", "pending"


def _cited(runtime: Runtime, args: Mapping[str, object]) -> dict | None:
    return _messages(runtime.store.read_inbox()).get(str(args.get("in_response_to")))


def _message_checks(runtime: Runtime) -> CheckOrder:
    """service._require_message with the initiate type expected."""

    def citation(ctx: CheckContext) -> None:
        if not ctx.args.get("in_response_to"):
            refuse("CITATION_REQUIRED")

    def message(ctx: CheckContext) -> None:
        if _cited(runtime, ctx.args) is None:
            refuse("UNKNOWN_MESSAGE", mid=ctx.args.get("in_response_to"))

    def initiate(ctx: CheckContext) -> None:
        cited = _cited(runtime, ctx.args)
        if cited is not None and cited["type"] not in _INITIATE:
            refuse("MESSAGE_NOT_INITIATE", mid=cited["id"], type=cited["type"])

    return (("citation", citation), ("message", message), ("initiate", initiate))


def _produced_line(runtime: Runtime, args: Mapping[str, object], name: object) -> tuple[RootLines, ...]:
    cited = _cited(runtime, args)
    return (RootLines(INBOX_FILE, (_produced(cited, [f"project:{name}"]),)),)  # type: ignore[arg-type]


class CreateProjectHandler:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self.check_order: CheckOrder = (
            ("project", self._check_project),
            *_message_checks(runtime),
            ("free", self._check_free),
        )

    @staticmethod
    def _check_project(ctx: CheckContext) -> None:
        project = ctx.args.get("project")
        if not isinstance(project, str) or not project.strip():
            refuse("PROJECT_REQUIRED")

    @staticmethod
    def _check_free(ctx: CheckContext) -> None:
        if ctx.state is not None:
            refuse("PROJECT_EXISTS", project=ctx.args.get("project"))

    def name_of(self, call: WriteCall) -> str:
        project = call.args.get("project")
        return project if isinstance(project, str) else ""

    def build(self, call: WriteCall, at: datetime.datetime) -> tuple[ProjectRecord, Built]:
        name = self.name_of(call)
        doc = _manifest_doc({"project": name})
        files = {relpath: decode_stored_file(relpath, relpath, b"") for relpath in _NEW_FILES}
        record = ProjectRecord.from_doc(name, doc, files=files)
        cited = _cited(self._runtime, call.args)
        body = {
            "project": name,
            "in_response_to": cited["id"],  # type: ignore[index]
            "next": "submit intent entries as an amendment citing the same message",
        }
        return record, Built(body, 201, root_lines=_produced_line(self._runtime, call.args, name))

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        return (_change_line(call.tool, call.args, built.status, built.body, None, at),)


class ForkProjectHandler:
    def __init__(self, runtime: Runtime) -> None:
        self._runtime = runtime
        self._entries = 0
        self.check_order: CheckOrder = (
            *_message_checks(runtime),
            ("name", self._check_name),
            ("source", self._check_source),
            ("free", self._check_free),
        )

    @staticmethod
    def _check_name(ctx: CheckContext) -> None:
        name = ctx.args.get("name")
        if not isinstance(name, str) or not _FORK_NAME.match(name):
            refuse("FORK_NAME_BAD", name=name)

    @staticmethod
    def _check_source(ctx: CheckContext) -> None:
        if not isinstance(ctx.state, ForkState) or ctx.state.source is None:
            refuse("UNKNOWN_PROJECT", project=ctx.args.get("project"))

    @staticmethod
    def _check_free(ctx: CheckContext) -> None:
        if isinstance(ctx.state, ForkState) and ctx.state.target is not None:
            refuse("PROJECT_EXISTS", project=ctx.args.get("name"))

    def name_of(self, call: WriteCall) -> str:
        name = call.args.get("name")
        return name if isinstance(name, str) else ""

    def source_of(self, call: WriteCall) -> str:
        project = call.args.get("project")
        return project if isinstance(project, str) else ""

    def build(self, state: ForkState, call: WriteCall, at: datetime.datetime) -> tuple[ProjectRecord, Built]:
        source = state.source
        assert source is not None  # the checks refuse a fork of no project
        name = self.name_of(call)
        doc = _manifest_doc({**source.doc, "project": name, "repo": None, "delegation": None})
        record = ProjectRecord.from_doc(name, doc, files=dict(source.files))
        # store.load_all(name): every entry line of the fork's entry files
        self._entries = sum(
            1 for f in source.files.values() if f.form == FILE_LINES
            for line in f.lines if isinstance(line.doc, Mapping) and "id" in line.doc
        )
        project = self.source_of(call)
        cited = _cited(self._runtime, call.args)
        issues = _issues(self._runtime.store.read_issues()).values()
        messages = _messages(self._runtime.store.read_inbox()).values()
        body = {
            "project": name,
            "source": project,
            "entries": self._entries,
            "in_response_to": cited["id"],  # type: ignore[index]
            "left_behind": {
                "open_issues": len([i for i in issues if (not project or i["project"] == project)
                                    and i["status"] == _OPEN]),
                "pending_requests": len([m for m in messages if m["status"] == _PENDING
                                         and (not project or m["project"] == project)]),
            },
            "next": "a fork has no repo: set one before a Ship, and take a cut of its own",
        }
        return record, Built(body, 201, root_lines=_produced_line(self._runtime, call.args, name))

    def log_records(self, call: WriteCall, built: Built, at: datetime.datetime) -> tuple[LogRecord, ...]:
        name, source = built.body["project"], built.body["source"]
        event = new_log_record(_FORKED_KIND, name, [source], {"source": source, "entries": self._entries}, at)  # type: ignore[arg-type]
        return (event, _change_line(call.tool, call.args, built.status, built.body, None, at))
