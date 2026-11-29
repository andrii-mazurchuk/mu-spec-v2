"""The attempt the call-key differential makes for each CALL_KEYS refusal (T-511, T-512).

A data module: it imports nothing. ATTEMPTS maps each CALL_KEYS member to its attempt, and QUOTED
maps (key, field) to the same attempt with the caller-supplied value of that field replaced by Q,
for every fixed field the key's template renders with '!r' or between literal quotes. UNQUOTABLE
names the remaining such fixed fields, each with why no caller can send Q there (it travels in an
address segment, which routing refuses first, or the unit derives or validates it before the rule).
The three UNREACHED keys have no attempt.

An attempt is a dict:
- 'source': True when it runs on a fork 'rk-<i>' of the chosen acceptance project, made by
  post_request (type 'initiate') then fork_project citing it; False when it needs no project, or
  creates its own.
- 'steps': each (name, args) or (name, args, takes). name is a tool, a person-only action, 'http'
  (args: method, path and a raw text body or None, sent as given) or a harness step: '@hold' and
  '@release' (the GitHub stand-in's hold mode), '@clear' (its record emptied), '@dead_end'
  (SHIP_DEAD_END's steps 1 and 2, binding X and S_new). takes maps a name to the key whose first
  value, in document order, of this step's answer it binds ((key, prefix) for the first string value
  starting with prefix).
- 'fixed': the template fields the attempt fixes, each a value or a '$name'.
A string '$name' (whole) is replaced by the value bound to name, keeping its type; an argument whose
whole value is a name bound to None is left out. Inside a longer string each '$name' is replaced by
the bound text. Bound before the steps: F (the fork's name, or the attempt's own name 'rk-<i>'), P
(the source), G (the build both units serve), and on a fork, from its get_spine and list_requests
answers: I0, B0, A0, S0, T0 (the first live id of each layer), SL (the first slice), M and ML (the
first member of SL and its layer letter), REQ (the fork's first listed request), and the derived
fixtures the harness names: XB, XBP, XBS (a behaviour entry something derives from, its parents and
its slice); CYC_A, CYC_B, CYC_BP, CYC_S (two spec entries of one slice, A depending on B, B's parents
and the slice); BS_E1, BS_E1L, BS_E1P, BS_Y (an entry depending on one in another slice Y, its layer
and parents); SP_X, SP_B (a slice and a member that both depends on and is depended on by others in
it); BR_X, BR_Y (a two-slice proposal whose slices depend on each other).
"""

Q = "a'b\"c\\d\ne"  # a single quote, a double quote, a backslash and a newline

E = {"layer": "B", "title": "rk"}
E_I = {"layer": "B", "title": "rk", "derives_from": ["$I0"]}
E_S = {"layer": "S", "title": "rk", "derives_from": ["$A0"]}


def _fork_issue(target: str) -> tuple:
    return ("raise_issue", {"project": "$F", "target": target, "kind": "additive", "claim": "rk"},
            {"iid": ("id", "iss-")})


def _amend(entries: list, **more: object) -> tuple:
    return ("submit_amendment", {"project": "$F", "in_response_to": "$REQ", "entries": entries, **more})


def _audit(**changes: object) -> tuple:
    args = {"project": "$F", "scope": ["$S0"], "layer": "S", "outcome": "pass"}
    args.update(changes)
    return ("record_audit", {k: v for k, v in args.items() if v is not _DROP})


_DROP = object()
_ON = True
_OFF = False

_UNSOUND = (  # a superseded behaviour entry others still derive from strands them: the graph turns unsound
    _fork_issue("$XB"),
    ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "slice": "$XBS",
                          "entries": [{"layer": "B", "title": "rk unsound", "derives_from": "$XBP",
                                       "supersedes": ["$XB"]}]}),
)
_SHIPPABLE = (
    ("declare_module", {"project": "$F", "path": "rk/m.py", "implements": ["$S0"]}),
    ("cut_units", {"project": "$F"}),
    ("set_repo", {"project": "$F", "repo": "o/r"}),
)


def _a(steps: tuple | list, fixed: dict | None = None, source: bool = _ON) -> dict:
    return {"source": source, "steps": tuple(steps), "fixed": dict(fixed or {})}


