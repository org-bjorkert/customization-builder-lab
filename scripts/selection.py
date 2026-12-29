#!/usr/bin/env python3
"""Turn the Run workflow form inputs into the SELECTION value.

Usage: selection.py <catalog.json> [<LoopWorkspace checkout>]

Reads the inputs as JSON from INPUTS_JSON and writes MODE (status or set) and
SELECTION (comma-separated names in catalog order) to GITHUB_ENV.

The form My customizations sends form_state, which says what was installed when
the form was written. The branch is made to match its boxes, so unticked means
removed. The run stops if the branch has changed since.

The form Customize LoopWorkspace opens with empty boxes:

- Ticked boxes: those customizations. Stops if an installed one is not ticked.
- keep: what the builder installed on the branch, plus the customizations in the
  LnL commands of the build workflows. Those commands are removed on publish.

A customization is never left out quietly: anything that cannot be carried over
stops the run before the branch is changed.
"""

import glob
import hashlib
import json
import os
import re
import sys

import strip_lnl

FORM_FIELDS = {"target_repo", "target_branch", "keep", "form_state"}
USE_FORM = "Use the form My customizations, where the installed ones are already ticked."


class Stop(Exception):
    pass


def old_commands(target, catalog):
    """Return {workflow file: names} for the build workflows that have LnL commands."""
    found, problems = {}, []
    for rel in strip_lnl.BUILD_FILES:
        path = os.path.join(target, rel)
        if not os.path.isfile(path):
            continue
        with open(path, encoding="utf-8", newline="") as fh:
            names, bad, _ = strip_lnl.parse(fh.read(), catalog)
        problems += [f"{os.path.basename(rel)}, {p}" for p in bad]
        if names:
            found[os.path.basename(rel)] = names
    return found, problems


def installed(target):
    path = os.path.join(target, "lnl-customizations.json")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)["selection"]
    if glob.glob(os.path.join(target, "patches", "lnl-*")):
        raise Stop("patches/ has lnl-* files but lnl-customizations.json is missing, so what is installed "
                   "is unknown. Delete the lnl-* files in patches/ and run again.")
    return []


def check_commands(found, problems):
    """Stop if the old commands cannot be moved as they are."""
    if problems:
        raise Stop("Your build workflow has customizations that cannot be moved to this builder:\n"
                   + "\n".join(f"- {p}" for p in problems)
                   + "\n\nTo stay with them, keep building as before and do not use this builder. "
                     "To go on without them, delete them from the workflow file and run again.")
    if len({frozenset(n) for n in found.values()}) > 1:
        raise Stop("The build workflows have different customizations. Make them the same and run again:\n"
                   + "\n".join(f"- {f}: {', '.join(n)}" for f, n in found.items()))


def current(catalog, target, repo, branch):
    """Return (names in use on the branch, form_state value). Old commands count as in use."""
    found, problems = old_commands(target, catalog)
    check_commands(found, problems)
    names = set(installed(target)).union(*found.values())
    odd = [n for n in names if not re.fullmatch(r"[A-Za-z0-9_]+", str(n))]
    if odd:
        raise Stop("lnl-customizations.json has names that are not customizations. Restore the file and run again.")
    known = [e["name"] for e in catalog["customizations"]]
    names = [n for n in known if n in names] + sorted(names - set(known))
    files = sorted(os.path.basename(p) for p in glob.glob(os.path.join(target, "patches", "lnl-*")))
    digest = hashlib.sha256(json.dumps([repo, branch, names, files, found], sort_keys=True).encode()).hexdigest()
    return names, f"{len(names)} on {branch} in {repo} ({digest[:8]})"


def compose_form(inputs, catalog, target, repo, branch):
    """Return (mode, names, messages) for the form My customizations."""
    names, state = current(catalog, target, repo, branch)
    if inputs["form_state"] != state:
        raise Stop("The branch has changed since the form was written. Reload the page with the form My "
                   "customizations, check the boxes and run again.")
    known = [e["name"] for e in catalog["customizations"]]
    on = {k for k, v in inputs.items() if k not in FORM_FIELDS and str(v).lower() == "true"}
    if on - set(known):
        raise Stop(f"No longer available: {', '.join(sorted(on - set(known)))}. Untick to go on without.")
    wanted = [n for n in known if n in on]
    if not wanted and not names:
        return "status", [], ["Nothing is installed and no box is ticked."]
    messages = [f"{label}: {', '.join(n)}" for label, n in (
        ("To add", [n for n in wanted if n not in names]),
        ("To remove", [n for n in names if n not in wanted]),
        ("To keep, with the latest patches", [n for n in wanted if n in names])) if n]
    return "set", wanted, messages


def compose(inputs, catalog, target):
    """Return (names, messages) for the form Customize LoopWorkspace. No names = status only."""
    known = [e["name"] for e in catalog["customizations"]]
    on = {k for k, v in inputs.items() if k not in FORM_FIELDS and str(v).lower() not in ("", "false", "none")}
    keep = str(inputs.get("keep")).lower() == "true"
    if on - set(known):
        raise Stop(f"Not available in this builder: {', '.join(sorted(on - set(known)))}. "
                   "Reload the Actions page to get the current form and run again.")
    found, problems = old_commands(target, catalog)

    if not keep and not on:
        messages = [f"{f} has old customization commands for: {', '.join(n)}. Run with only keep ticked to move them here."
                    for f, n in found.items()]
        return [], messages + problems

    check_commands({}, problems)
    if not keep:
        if found:
            raise Stop("Your build workflow still has old customization commands. Run once with only keep "
                       "ticked to move them here, then change the selection.")
        dropped = [n for n in installed(target) if n not in on]
        if dropped:
            raise Stop(f"Installed but not ticked: {', '.join(dropped)}. {USE_FORM}")
        return [n for n in known if n in on], []

    check_commands(found, [])
    before = installed(target)
    gone = [n for n in before if n not in known]
    if gone:
        raise Stop(f"Installed but no longer available: {', '.join(gone)}. "
                   + USE_FORM)
    wanted = set(before).union(*found.values())
    messages = [f"Moved from {f}: {', '.join(n)}" for f, n in found.items()]
    if on:
        messages.append(f"keep is ticked, so these boxes were ignored: {', '.join(n for n in known if n in on)}")
    if not wanted:
        messages.append("Nothing is installed on the branch, so there is nothing to keep.")
    return [n for n in known if n in wanted], messages


def report(text):
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path and text:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text + "\n\n")


def main(argv):
    with open(argv[0], encoding="utf-8") as fh:
        catalog = json.load(fh)
    inputs = json.loads(os.environ.get("INPUTS_JSON") or "{}")
    try:
        target = argv[1] if len(argv) > 1 else "target"
        if inputs.get("form_state"):
            mode, names, messages = compose_form(inputs, catalog, target, os.environ["TARGET_REPO"],
                                                 os.environ["TARGET_BRANCH"])
        else:
            names, messages = compose(inputs, catalog, target)
            mode = "set" if names else "status"
    except Stop as exc:
        report(f"## Nothing was changed\n\n{exc}")
        print("::error::" + str(exc).replace("%", "%25").replace("\n", "%0A"))
        return 2
    report("\n".join(f"- {m}" for m in messages))
    for message in messages:
        print(message)
    selection = ",".join(names)
    print(f"{mode}: {selection or '(none)'}")
    if os.environ.get("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as fh:
            fh.write(f"MODE={mode}\nSELECTION={selection}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
