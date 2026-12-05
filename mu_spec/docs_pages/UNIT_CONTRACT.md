# Unit contract

mu-spec is a unit in a holonic-node harness. The standard every unit
implements — the HTTP contract, the `units.yaml` manifest, encapsulation
rules — is defined once, canonically, in the gateway repo:
[`holonic-node/docs/UNIT_STANDARDS.md`](https://github.com/lainiwakuraagent-lgtm/holonic-node/blob/main/docs/UNIT_STANDARDS.md).
This file only says what's specific to mu-spec.

## What mu-spec implements

The standard four endpoints (`/health`, `/stats`, `/tools`,
`/prompts/<tier>`) in `mu_spec/server.py`, plus `GET /skills` and
`GET /config`.

Three prompt tiers rather than the minimum one: `default` orients a peer,
`reference` is the authoring contract, and `wayfinding` is how to run an
effort that fills the graph in. `/skills` names the skills such an effort
expects — `wayfinder` and the ones it calls — and declares plainly that none
of them ship from here. Skills have no sharing standard in this system yet,
and a unit that started shipping them would be setting that standard by
accident.

`GET /config` declares every environment variable this unit reads, so the
node can show that a value is *wanted* and not merely unset — `units.yaml`
records what has been set and cannot record what is needed, which is why
nothing on the gateway's dashboard could show that mu-spec wants a GitHub
PAT. It declares only: no value is carried, and there is no write path,
because setting a value is the gateway's job and a unit that configured
itself would be answering a question nobody asked it.

`unit_type: memory`,
`lifecycle: persistent`. No `/trigger`: this unit does no scheduled work.

## The dashboard

**mu-spec serves the page tier, and that required sign-off.**

`GET /dashboard` returns `text/html`: one self-contained file drawing a
five-column derivation graph, served to a human in a browser and framed
below the node's chrome. The bar for this tier is *inexpressible in the
node's panel vocabulary*, not *inconvenient* — see the gateway repo's
`docs/UNIT_STANDARDS.md`, "Taking the page tier requires the standards
owner's sign-off", which is where the rule and the procedure live. A
derivation DAG clears that bar, because no panel kind renders five layers
with same-layer dependency edges between them. Almost nothing else in this
unit does.

**That decision is made and does not need remaking.** What it obliges a
future session here is narrower, and easier to lose: the standard's
page-tier requirements apply to **every change to `dashboard.html`** --
which means every change under `app/`, its source -- not just to the first
one.

Below is not that list — the canonical requirements live in the gateway's
`UNIT_STANDARDS.md` and restating them here would be a second copy that
drifts. This is what is easiest to lose in *this* page: mostly those
requirements, plus one trap that is not one of them.

- Zero absolute fetches. Every path relative, none starting with `/` — an
  absolute one reaches the *node*, which answers with plausible JSON of the
  wrong shape rather than an error.
- No external resources. The page ships as one committed, self-contained
  file -- `mu_spec/dashboard.html`, with its JS, CSS, fonts and icons inline
  -- built from the source in `app/` (`cd app && bun install && bun run
  build`). CI rebuilds it and fails if the committed file differs from a
  fresh build, so edit `app/`, rebuild, and commit both; never hand-edit the
  built file.
- The `holonic-tokens` opt-in and contract token names, so the node's
  injected palette wins when framed and the page still works standalone.
- `aria-pressed` and every selected state derived from **current** state,
  never written at construction. Written once at build time, the control
  describes the mount-time selection permanently and a screen reader
  announces the wrong thing with nothing to contradict it.
- Stored text never becomes markup — requirement 8, and read it there
  rather than here. The short version is that a framed page runs on the
  node's origin, which also serves an unauthenticated `POST /route`, so
  interpolating a stored string completes a path from *get a string into
  this unit* to *drive the node*. Entry bodies arrive through `/inbox`, a
  door open by design.
- The page proven readable **as installed**, through `importlib.resources`
  and never a checkout path — a checkout-relative check passes exactly when
  the real failure happens.
- Degrades on empty, which is the one that rots silently once the store
  fills and nobody opens the empty case again.

- Same-origin only, and no navigation of its own. The topbar and unit
  switcher belong to the node and never unmount; the rail here is in-page
  scope, not navigation.

The one that is **not** a standard requirement is `aria-pressed` derived
from current state. It stays local and stays labelled a trap rather than an
obligation: a standard that collects every past bug stops being read, and
an unread standard fails at the requirements that matter rather than the
ones that do not. It is here because it is what a rewrite of this page
would most plausibly get wrong — pu shipped exactly this bug.

Escaping used to sit beside it. It is upstream now, as requirement 8, and
this file points rather than restates.

`tests/test_dashboard.py` asserts these, one test per item.

**Do not propose a `graph` panel kind to the gateway.** It has been rejected
twice, once here and once with pu, for the same reason each time: a kind
general enough for every unit's graph expresses none of them well, and
adding one for a single unit shapes every other unit's dashboard around that
unit's problem.

The page is deliberately absent from `/tools`: a model offered it would
fetch HTML in place of the data behind it.

`/stats` carries **already-processed** aggregates — counts per layer, mean
change locality, where corrections entered —
with no text and no per-item detail. An analytical unit reads it without
knowing anything about how this unit works. The two exceptions identify the
process rather than describe the graph: `store_root`, the directory it
serves, and `git_sha`, the build it runs (`HOLONIC_GIT_SHA`, the pin the node
injects into every unit, else read from the checkout, else `null`). Everything richer is a
registered tool, reachable by an agent rather than by a scrape.

`/stats` is counts only, because the node polls it and its proxy gives up
at 5s. How many projects are sound and complete, the deepest wave and which
projects hold a chain run every gate and a wave schedule on every project,
so they are at `GET /stats/structure`, in the same envelope (11-10).

There is no `/metrics` endpoint: the standard defines `/stats` with a
`metrics` field inside it, and that is what this implements.

Everything beyond the four is declared in `/tools` — forty-one of them,
covering the inbox, amendments, slice splitting, waves,
the issue queue and its reconciliation, module backlinks, work units and
their cuts, planning, the audit, the slice context, the slicing proposal
awaiting ratification, the measurement surface, and delegated Ship
(`get_delegation`, `auto_ship`).

Several things are routes but deliberately **not** tools: ratifying a slicing
proposal, rejecting one, cutting the project into work units, setting the
repo and labels, Ship and its withdrawal, and granting delegation. Each is a
decision only a person may take — a session that ratified its own proposal
would be cutting the system up on its own authority, and one that cut work
units would be deciding the author had finished revising. They are declared
in `/actions` instead, which discovery never reads.

**Delegated Ship (M33, D2).** `POST /projects/{project}/delegation`
`{enabled, note}` (an action) is a person's standing grant, recorded as a
`delegation` event and in the change log. Under it, `POST
/projects/{project}/auto_ship` (a tool) lets an agent cut and Ship on its
own judgement when every condition holds — `delegation`, `ready`, `gates`,
`st_only`, `shipped` (docs/TICKETS.md §10) — else a 409 naming the ones that
failed, with nothing written. It runs the person's cut and press code,
creates no issue for a unit with none, and records an `auto_ship` event; the
press's completion is the usual `tickets_emitted` event. Every finished Ship
run writes one event with its `run_id`: `tickets_emitted`, or `ship_failed`
when it raised or refused.

Tool names are action-style rather than path echoes, so one route served
under two methods is declared twice under two names.

**Logs.** Lifecycle events are pushed to whichever unit holds the `logs`
role, resolved from `delivery_policy.json` at call time and never named in
code, as `entry_type: project_event`. Best-effort in both directions: the
local log is the durable record, and a logs unit that is down, absent, or
that refuses the type changes nothing here.

**Change log.** Every POST, admitted or refused, appends one `mutation`
event to the lifecycle log (`lifecycle.jsonl` in the state root): route,
`actor` (the body field, else the `X-Actor` header, else `unknown`), status,
body and result clipped to ~2 KB, and for the manifest setters and proposal
rulings a `was` holding the value replaced. Read it with
`GET /projects/{project}/events?kind=mutation&since=N`, or unit-wide with
`GET /events?kind=mutation&since=N` — the only read that reaches a write
naming no project (an unrouted POST, an initiate without one). The
unit-wide read is a route, not a tool: tracing a bad write is a person's
job. The dashboard sends `actor: "dashboard"` on every POST. Ordinary work
never loads it, and a write that cannot be logged still succeeds.

**Audits.** `POST /projects/{project}/audits` (`record_audit`) records one
audit run as an `audit` event — a pass as much as a flag: `scope` (entry
ids and/or `slice:<name>`), `layer` (a layer letter, `slice`, `final` or
`delta`), `questions`, `outcome` (`pass` | `flagged`), `issues` (required
when flagged, empty on a pass), `auditor`, `run_id`. References only; it
refuses with 400 only a name that does not exist, and never judges, scores
or gates. Read back with `GET /projects/{project}/events?kind=audit`. The inbox and
issue queue are append-only too: resolving or closing appends a new line
for the same id, carrying `resolution.at` and `resolution.by`.

## Private storage

One directory, learned from `HOLONIC_STATE_DIR`, holding the projects
under `projects/` -- the standard's "Private storage" section. `--root`
and the older `MU_SPEC_ROOT` both still override it, in that order, so an
existing deployment pinning either keeps working untouched.

## What's specific to mu-spec

The derivation graph of a project: a five-layer specification — intent,
behaviour, architecture, implementation spec, code — in which every entry
declares what it derives from. Those edges make the blast radius of any
change mechanically computable, which is what makes review of agent-built
software affordable.

Distinct from the other memory units: one holds best-effort keyword-matched
agent memory, another append-only session and judgment logs. This one holds
an authoritative, append-only, identifier-stable graph, and is the guardian
of the invariants that keep it sound — identifiers never reused or
renumbered, slice membership a set rather than a range, amendments
append-only, slices splitting but never merging.

**It computes; it never reasons and never executes.** Mechanical operations —
admission gates, spine generation, graph traversal, wave assignment,
spec-diff resolution — belong here precisely so a session cannot skip them.
Authoring entries, classifying corrections, and
declaring what could not be derived belong to whoever calls this one.

It also never runs git. The diff audit takes the touched paths as an
argument; the caller runs git and passes them in.

One rule spans the measurement surface: **it reports and never refuses.**
Gates block on what is definitionally broken. A metric is a proxy for a
question nobody can answer yet, and a proxy must never be given the authority
of a certainty.
