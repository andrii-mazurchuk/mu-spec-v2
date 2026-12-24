"""The refusal catalogue: every refusal the unit answers with a 4xx status, declared once.

Each Refusal holds the running unit's status code and its full message text as a str.format template
whose only fields are the values the running unit inserts: '{x!r}' where it inserts a repr, literal
quotes where it writes them, '{{' and '}}' for a literal brace. A rule raises a refusal by name with
refuse(); nothing between the rule and the caller rewords, merges or downgrades it. Each tool declares
its CheckOrder, the running unit's order, and runs it with run_checks before any change is built, so
the first failing rule decides the refusal.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import NoReturn


@dataclass(frozen=True)
class Refusal:
    name: str  # catalogue key, UPPER_SNAKE
    status: int  # the status code the running unit answers with
    template: str  # the full message text; its only fields are the values the running unit inserts


def _r(name: str, status: int, template: str) -> Refusal:
    return Refusal(name, status, template)


_LISTED = (
    # shared
    _r("ID_MALFORMED", 400, "malformed identifier: {text!r}"),
    _r("ID_UNKNOWN_LAYER", 400, "unknown layer {letter!r}, expected one of ('I', 'B', 'A', 'S', 'T')"),
    _r("ID_NUMBER_ZERO", 400, "identifier numbers start at 1, got {n}"),
    _r("UNKNOWN_PROJECT", 404, "unknown project {project!r}"),
    _r("ENTRY_ABSENT", 400, "{id} does not exist"),
    _r("UNKNOWN_SLICE", 400, "unknown slice {slice!r}"),
    _r("SINCE_NOT_NUMBER", 400, "'since' must be a number"),
    _r("MAX_CHARS_NOT_NUMBER", 400, "'max_chars' must be a number (0 for no cap)"),
    _r("LAYER_BAD", 400, "'layer' must be one of ('I', 'B', 'A', 'S', 'T')"),
    # a stored file that cannot be parsed (CORRUPT STORE)
    _r("STORE_LINE_NOT_JSON", 400, "line {n}: not valid JSON: {detail}"),
    _r("STORE_LINE_NOT_OBJECT", 400, "line {n}: expected an object"),
    _r("STORE_LINE_NO_ID", 400, "line {n}: entry has no 'id'"),
    _r("STORE_LINE_ID_BAD", 400, "line {n}: {detail}"),
    _r("STORE_FIELD_NOT_LIST", 400, "line {n}: {field} must be a list"),
    _r("STORE_FIELD_ID_BAD", 400, "line {n}: {field}: {detail}"),
    _r("STORE_ID_TWICE", 400, "identifier {id} used twice"),
    _r("CUT_LOG_NOT_JSON", 400, "{location}:{n} is not valid JSON: {detail}"),
    _r("CUT_LOG_UNSEEN_UNITS", 400,
       "{location}:{n} names work {unit_word} {keys} whose contents appear in no earlier cut. The log is "
       "truncated or was written by something else, and a cut missing a unit hands out an incomplete write set"),
    _r("UNIT_NO_WRITE_SET", 400,
       "work unit {key} has neither an anchor nor entries, so there is no write set to hand out"),
    _r("EMISSION_LOG_BAD", 400, "{location}:{n} is not an emission: {detail}"),
    _r("ROLLBACK_LOG_BAD", 400, "{location}:{n} is not a rollback: {detail}"),
    # transport and routing, every request, before any tool
    _r("INVALID_JSON", 400, "invalid JSON"),
    _r("BODY_NOT_OBJECT", 400, "body must be an object"),
    _r("UNKNOWN_TOOL", 404, "not found"),
    _r("METHOD_NOT_ALLOWED", 405, "method not allowed"),
    # post_request
    _r("REQUEST_TYPE_BAD", 400,
       "'type' must be one of {types!r} -- the type is what decides how deep a change may reach, so there "
       "is no way to ask for a spec edit directly"),
    _r("REQUEST_TITLE_REQUIRED", 400, "'title' is required"),
    _r("REQUEST_PROJECT_NOT_STRING", 400, "'project' must be a string when given"),
    _r("REQUEST_PROJECT_REQUIRED", 400, "'project' is required for a {type!r} message"),
    _r("REQUEST_TARGETS_BAD", 400, "'targets' must be a list of identifiers when given"),
    # get_request, resolve_request
    _r("UNKNOWN_MESSAGE", 400, "unknown message {mid!r}"),
    _r("RESOLUTION_STATUS_BAD", 400, "resolution status must be 'accepted' or 'rejected'"),
    _r("MESSAGE_CLOSED", 400, "{mid} is already {status}"),
    # create_project, fork_project
    _r("PROJECT_REQUIRED", 400, "'project' is required"),
    _r("CITATION_REQUIRED", 400,
       "'in_response_to' is required -- every change must cite the inbox message that asked for it"),
    _r("MESSAGE_NOT_INITIATE", 400, "{mid} is a {type!r} message; expected one of ('initiate',)"),
    _r("PROJECT_EXISTS", 409, "project {project!r} already exists"),
    _r("FORK_NAME_BAD", 400, "'name' must match ^[A-Za-z0-9_-]+$, got {name!r}"),
    # submit_amendment
    _r("KEY_NOT_STRING", 400, "'idempotency_key' must be a non-empty string"),
    _r("IDEMPOTENCY_CONFLICT", 409,
       "idempotency_key {key!r} was already used in {project!r} for a different {write} -- a key names one "
       "write. Send a new key for a new write"),
    _r("UNKNOWN_ISSUE", 400, "unknown issue {iid!r}"),
    _r("ISSUE_OTHER_PROJECT", 400, "{iid} belongs to project {issue_project!r}, not {project!r}"),
    _r("ISSUE_NOT_LIVE", 400,
       "{iid} is {status}, so it no longer authorises a change -- cite a live issue or an inbox message"),
    _r("ISSUE_TARGET_NOT_ID", 400,
       "{iid} targets {target!r}, which is not an identifier, so there is no layer to originate at"),
    _r("CLOSES_NON_ISSUE", 400,
       "'closes_issue' closes the issue this amendment cites; it cites {mid}, which is not an issue"),
    _r("ENTRIES_REQUIRED", 400, "'entries' must be a non-empty list"),
    _r("AMENDMENT_UNKNOWN_SLICE", 400,
       "unknown slice {slice!r}. A slice comes from ratifying a slicing proposal or from splitting an "
       "existing slice, never from an amendment naming one. Known slices: {known}"),
    _r("ENTRY_NOT_OBJECT", 400, "entries[{i}] must be an object"),
    _r("ENTRY_UNKNOWN_FIELDS", 400,
       "entries[{i}]: unknown field(s) {fields!r}. An entry takes ['body', 'depends_on', 'derives_from', "
       "'layer', 'preserves_interface', 'purpose', 'supersedes', 'title']{slice_note}"),
    _r("ENTRY_LAYER_BAD", 400, "entry layer must be one of ('I', 'B', 'A', 'S', 'T')"),
    _r("ENTRY_TITLE_REQUIRED", 400, "each entry needs a 'title'"),
    _r("EMITS_INTO_REMOVED", 400,
       "'emits_into' is no longer accepted: the cross-cutting type was removed (D6, 10-24) and every slice "
       "is a plain slice. An ambient concern is a foundational slice -- use depends_on"),
    _r("DERIVES_PLACEHOLDER", 400,
       "{text} in 'derives_from': a vertical edge points exactly one layer up, and every entry in one "
       "amendment sits at the same layer, so an entry in this batch is never a legal parent. Cite an "
       "identifier that already exists"),
    _r("DERIVES_ID_BAD", 400, "derives_from: {detail}"),
    _r("PLACEHOLDER_NOT_POSITION", 400,
       "{text!r} is not a position in this amendment -- a placeholder is '#' followed by a zero-based index "
       "into 'entries'"),
    _r("PLACEHOLDER_OUT_OF_RANGE", 400,
       "{text} names position {n}, but this amendment has {count} entries (0..{last})"),
    _r("PLACEHOLDER_SELF", 400, "{text} makes an entry depend on itself, which is a cycle of one"),
    _r("DEPENDS_ID_BAD", 400, "depends_on: {detail}"),
    _r("SUPERSEDES_ID_BAD", 400, "supersedes: {detail}"),
    _r("PRESERVES_WITHOUT_SUPERSEDES", 400,
       "entries[{i}]: 'preserves_interface' says what a supersession leaves intact, and this entry "
       "supersedes nothing"),
    _r("MIXED_LAYERS", 400,
       "an amendment writes entries at one layer, not {layers!r}. Deriving the layer below in the same "
       "session that wrote the layer above claims a derivation nobody performed: the session already knows "
       "why it wrote the parent, so it never reads it. Submit the upper layer and let the next session "
       "derive from what is actually written"),
    _r("REPLACEMENT_UNASSIGNED", 400,
       "{superseded} is in slice {owner!r}, and this amendment names no slice, so its replacement would "
       "land unassigned. Name the slice: \"slice\": \"{owner}\""),
    _r("TEST_TAKES_NO_SLICE", 400,
       "a test entry takes no slice. Its column is the column of the spec entry it derives from, resolved "
       "from the graph whenever anyone asks -- recording it here would be a second copy of that fact, and "
       "the recorded one is what goes stale the first time a slice splits"),
    _r("FIX_ABOVE_TARGET", 400,
       "{iid} is against {target} ({target_layer}); this amendment writes {layer}, above it. A fix that "
       "reaches a higher layer means the error lives there, not in the target -- escalate the issue "
       "(close_issue with status 'escalated' and a note saying which layer is wrong) instead of repairing "
       "upward from here"),
    _r("FIX_ORIGIN_LAYER", 400,
       "{iid} is against {target}, so its fix originates at {target_layer}; this amendment starts at "
       "{layer}. Fix the target's layer first, then propagate downward citing the same issue"),
    _r("MESSAGE_CREATES_NOTHING", 400,
       "a {type!r} message never creates entries -- it records something to consider, and changes nothing "
       "on its own"),
    _r("MESSAGE_ORIGIN_DEPTH", 400,
       "a {type!r} message may only originate at {permitted!r}, but this amendment starts at {layer} "
       "({topmost}). Fixing something lower while the layers above still say the old thing is how the "
       "artifacts start lying -- classify the defect upward first."),
    _r("AMENDMENT_BROKEN_EDGE", 409, "amendment would introduce a broken edge"),
    _r("AMENDMENT_BREAKS_SLICES", 409, "amendment would break the slice structure"),
    _r("SLICE_REQUIRED", 400, "layer {layer!r} is sliced -- a slice name is required"),
    # split_slice
    _r("SPLIT_INTO_REQUIRED", 400, "'into' is required -- the name of the new slice to split into"),
    _r("SPLIT_MEMBERS_REQUIRED", 400, "'members' must be a non-empty list of identifiers to move out"),
    _r("MEMBERS_ID_BAD", 400, "members: {detail}"),
    _r("SPLIT_UNKNOWN_SLICE", 400, "unknown slice {slice!r}. Known: {known}"),
    _r("SLICE_EXISTS", 400,
       "slice {into!r} already exists -- slices split, never merge. Merging destroys identifier locality, "
       "so the operation does not exist in either direction"),
    _r("SPLIT_NOT_MEMBERS", 400,
       "{ids} {verb} not in slice {slice!r} -- a split takes entries out of one slice, and an entry belongs "
       "to exactly one"),
    _r("SPLIT_BREAKS_SLICES", 409, "the split would break the slice structure"),
    # raise_issue, close_issue
    _r("ISSUE_TARGET_ID_BAD", 400, "'target': {detail}"),
    _r("ISSUE_TARGET_REQUIRED", 400,
       "'target' is required -- an issue is filed against an entry, never sent to an agent"),
    _r("ISSUE_KIND_BAD", 400, "'kind' must be one of ('additive', 'semantic')"),
    _r("ISSUE_CLAIM_REQUIRED", 400,
       "'claim' is required and should fit on one line -- the router reads headers only"),
    _r("ROUND_NOT_INT", 400, "invalid literal for int() with base 10: {round!r}"),
    _r("REJECT_NEEDS_NOTE", 400,
       "rejecting needs a reason in 'note' -- why this is not a fault, or why it is out of scope"),
    _r("ISSUE_MOVE_BAD", 400, "{iid} is {status}; it may move to {allowed}, not {requested!r}"),
    # score_slicing
    _r("PROPOSAL_NOT_OBJECT", 400, "'proposal' must be a non-empty object of slice -> ids"),
    _r("SCORE_MEMBERS_NOT_LIST", 400, "{name!r}: members must be a list of identifiers"),
    _r("SCORE_ID_BAD", 400, "{name!r}: {detail}"),
    _r("SCORE_ID_ABSENT", 400, "{name!r}: {id} does not exist"),
    _r("SCORE_TWO_SLICES", 400,
       "{id} is in both {first!r} and {second!r}; an entry belongs to exactly one slice"),
    # get_slice_context, get_work_unit
    _r("SLICE_ARG_REQUIRED", 400, "'slice' is required"),
    _r("CONTEXT_LAYER_BAD", 400, "'layer' must be one of ['B', 'A', 'S', 'T']: intent is not sliced"),
    _r("CUT_UNSOUND", 409, "graph is unsound -- it contains orphaned entries"),
    _r("UNIT_ROUTE_ID_BAD", 400,
       "{detail} -- this route takes either a unit key, as the unit listing reports it, or any entry the "
       "unit contains"),
    _r("ENTRY_IN_NO_UNIT", 400,
       "{id} belongs to no work unit. Either it is not a spec or test entry, or no module implements it -- "
       "an entry nothing implements is in no unit and so is in no piece of work"),
    # declare_module
    _r("MODULE_PATH_REQUIRED", 400, "'path' is required"),
    _r("MODULE_IMPLEMENTS_BAD", 400, "'implements' must be a list of spec identifiers"),
    _r("MODULE_LAYER_BAD", 400,
       "{id} is at {layer_name}; a module implements spec entries or test entries, not the layers above "
       "them"),
    _r("MODULE_MIXED", 400,
       "{path} claims both spec and test entries. A module implements one or the other: a test module and "
       "an implementation module share no entry, which is what puts them in different work units and so on "
       "different branches. A file claiming both merges those units and the separation between writing a "
       "test and writing the code it judges stops being structural"),
    # get_plan, audit_diff
    _r("PLAN_UNSOUND", 409, "graph is unsound -- planning from a broken chain produces code derived from a lie"),
    _r("TOUCHED_NOT_LIST", 400, "'touched' must be a list of file paths"),
    _r("EDITABLE_NOT_LIST", 400, "'editable_paths' must be a list of file paths"),
    # record_audit
    _r("SCOPE_NOT_LIST", 400, "'scope' must be a list of non-empty strings"),
    _r("SCOPE_REQUIRED", 400, "'scope' is required: entry ids and/or slice:<name>"),
    _r("SCOPE_NO_SLICE", 400, "'scope': no slice {name!r}"),
    _r("SCOPE_ID_BAD", 400, "'scope': {detail}"),
    _r("SCOPE_ID_ABSENT", 400, "'scope': {id} does not exist"),
    _r("AUDIT_LAYER_BAD", 400, "'layer' must be one of ('I', 'B', 'A', 'S', 'T', 'slice', 'final', 'delta')"),
    _r("AUDIT_QUESTIONS_BAD", 400, "'questions' must be a list of non-empty strings"),
    _r("AUDIT_OUTCOME_BAD", 400, "'outcome' must be one of ('pass', 'flagged')"),
    _r("AUDIT_ISSUES_BAD", 400, "'issues' must be a list of non-empty strings"),
    _r("AUDIT_NOTE_NOT_STRING", 400, "'note' must be a string"),
    _r("AUDIT_ISSUES_REQUIRED", 400, "'issues' is required when flagged: raise them first"),
    _r("AUDIT_NOTE_REQUIRED", 400,
       "'note' is required when a slice audit flags without issues: say what was flagged"),
    _r("AUDIT_ISSUES_ON_PASS", 400, "'issues' must be empty on a pass"),
    _r("AUDIT_ISSUE_ABSENT", 400, "'issues': {iid} does not exist in {project!r}"),
    _r("AUDIT_AUDITOR_BAD", 400, "'auditor' must be a string"),
    _r("AUDIT_RUN_ID_BAD", 400, "'run_id' must be a string"),
    _r("AUDIT_NOT_RECORDED", 400, "the audit could not be recorded"),
    # review_layer, get_entry
    _r("LAYER_REQUIRED", 400, "'layer' is required"),
    _r("AFTER_ID_BAD", 400, "'after': {detail}"),
    _r("ENTRY_ID_BAD", 400, "id: {detail}"),
    # submit_proposal, and ratify re-checking the stored proposal
    _r("PROPOSAL_NOT_MAP", 400, "'proposal' must map a slice name to its members"),
    _r("MEMBERS_NOT_LIST", 400, "members of {name!r} must be a list"),
    _r("UNREADABLE_ID", 400, "proposal: {detail}"),
    _r("NOT_AN_ENTRY", 400, "{id} is not an entry in {project!r}"),
    _r("TWO_OWNERS", 400,
       "{id} is proposed for both {first!r} and {second!r}. One entry belongs to exactly one slice -- two "
       "owners means two sessions may edit it and neither knows"),
    # get_doc
    _r("NO_DOCUMENT", 404, "no document named {name!r}"),
    # Ship and delegated Ship, before any run starts
    _r("DELEGATED_REFUSED", 409,
       "refused, nothing was written: {names} did not hold. Anything outside the delegation is a person's "
       "press."),
    _r("DELEGATED_CUT_REFUSED", 409, ""),  # no text of its own: its answer is the conditions answer plus 'cut'
    _r("EMISSION_RUNNING", 409, "an emission for {project!r} is already running (run {run_id})"),
    _r("SHIP_BUILD_MISMATCH", 409,
       "this press was checked against build {given}, but this process is {serving}. Reload the page, "
       "check again, and press."),
    _r("SHIP_DEAD_END", 400,
       "a ticket would name a superseded entry with no live successor, so nothing was written: {citations}. "
       "Amend the citing entry, take a cut, and press again."),
    _r("SHIP_UNIT_CYCLE", 400,
       "the work units' own edges form a cycle, so nothing was written: {path}. Every unit in it waits on "
       "the next. Fix the graph, take a cut, and press again."),
    # person-only actions
    _r("CUT_NO_MODULES", 409,
       "no modules are declared, so there is nothing to cut. A work unit is a set of files and the entries "
       "they implement; with no module map every entry is unimplemented and no unit has anything to write"),
    _r("NO_PROPOSAL_WAITING", 400, "no proposal is waiting for ratification"),
    _r("BREAKS_STRUCTURE", 400, "ratifying would break the slice structure: {findings}"),
    _r("REPO_REQUIRED", 400,
       "'repo' is required: 'owner/name', a github.com URL to take one from, or null to clear it"),
    _r("REPO_NOT_STRING", 400, "'repo' must be a string, or null to clear it"),
    _r("NOT_A_REPOSITORY", 400,
       "{repo!r} is not a repository: expected 'owner/name', or a github.com URL to take one from"),
    _r("LABELS_REQUIRED", 400, "'labels' is required: a list of label names, or [] to clear them"),
    _r("LABELS_NOT_LIST", 400, "'labels' must be a list of strings"),
    _r("LABEL_EMPTY", 400, "a label cannot be empty"),
    _r("LABEL_TOO_LONG", 400, "{label!r} is longer than 50 characters"),
    _r("DELEGATION_NOT_BOOL", 400, "'enabled' must be true or false"),
    # unit-contract endpoints
    _r("NO_PROMPT", 404, "no prompt for tier {tier!r}"),
    _r("NO_DASHBOARD", 404, "no dashboard"),
)

CATALOGUE: Mapping[str, Refusal] = MappingProxyType({r.name: r for r in _LISTED})

# the members whose answer carries the text under 'reason' among other fields (form R)
REASON_KEYS: tuple[str, ...] = (
    "SHIP_BUILD_MISMATCH", "SHIP_DEAD_END", "SHIP_UNIT_CYCLE", "DELEGATED_REFUSED", "DELEGATED_CUT_REFUSED",
    "CUT_UNSOUND", "CUT_NO_MODULES", "PLAN_UNSOUND", "AMENDMENT_BROKEN_EDGE", "AMENDMENT_BREAKS_SLICES",
    "SPLIT_BREAKS_SLICES",
)


class Refused(Exception):
    """A refusal raised by the rule that detected it; nothing downstream changes it."""

    def __init__(self, refusal: Refusal, values: Mapping[str, object],
                 extra: Mapping[str, object] | None = None) -> None:
        self.refusal = refusal
        self.values: Mapping[str, object] = MappingProxyType(dict(values))
        self.extra: Mapping[str, object] = MappingProxyType(dict(extra or {}))
        super().__init__(self.message)

    @property
    def status(self) -> int:
        return self.refusal.status

    @property
    def message(self) -> str:
        return self.refusal.template.format(**self.values)


def refuse(name: str, /, *, extra: Mapping[str, object] | None = None, **values: object) -> NoReturn:
    raise Refused(CATALOGUE[name], values, extra)


def refusal_body(r: Refused) -> dict:
    """The plain form E: {'error': message}, the message unaltered."""
    return {"error": r.message}


Check = Callable[["CheckContext"], None]  # returns when the rule holds, raises Refused when it does not
CheckOrder = tuple[tuple[str, Check], ...]  # (step name, check), the running unit's order for one tool


@dataclass(frozen=True)
class CheckContext:
    project: str | None
    state: object | None  # the committed ProjectRecord, or None when the project does not exist
    args: Mapping[str, object]


def run_checks(order: CheckOrder, ctx: CheckContext) -> None:
    """Each check in sequence; the first Refused propagates unchanged and later checks are not run."""
    for _step, check in order:
        check(ctx)


IDEMPOTENCY_WRITE: Mapping[str, str] = MappingProxyType({"submit_amendment": "amendment", "raise_issue": "issue"})
DEAD_END_CITATION = "{key} cites {retired} (in {where})"  # one citation of SHIP_DEAD_END's {citations}
DEAD_END_JOIN = "; "

# refused guarded invariant -> the refusal its attempt meets, after citation, entries and slice checks pass
INVARIANT_RULES: Mapping[str, str] = MappingProxyType({
    "id_never_reused": "ENTRY_UNKNOWN_FIELDS",  # an entry has no identifier field: naming 'id' is unknown
    "amendment_append_only": "IDEMPOTENCY_CONFLICT",  # an admitted amendment's key resent with another body
    "slice_split_never_merge": "SLICE_EXISTS",  # a split into a slice that exists; there is no merge
    "no_cross_slice_write": "SPLIT_NOT_MEMBERS",  # a split moving members its source does not hold
    "slice_dependency_projected": "ENTRY_UNKNOWN_FIELDS",  # no tool has a field for it
    "membership_is_set": "TWO_OWNERS",  # a proposal listing one entry twice, even in one slice
})
INVARIANT_ALSO: Mapping[str, tuple[str, ...]] = MappingProxyType({
    "amendment_append_only": ("AMENDMENT_BROKEN_EDGE",),  # superseding an entry already superseded
    "no_cross_slice_write": ("TWO_OWNERS",),  # a proposal giving one entry two slices
    "membership_is_set": ("SCORE_TWO_SLICES",),  # scoring a proposal listing one entry twice
})
# held without a refusal: no tool offers the attempt
UNREFUSED_INVARIANTS: tuple[str, ...] = ("no_renumbering", "no_amendment_removal", "no_metric_gates")

# the sites where the running unit closes the connection with no HTTP answer; not refusals
NO_ANSWER: tuple[str, ...] = (
    "a body length header that is not an integer",
    "submit_amendment: an edge list (derives_from, depends_on, supersedes) given as a number or true",
    "raise_issue: round given as a list or an object",
    "/stats: an unreadable projects location",
    "/prompts/{tier}: a prompt file that is not UTF-8",
)

# how the differential reaches every key: four disjoint lists whose union is CATALOGUE
STORED_KEYS: tuple[str, ...] = (
    "STORE_LINE_NOT_JSON", "STORE_LINE_NOT_OBJECT", "STORE_LINE_NO_ID", "STORE_LINE_ID_BAD", "STORE_FIELD_NOT_LIST",
    "STORE_FIELD_ID_BAD", "STORE_ID_TWICE", "CUT_LOG_NOT_JSON", "CUT_LOG_UNSEEN_UNITS", "UNIT_NO_WRITE_SET",
    "EMISSION_LOG_BAD", "ROLLBACK_LOG_BAD",
)  # reached only by a stored file
INSTALL_KEYS: tuple[str, ...] = ("NO_DASHBOARD",)  # reached only by an install that lacks the committed page
UNREACHED_KEYS: tuple[str, ...] = ("ISSUE_TARGET_NOT_ID", "AUDIT_NOT_RECORDED", "DELEGATED_CUT_REFUSED")
# reached by a sequence of calls and actions: every other key, in CATALOGUE order
CALL_KEYS: tuple[str, ...] = tuple(
    k for k in CATALOGUE if k not in STORED_KEYS and k not in INSTALL_KEYS and k not in UNREACHED_KEYS
)