ATTEMPTS: dict[str, dict] = {
    # shared
    "ID_MALFORMED": _a([("declare_module", {"project": "$F", "path": "rk/m.py", "implements": ["zz"]})],
                       {"text": "zz"}),
    "ID_UNKNOWN_LAYER": _a([("declare_module", {"project": "$F", "path": "rk/m.py", "implements": ["Q-1"]})],
                           {"letter": "Q"}),
    "ID_NUMBER_ZERO": _a([("declare_module", {"project": "$F", "path": "rk/m.py", "implements": ["S-0"]})],
                         {"n": "0"}),
    "UNKNOWN_PROJECT": _a([("get_spine", {"project": "rk-nope"})], {"project": "rk-nope"}, _OFF),
    "ENTRY_ABSENT": _a([("get_entry", {"project": "$F", "id": "S-99999"})], {"id": "S-99999"}),
    "UNKNOWN_SLICE": _a([("review_layer", {"project": "$F", "layer": "S", "slice": "rk-none"})],
                        {"slice": "rk-none"}),
    "SINCE_NOT_NUMBER": _a([("list_events", {"project": "$F", "since": "x"})]),
    "MAX_CHARS_NOT_NUMBER": _a([("review_layer", {"project": "$F", "layer": "S", "max_chars": "x"})]),
    "LAYER_BAD": _a([("get_spine", {"project": "$F", "layer": "Z"})]),
    # transport and routing
    "INVALID_JSON": _a([("http", {"method": "POST", "path": "/inbox", "body": "{"})], source=_OFF),
    "BODY_NOT_OBJECT": _a([("http", {"method": "POST", "path": "/inbox", "body": "[]"})], source=_OFF),
    "UNKNOWN_TOOL": _a([("http", {"method": "GET", "path": "/rk-no-such-route", "body": None})], source=_OFF),
    "METHOD_NOT_ALLOWED": _a([("http", {"method": "PUT", "path": "/inbox", "body": None})], source=_OFF),
    # post_request
    "REQUEST_TYPE_BAD": _a([("post_request", {"type": "zz", "title": "rk"})], source=_OFF),
    "REQUEST_TITLE_REQUIRED": _a([("post_request", {"type": "initiate", "project": "$F"})], source=_OFF),
    "REQUEST_PROJECT_NOT_STRING": _a([("post_request", {"type": "initiate", "title": "rk", "project": 1})],
                                     source=_OFF),
    "REQUEST_PROJECT_REQUIRED": _a([("post_request", {"type": "initiate", "title": "rk"})],
                                   {"type": "initiate"}, _OFF),
    "REQUEST_TARGETS_BAD": _a([("post_request", {"type": "feature", "title": "rk", "project": "$F",
                                                 "targets": "x"})]),
    # get_request, resolve_request (UNKNOWN_MESSAGE by create_project, whose citation travels in the body)
    "UNKNOWN_MESSAGE": _a([("create_project", {"project": "$F", "in_response_to": "msg-999999"})],
                          {"mid": "msg-999999"}, _OFF),
    "RESOLUTION_STATUS_BAD": _a([
        ("post_request", {"type": "initiate", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("resolve_request", {"mid": "$m", "status": "zz"}),
    ], source=_OFF),
    "MESSAGE_CLOSED": _a([
        ("post_request", {"type": "initiate", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("resolve_request", {"mid": "$m", "status": "rejected", "note": "rk"}),
        ("resolve_request", {"mid": "$m", "status": "accepted"}),
    ], {"mid": "$m", "status": "rejected"}, _OFF),
    # create_project, fork_project
    "PROJECT_REQUIRED": _a([("create_project", {"in_response_to": "msg-1"})], source=_OFF),
    "CITATION_REQUIRED": _a([("create_project", {"project": "$F"})], source=_OFF),
    "MESSAGE_NOT_INITIATE": _a([
        ("post_request", {"type": "question", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("create_project", {"project": "$F-new", "in_response_to": "$m"}),
    ], {"mid": "$m", "type": "question"}),
    "PROJECT_EXISTS": _a([
        ("post_request", {"type": "initiate", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("create_project", {"project": "$F", "in_response_to": "$m"}),
    ], {"project": "$F"}),
    "FORK_NAME_BAD": _a([
        ("post_request", {"type": "initiate", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("fork_project", {"project": "$P", "name": "rk bad", "in_response_to": "$m"}),
    ], {"name": "rk bad"}, _OFF),
    # submit_amendment
    "KEY_NOT_STRING": _a([_amend([E_I], idempotency_key=1)]),
    "IDEMPOTENCY_CONFLICT": _a([
        ("raise_issue", {"project": "$F", "target": "$S0", "kind": "additive", "claim": "rk one",
                         "idempotency_key": "rk-key"}),
        ("raise_issue", {"project": "$F", "target": "$S0", "kind": "additive", "claim": "rk two",
                         "idempotency_key": "rk-key"}),
    ], {"key": "rk-key", "project": "$F", "write": "issue"}),
    "UNKNOWN_ISSUE": _a([("submit_amendment", {"project": "$F", "in_response_to": "iss-99999", "entries": [E_I]})],
                        {"iid": "iss-99999"}),
    "ISSUE_OTHER_PROJECT": _a([
        _fork_issue("$S0"),
        ("post_request", {"type": "initiate", "title": "rk", "project": "$F-b"}, {"m": ("id", "msg-")}),
        ("fork_project", {"project": "$P", "name": "$F-b", "in_response_to": "$m"}),
        ("submit_amendment", {"project": "$F-b", "in_response_to": "$iid", "entries": [E_S], "slice": "$SL"}),
    ], {"iid": "$iid", "issue_project": "$F", "project": "$F-b"}),
    "ISSUE_NOT_LIVE": _a([
        _fork_issue("$S0"),
        ("close_issue", {"project": "$F", "iid": "$iid", "status": "rejected", "note": "rk"}),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "entries": [E_S], "slice": "$SL"}),
    ], {"iid": "$iid", "status": "rejected"}),
    "CLOSES_NON_ISSUE": _a([_amend([E_I], closes_issue=True)], {"mid": "$REQ"}),
    "ENTRIES_REQUIRED": _a([_amend([])]),
    "AMENDMENT_UNKNOWN_SLICE": _a([_amend([E_S], slice="rk-none")], {"slice": "rk-none"}),
    "ENTRY_NOT_OBJECT": _a([_amend(["x"])], {"i": "0"}),
    "ENTRY_UNKNOWN_FIELDS": _a([_amend([{**E_I, "zz": 1}])], {"i": "0", "fields": ["zz"], "slice_note": ""}),
    "ENTRY_LAYER_BAD": _a([_amend([{"layer": "Z", "title": "rk"}])]),
    "ENTRY_TITLE_REQUIRED": _a([_amend([{"layer": "B", "derives_from": ["$I0"]}])]),
    "EMITS_INTO_REMOVED": _a([_amend([{**E_I, "emits_into": "x"}])]),
    "DERIVES_PLACEHOLDER": _a([_amend([{**E, "derives_from": ["#0"]}])], {"text": "#0"}),
    "DERIVES_ID_BAD": _a([_amend([{**E, "derives_from": ["zz"]}])], {"detail": "malformed identifier: 'zz'"}),
    "PLACEHOLDER_NOT_POSITION": _a([_amend([{**E_I, "depends_on": ["#x"]}])], {"text": "#x"}),
    "PLACEHOLDER_OUT_OF_RANGE": _a([_amend([{**E_I, "depends_on": ["#5"]}])],
                                   {"text": "#5", "n": "5", "count": "1", "last": "0"}),
    "PLACEHOLDER_SELF": _a([_amend([{**E_I, "depends_on": ["#0"]}])], {"text": "#0"}),
    "DEPENDS_ID_BAD": _a([_amend([{**E_I, "depends_on": ["zz"]}])], {"detail": "malformed identifier: 'zz'"}),
    "SUPERSEDES_ID_BAD": _a([_amend([{**E_I, "supersedes": ["zz"]}])], {"detail": "malformed identifier: 'zz'"}),
    "PRESERVES_WITHOUT_SUPERSEDES": _a([_amend([{**E_I, "preserves_interface": True}])], {"i": "0"}),
    "MIXED_LAYERS": _a([_amend([E_I, {"layer": "A", "title": "rk", "derives_from": ["$B0"]}])],
                       {"layers": ["A", "B"]}),
    "REPLACEMENT_UNASSIGNED": _a([_amend([{"layer": "$ML", "title": "rk", "supersedes": ["$M"]}])],
                                 {"superseded": "$M", "owner": "$SL"}),
    "TEST_TAKES_NO_SLICE": _a([_amend([{"layer": "T", "title": "rk", "derives_from": ["$S0"]}], slice="$SL")]),
    "FIX_ABOVE_TARGET": _a([
        _fork_issue("$S0"),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "entries": [E_I]}),
    ], {"iid": "$iid", "target": "$S0", "target_layer": "spec", "layer": "behaviour"}),
    "FIX_ORIGIN_LAYER": _a([
        _fork_issue("$B0"),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "entries": [E_S], "slice": "$SL"}),
    ], {"iid": "$iid", "target": "$B0"}),
    "MESSAGE_CREATES_NOTHING": _a([
        ("post_request", {"type": "comment", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("submit_amendment", {"project": "$F", "in_response_to": "$m", "entries": [E_I]}),
    ], {"type": "comment"}),
    "MESSAGE_ORIGIN_DEPTH": _a([
        ("post_request", {"type": "verification", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("submit_amendment", {"project": "$F", "in_response_to": "$m", "entries": [E_I]}),
    ], {"type": "verification"}),
    "AMENDMENT_BROKEN_EDGE": _a([
        _fork_issue("$B0"),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid",
                              "entries": [{"layer": "B", "title": "rk orphan", "derives_from": ["I-99999"]}]}),
    ]),
    "AMENDMENT_BREAKS_SLICES": _a([
        _fork_issue("$BS_E1"),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "slice": "$BS_Y",
                              "entries": [{"layer": "$BS_E1L", "title": "rk cycle", "derives_from": "$BS_E1P",
                                           "depends_on": ["$BS_E1"]}]}),
    ]),
    "SLICE_REQUIRED": _a([
        _fork_issue("$S0"),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "entries": [E_S]}),
    ], {"layer": "S"}),
    # split_slice
    "SPLIT_INTO_REQUIRED": _a([("split_slice", {"project": "$F", "slice": "$SL", "members": ["$M"]})]),
    "SPLIT_MEMBERS_REQUIRED": _a([("split_slice", {"project": "$F", "slice": "$SL", "into": "rk-new",
                                                   "members": []})]),
    "MEMBERS_ID_BAD": _a([("split_slice", {"project": "$F", "slice": "$SL", "into": "rk-new", "members": ["zz"]})],
                         {"detail": "malformed identifier: 'zz'"}),
    "SPLIT_UNKNOWN_SLICE": _a([("split_slice", {"project": "$F", "slice": "rk-none", "into": "rk-new",
                                                "members": ["$M"]})], {"slice": "rk-none"}),
    "SLICE_EXISTS": _a([("split_slice", {"project": "$F", "slice": "$SL", "into": "$SL", "members": ["$M"]})],
                       {"into": "$SL"}),
    "SPLIT_NOT_MEMBERS": _a([("split_slice", {"project": "$F", "slice": "$SL", "into": "rk-new",
                                              "members": ["$I0"]})], {"ids": "$I0", "verb": "is", "slice": "$SL"}),
    "SPLIT_BREAKS_SLICES": _a([("split_slice", {"project": "$F", "slice": "$SP_X", "into": "rk-new",
                                                "members": ["$SP_B"]})]),
    # raise_issue, close_issue
    "ISSUE_TARGET_ID_BAD": _a([("raise_issue", {"project": "$F", "target": "zz", "kind": "additive",
                                                "claim": "rk"})], {"detail": "malformed identifier: 'zz'"}),
    "ISSUE_TARGET_REQUIRED": _a([("raise_issue", {"project": "$F", "kind": "additive", "claim": "rk"})]),
    "ISSUE_KIND_BAD": _a([("raise_issue", {"project": "$F", "target": "$S0", "kind": "zz", "claim": "rk"})]),
    "ISSUE_CLAIM_REQUIRED": _a([("raise_issue", {"project": "$F", "target": "$S0", "kind": "additive"})]),
    "ROUND_NOT_INT": _a([("raise_issue", {"project": "$F", "target": "$S0", "kind": "additive", "claim": "rk",
                                          "round": "x"})], {"round": "x"}),
    "REJECT_NEEDS_NOTE": _a([_fork_issue("$S0"),
                             ("close_issue", {"project": "$F", "iid": "$iid", "status": "rejected"})]),
    "ISSUE_MOVE_BAD": _a([_fork_issue("$S0"),
                          ("close_issue", {"project": "$F", "iid": "$iid", "status": "zz", "note": "rk"})],
                         {"iid": "$iid", "status": "open", "requested": "zz"}),
    # score_slicing
    "PROPOSAL_NOT_OBJECT": _a([("score_slicing", {"project": "$F", "proposal": []})]),
    "SCORE_MEMBERS_NOT_LIST": _a([("score_slicing", {"project": "$F", "proposal": {"rk-a": "x"}})],
                                 {"name": "rk-a"}),
    "SCORE_ID_BAD": _a([("score_slicing", {"project": "$F", "proposal": {"rk-a": ["zz"]}})],
                       {"name": "rk-a", "detail": "malformed identifier: 'zz'"}),
    "SCORE_ID_ABSENT": _a([("score_slicing", {"project": "$F", "proposal": {"rk-a": ["S-99999"]}})],
                          {"name": "rk-a", "id": "S-99999"}),
    "SCORE_TWO_SLICES": _a([("score_slicing", {"project": "$F", "proposal": {"rk-a": ["$S0"], "rk-b": ["$S0"]}})],
                           {"id": "$S0", "first": "rk-a", "second": "rk-b"}),
    # get_slice_context, get_work_unit
    "SLICE_ARG_REQUIRED": _a([("get_slice_context", {"project": "$F"})]),
    "CONTEXT_LAYER_BAD": _a([("get_slice_context", {"project": "$F", "slice": "$SL", "layer": "I"})]),
    "CUT_UNSOUND": _a([*_UNSOUND, ("get_slice_context", {"project": "$F", "slice": "$SL"})]),
    "UNIT_ROUTE_ID_BAD": _a([("get_work_unit", {"project": "$F", "entry": "S-0"})],
                            {"detail": "identifier numbers start at 1, got 0"}),
    "ENTRY_IN_NO_UNIT": _a([("get_work_unit", {"project": "$F", "entry": "$I0"})], {"id": "$I0"}),
    # declare_module
    "MODULE_PATH_REQUIRED": _a([("declare_module", {"project": "$F", "implements": ["$S0"]})]),
    "MODULE_IMPLEMENTS_BAD": _a([("declare_module", {"project": "$F", "path": "rk/m.py", "implements": "x"})]),
    "MODULE_LAYER_BAD": _a([("declare_module", {"project": "$F", "path": "rk/m.py", "implements": ["$A0"]})],
                           {"id": "$A0", "layer_name": "architecture"}),
    "MODULE_MIXED": _a([("declare_module", {"project": "$F", "path": "rk/m.py", "implements": ["$S0", "$T0"]})],
                       {"path": "rk/m.py"}),
    # get_plan, audit_diff
    "PLAN_UNSOUND": _a([*_UNSOUND, ("get_plan", {"project": "$F"})]),
    "TOUCHED_NOT_LIST": _a([("audit_diff", {"project": "$F", "touched": "x"})]),
    "EDITABLE_NOT_LIST": _a([("audit_diff", {"project": "$F", "touched": [], "editable_paths": "x"})]),
    # record_audit
    "SCOPE_NOT_LIST": _a([_audit(scope="x")]),
    "SCOPE_REQUIRED": _a([_audit(scope=_DROP)]),
    "SCOPE_NO_SLICE": _a([_audit(scope=["slice:rk-none"])], {"name": "rk-none"}),
    "SCOPE_ID_BAD": _a([_audit(scope=["zz"])], {"detail": "malformed identifier: 'zz'"}),
    "SCOPE_ID_ABSENT": _a([_audit(scope=["S-99999"])], {"id": "S-99999"}),
    "AUDIT_LAYER_BAD": _a([_audit(layer="Z")]),
    "AUDIT_QUESTIONS_BAD": _a([_audit(questions="x")]),
    "AUDIT_OUTCOME_BAD": _a([_audit(outcome="zz")]),
    "AUDIT_ISSUES_BAD": _a([_audit(issues="x")]),
    "AUDIT_NOTE_NOT_STRING": _a([_audit(note=1)]),
    "AUDIT_ISSUES_REQUIRED": _a([_audit(outcome="flagged")]),
    "AUDIT_NOTE_REQUIRED": _a([_audit(scope=["slice:$SL"], layer="slice", outcome="flagged")]),
    "AUDIT_ISSUES_ON_PASS": _a([_audit(issues=["iss-1"])]),
    "AUDIT_ISSUE_ABSENT": _a([_audit(outcome="flagged", issues=["iss-99999"])],
                             {"iid": "iss-99999", "project": "$F"}),
    "AUDIT_AUDITOR_BAD": _a([_audit(auditor=1)]),
    "AUDIT_RUN_ID_BAD": _a([_audit(run_id=1)]),
    # review_layer, get_entry
    "LAYER_REQUIRED": _a([("review_layer", {"project": "$F"})]),
    "AFTER_ID_BAD": _a([("review_layer", {"project": "$F", "layer": "S", "after": "zz"})],
                       {"detail": "malformed identifier: 'zz'"}),
    "ENTRY_ID_BAD": _a([("get_entry", {"project": "$F", "id": "S-0"})],
                       {"detail": "identifier numbers start at 1, got 0"}),
    # submit_proposal
    "PROPOSAL_NOT_MAP": _a([("submit_proposal", {"project": "$F", "proposal": []})]),
    "MEMBERS_NOT_LIST": _a([("submit_proposal", {"project": "$F", "proposal": {"rk-a": "x"}})], {"name": "rk-a"}),
    "UNREADABLE_ID": _a([("submit_proposal", {"project": "$F", "proposal": {"rk-a": ["zz"]}})],
                        {"detail": "malformed identifier: 'zz'"}),
    "NOT_AN_ENTRY": _a([("submit_proposal", {"project": "$F", "proposal": {"rk-a": ["S-99999"]}})],
                       {"id": "S-99999", "project": "$F"}),
    "TWO_OWNERS": _a([("submit_proposal", {"project": "$F", "proposal": {"rk-a": ["$S0"], "rk-b": ["$S0"]}})],
                     {"id": "$S0", "first": "rk-a", "second": "rk-b"}),
    # get_doc
    "NO_DOCUMENT": _a([("get_doc", {"name": "rk-none"})], {"name": "rk-none"}, _OFF),
    # Ship and delegated Ship
    "DELEGATED_REFUSED": _a([("auto_ship", {"project": "$F"})]),
    "EMISSION_RUNNING": _a([
        *_SHIPPABLE,
        ("@hold", {}),
        ("emit_tickets", {"project": "$F", "build": "$G"}, {"run": "run_id"}),
        ("rollback_tickets", {"project": "$F"}),
        ("@release", {}),
    ], {"project": "$F", "run_id": "$run"}),
    "SHIP_BUILD_MISMATCH": _a([*_SHIPPABLE, ("emit_tickets", {"project": "$F", "build": "rk-other"})],
                              {"given": "rk-other", "serving": "$G"}),
    "SHIP_DEAD_END": _a([
        ("@dead_end", {}),
        ("declare_module", {"project": "$F", "path": "dead/end.py", "implements": ["$S_new"]}),
        ("cut_units", {"project": "$F"}),
        ("set_repo", {"project": "$F", "repo": "o/r"}),
        ("@clear", {}),
        ("emit_tickets", {"project": "$F", "build": "$G"}),
    ], {"retired": "$X", "where": "$S_new"}),
    "SHIP_UNIT_CYCLE": _a([  # B superseded by B' depending on A, preserving its interface: A -> B' -> A
        _fork_issue("$CYC_B"),
        ("submit_amendment", {"project": "$F", "in_response_to": "$iid", "slice": "$CYC_S",
                              "entries": [{"layer": "S", "title": "rk cycle", "derives_from": "$CYC_BP",
                                           "depends_on": ["$CYC_A"], "supersedes": ["$CYC_B"],
                                           "preserves_interface": True}]},
         {"B2": ("created", "S-")}),
        ("declare_module", {"project": "$F", "path": "rk/a.py", "implements": ["$CYC_A"]}),
        ("declare_module", {"project": "$F", "path": "rk/b.py", "implements": ["$B2"]}),
        ("cut_units", {"project": "$F"}),
        ("set_repo", {"project": "$F", "repo": "o/r"}),
        ("emit_tickets", {"project": "$F", "build": "$G"}),
    ]),
    # person-only actions
    "CUT_NO_MODULES": _a([
        ("post_request", {"type": "initiate", "title": "rk", "project": "$F"}, {"m": ("id", "msg-")}),
        ("create_project", {"project": "$F", "in_response_to": "$m"}),
        ("cut_units", {"project": "$F"}),
    ], source=_OFF),
    "NO_PROPOSAL_WAITING": _a([("ratify", {"project": "$F"})]),
    "BREAKS_STRUCTURE": _a([
        ("submit_proposal", {"project": "$F", "proposal": {"rk-x": "$BR_X", "rk-y": "$BR_Y"}, "note": "rk"}),
        ("ratify", {"project": "$F"}),
    ]),
    "REPO_REQUIRED": _a([("set_repo", {"project": "$F"})]),
    "REPO_NOT_STRING": _a([("set_repo", {"project": "$F", "repo": 1})]),
    "NOT_A_REPOSITORY": _a([("set_repo", {"project": "$F", "repo": "zz"})], {"repo": "zz"}),
    "LABELS_REQUIRED": _a([("set_labels", {"project": "$F"})]),
    "LABELS_NOT_LIST": _a([("set_labels", {"project": "$F", "labels": "x"})]),
    "LABEL_EMPTY": _a([("set_labels", {"project": "$F", "labels": [""]})]),
    "LABEL_TOO_LONG": _a([("set_labels", {"project": "$F", "labels": ["x" * 51]})], {"label": "x" * 51}),
    "DELEGATION_NOT_BOOL": _a([("set_delegation", {"project": "$F", "enabled": "x"})]),
    # unit-contract endpoints
    "NO_PROMPT": _a([("http", {"method": "GET", "path": "/prompts/zz", "body": None})], {"tier": "zz"}, _OFF),
}


def _swap(value: object, old: str, new: str) -> object:
    """value with every string equal to old (keys included) replaced by new, and old inside a longer
    string replaced where it follows a fixed prefix ('iss-', '#', 'slice:')."""
    if isinstance(value, str):
        if value == old:
            return new
        for prefix in ("iss-", "#", "slice:"):
            if value == prefix + old:
                return prefix + new
        return value
    if isinstance(value, dict):
        return {_swap(k, old, new): _swap(v, old, new) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_swap(v, old, new) for v in value)
    return value


def _quoted(key: str, field: str, old: str, sent: str | None = None) -> dict:
    """ATTEMPTS[key] with the caller's value old replaced by Q (or by sent, Q with its fixed prefix)."""
    base = ATTEMPTS[key]
    value = Q if sent is None else sent
    steps = tuple(_swap(step, old, Q) for step in base["steps"])
    fixed = dict(base["fixed"])
    fixed[field] = [value] if isinstance(fixed[field], list) else value
    return {"source": base["source"], "steps": steps, "fixed": fixed}


QUOTED: dict[tuple[str, str], dict] = {
    ("ID_MALFORMED", "text"): _quoted("ID_MALFORMED", "text", "zz"),
    ("UNKNOWN_SLICE", "slice"): _quoted("UNKNOWN_SLICE", "slice", "rk-none"),
    ("UNKNOWN_MESSAGE", "mid"): _quoted("UNKNOWN_MESSAGE", "mid", "msg-999999"),
    ("FORK_NAME_BAD", "name"): _quoted("FORK_NAME_BAD", "name", "rk bad"),
    ("IDEMPOTENCY_CONFLICT", "key"): _quoted("IDEMPOTENCY_CONFLICT", "key", "rk-key"),
    ("UNKNOWN_ISSUE", "iid"): _quoted("UNKNOWN_ISSUE", "iid", "99999", "iss-" + Q),
    ("AMENDMENT_UNKNOWN_SLICE", "slice"): _quoted("AMENDMENT_UNKNOWN_SLICE", "slice", "rk-none"),
    ("ENTRY_UNKNOWN_FIELDS", "fields"): _quoted("ENTRY_UNKNOWN_FIELDS", "fields", "zz"),
    ("PLACEHOLDER_NOT_POSITION", "text"): _quoted("PLACEHOLDER_NOT_POSITION", "text", "x", "#" + Q),
    ("ROUND_NOT_INT", "round"): _quoted("ROUND_NOT_INT", "round", "x"),
    ("ISSUE_MOVE_BAD", "requested"): _quoted("ISSUE_MOVE_BAD", "requested", "zz"),
    ("SCORE_MEMBERS_NOT_LIST", "name"): _quoted("SCORE_MEMBERS_NOT_LIST", "name", "rk-a"),
    ("SCORE_ID_BAD", "name"): _quoted("SCORE_ID_BAD", "name", "rk-a"),
    ("SCORE_ID_ABSENT", "name"): _quoted("SCORE_ID_ABSENT", "name", "rk-a"),
    ("SCORE_TWO_SLICES", "first"): _quoted("SCORE_TWO_SLICES", "first", "rk-a"),
    ("SCORE_TWO_SLICES", "second"): _quoted("SCORE_TWO_SLICES", "second", "rk-b"),
    ("SCOPE_NO_SLICE", "name"): _quoted("SCOPE_NO_SLICE", "name", "rk-none"),
    ("MEMBERS_NOT_LIST", "name"): _quoted("MEMBERS_NOT_LIST", "name", "rk-a"),
    ("TWO_OWNERS", "first"): _quoted("TWO_OWNERS", "first", "rk-a"),
    ("TWO_OWNERS", "second"): _quoted("TWO_OWNERS", "second", "rk-b"),
    ("NOT_A_REPOSITORY", "repo"): _quoted("NOT_A_REPOSITORY", "repo", "zz"),
    ("LABEL_TOO_LONG", "label"): _quoted("LABEL_TOO_LONG", "label", "x" * 51, Q + "x" * 50),
}
# LABEL_TOO_LONG's Q must still be longer than 50 characters: its label is Q followed by 50 'x'
QUOTED[("LABEL_TOO_LONG", "label")]["steps"] = (
    ("set_labels", {"project": "$F", "labels": [Q + "x" * 50]}),
)
# UNKNOWN_ISSUE's citation must still read as an issue: 'iss-' followed by Q
QUOTED[("UNKNOWN_ISSUE", "iid")]["steps"] = (
    ("submit_amendment", {"project": "$F", "in_response_to": "iss-" + Q, "entries": [E_I]}),
)
# PLACEHOLDER_NOT_POSITION's text must still read as a placeholder: '#' followed by Q
QUOTED[("PLACEHOLDER_NOT_POSITION", "text")]["steps"] = (
    _amend([{**E_I, "depends_on": ["#" + Q]}]),
)

UNQUOTABLE: dict[tuple[str, str], str] = {
    ("ID_UNKNOWN_LAYER", "letter"): "derived from the identifier's first character",
    ("UNKNOWN_PROJECT", "project"): "an address segment",
    ("REQUEST_PROJECT_REQUIRED", "type"): "validated against the type list first",
    ("MESSAGE_NOT_INITIATE", "type"): "validated against the type list when posted",
    ("PROJECT_EXISTS", "project"): "must name an existing project, and project names are address segments",
    ("IDEMPOTENCY_CONFLICT", "project"): "an address segment",
    ("ISSUE_OTHER_PROJECT", "issue_project"): "an address segment",
    ("ISSUE_OTHER_PROJECT", "project"): "an address segment",
    ("MESSAGE_CREATES_NOTHING", "type"): "validated against the type list when posted",
    ("MESSAGE_ORIGIN_DEPTH", "type"): "validated against the type list when posted",
    ("MIXED_LAYERS", "layers"): "each layer is validated first",
    ("REPLACEMENT_UNASSIGNED", "owner"): "an existing slice's name",
    ("SLICE_REQUIRED", "layer"): "validated against the layers first",
    ("SPLIT_UNKNOWN_SLICE", "slice"): "an address segment",
    ("SLICE_EXISTS", "into"): "must name an existing slice",
    ("SPLIT_NOT_MEMBERS", "slice"): "an address segment",
    ("AUDIT_ISSUE_ABSENT", "project"): "an address segment",
    ("NOT_AN_ENTRY", "project"): "an address segment",
    ("NO_DOCUMENT", "name"): "an address segment",
    ("EMISSION_RUNNING", "project"): "an address segment",
    ("NO_PROMPT", "tier"): "an address segment",
}
