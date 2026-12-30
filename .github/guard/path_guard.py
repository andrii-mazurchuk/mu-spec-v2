#!/usr/bin/env python3
"""Path-guard: fail a PR whose diff leaves its unit's write_set.

Runs in the TARGET repo's CI, next to muspec_sidecar.py. Answers one question
mechanically -- did this branch touch only what its unit was permitted to
touch -- so that no agent has to be trusted to answer it, and Lain never has to
audit a diff for scope.

Because write sets are disjoint across kinds (and mu-spec structurally refuses
a module claiming both a spec and a test identifier), this one check also
enforces "the implementer never modifies tests" and "nobody touches CI", with
no separate rule for either.

Scope comes from the ISSUE, never from the branch. Anything the agent can write
is not evidence about what it was allowed to write.

    python3 path_guard.py --repo owner/name --branch S-76 --base main
"""

import argparse
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request

import muspec_sidecar as sidecar

API = os.environ.get("GITHUB_API_URL", "https://api.github.com")


def _gh(path, token):
    req = urllib.request.Request(
        API + path,
        headers={"Authorization": "Bearer " + token,
                 "Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8"))


def unit_issue(repo, key, token):
    """The issue for this unit key, from its labels.

    Found by label rather than by issue number: a withdrawal re-emits a unit
    with a NEW number, so a number is not a durable identity for a unit. And
    among several emissions of one unit, the highest cut_seq wins -- a lower cut
    still open is stale, not work.
    """
    test = re.search(r"-T\d*$", key)       # S-n-T, or a split part S-n-T1, S-n-T2 ... (mu-spec 79dca78)
    anchor = key[:test.start()] if test else key
    kind = "test" if test else "implementation"
    if key.endswith(sidecar.WITHDRAWAL_SUFFIX):  # S-n!withdrawn: Ship's removal request (TICKETS.md 4a)
        anchor, kind = key[:-len(sidecar.WITHDRAWAL_SUFFIX)], "withdrawal"
    label = "mu-spec:%s" % anchor

    def matching(issues):
        out = []
        for issue in issues:
            names = [l["name"] for l in issue.get("labels", [])]
            if "kind:%s" % kind not in names:
                continue
            try:
                block = sidecar.parse(issue.get("body") or "")
            except sidecar.Malformed:
                continue                   # not a unit we can guard; not ours to fix here
            if block["key"] == key:
                out.append((block["cut_seq"], issue["number"], block))
        return out

    found = []
    for state in ("open", "all"):          # prefer open; fall back for a merged re-run
        found = matching(_gh("/repos/%s/issues?state=%s&labels=%s&per_page=100"
                             % (repo, state, urllib.request.quote(label)), token))
        if not found:
            # A revised unit keeps its sidecar key (S-178-T) but is labelled with its new
            # anchor (mu-spec:S-224): scan every issue of this kind and match the key. Also when the
            # label holds only issues of another kind or key (a withdrawal shares its unit's anchor
            # label: S-742 vs 'S-742-T: withdrawn after #889', 12-30).
            issues, page = [], 1
            while True:
                batch = _gh("/repos/%s/issues?state=%s&labels=%s&per_page=100&page=%d"
                            % (repo, state, urllib.request.quote("kind:%s" % kind), page), token)
                issues += batch
                if len(batch) < 100:
                    break
                page += 1
            found = matching(issues)
        if found:
            break

    if not found:
        raise SystemExit(
            "path-guard: no issue found for unit %s (label %s, kind:%s).\n"
            "Refusing to pass: scope must come from the issue, and there is no "
            "issue to read it from." % (key, label, kind))

    found.sort()
    return found[-1][1], found[-1][2]


def changed_paths(base):
    """Paths this branch changed against the base, rename-aware.

    Uses the merge base rather than a two-dot diff: a two-dot diff against a
    moved base attributes other people's commits to this branch, which fails a
    correct PR and teaches everyone to ignore the guard.
    """
    merge_base = subprocess.run(["git", "merge-base", "HEAD", base],
                                capture_output=True, text=True, check=True).stdout.strip()
    out = subprocess.run(["git", "diff", "--name-only", "--diff-filter=ACMRD",
                          merge_base, "HEAD"],
                         capture_output=True, text=True, check=True).stdout
    return [p for p in out.splitlines() if p.strip()]


# Generated files no unit owns, each with the manifest of its sources. The page is refreshed by the
# developer's publish step (pagebuild.check.publish), never by a unit; forge runs that step and commits
# the page into the unit's PR before merging. It may change here only beside a change to one of its
# sources, and its bytes are proven by the pytest ratchet's tests/test_page_build.py (page_differs):
# a page that is not a fresh build of the sources fails CI on its own. Forge PU 86e82670, 2026-12-26.
GENERATED = {"mu_spec/dashboard.html": "dashboard/manifest.txt"}


def generated_exempt(changed, root="."):
    """The generated paths in `changed` that may sit outside the write_set: those whose sources
    (the manifest, or a file it lists) changed in the same diff."""
    out = []
    for page, manifest in GENERATED.items():
        if page not in changed:
            continue
        try:
            with open(os.path.join(root, manifest), encoding="utf-8") as f:
                entries = [e for e in f.read().splitlines() if e]
        except OSError:
            continue                      # no manifest: nothing to tie the page to, so no exemption
        folder = os.path.dirname(manifest)
        sources = {manifest} | {"%s/%s" % (folder, e) for e in entries}
        if sources & set(changed):
            out.append(page)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", required=True)
    ap.add_argument("--branch", required=True, help="the unit key, verbatim")
    ap.add_argument("--base", default="origin/main")
    args = ap.parse_args()

    token = os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("path-guard: GITHUB_TOKEN unset; cannot read the unit's scope")

    # The branch name IS the unit key -- no transform on either side. If this
    # raises, the branch was not created from a unit key and the guard has
    # nothing to check it against.
    key = sidecar.branch_name(args.branch)

    number, block = unit_issue(args.repo, key, token)
    if block["kind"] == "withdrawal":
        # its scope: `remove` plus the withdrawn unit's own last write set, read from that issue (forge does the same)
        orig = _gh("/repos/%s/issues/%d" % (args.repo, block["withdrawn_after"]), token)
        try:
            withdrawn = sidecar.parse(orig.get("body") or "")
        except sidecar.Malformed:
            withdrawn = {}
        block = sidecar.withdrawal_scope(block, withdrawn)
    write_set = block["write_set"]
    changed = changed_paths(args.base)
    exempt = generated_exempt(changed)
    # C (forge PU 8af8d739): a separate tester's frozen tests for this unit, written before the code from the
    # contract's numbered Tests items. Only projects with test_rules.acceptance on have them.
    frozen = "tests/forge/%s/" % key
    violations = [p for p in sidecar.outside_write_set(changed, write_set)
                  if p not in exempt and not p.startswith(frozen)]
    for p in exempt:
        print("  generated, beside a change to its sources (proven by test_page_build): %s" % p)

    print("unit %s (issue #%d, cut %s)" % (key, number, block["cut_seq"]))
    print("  write_set (%d):" % len(write_set))
    for p in write_set:
        print("    %s" % p)
    print("  changed (%d):" % len(changed))
    for p in changed:
        print("    %s%s" % ("!! " if p in violations else "   ", p))

    if not violations:
        print("\nPASS: every changed path is inside the unit's write_set.")
        return 0

    print("\nFAIL: %d path(s) outside the write_set of %s:" % (len(violations), key))
    for p in violations:
        print("    %s" % p)
    print("""
Two different things look like this, and they are not the same:

  The agent overreached. Normal. Revert the out-of-scope changes; if the work
  genuinely needs them, it is a different unit and belongs in a different issue.

  The write_set is wrong. An INCIDENT, not a PR problem. If every changed path
  is genuinely required by this unit's contract, then mu-spec's module map is
  stale and the fix is upstream. Escalate rather than widening anything here.

Never edit this workflow, the write_set, or the issue body to make this pass.""")
    return 1


if __name__ == "__main__":
    sys.exit(main())
