#!/usr/bin/env python3
"""Look for rate changes on the banks' pages. Edits catalog.json and state.json, and writes out/*.md. Publishes nothing.

Usage: python3 check.py            every page
       python3 check.py --pending  only pages left over because the free AI limit ran out
       python3 check.py --learn    record more versions of each page, right after checking the catalog by hand
"""
import argparse
import collections
import datetime as dt
import json
import pathlib
import re

import catalog as cat
import gemini
import pages

# Banks show several versions of a page, so each page keeps the last few versions that were checked.
VERSIONS = 10
STATE = cat.ROOT / "state.json"
OUT = cat.ROOT / "out"


def safe(text):
    """Page text, shown as plain code so it can't format, link or notify."""
    return "`" + re.sub(r"[`\s]+", " ", text).strip()[:200] + "`"


def label(place, merchants):
    return merchants[place[1:]] if place[0] == "@" else cat.CATEGORIES.get(place, place)


def rate(value):
    return "none" if value is None else f"{value:g}"


def describe(card, ours, theirs, answer, model, merchants):
    lines = [f'### {card["issuer"]} {card["name"]}', "", "| Where | We have | Page says |", "|---|---|---|"]
    lines += [f"| {label(p, merchants)} | {rate(ours.get(p))} | {rate(theirs.get(p))} |"
              for p in sorted(ours.keys() | theirs.keys()) if ours.get(p) != theirs.get(p)]
    lines += ["", f'[Bank\'s page]({card["source"]}). Read by {model}. Its wording:', ""]
    return "\n".join(lines + [f"- {safe(q)}" for q in gemini.quotes(answer)])


class Reader:
    """Asks the best model that still has free requests left today."""

    def __init__(self, merchants):
        self.models, self.merchants, self.secret = list(gemini.MODELS), merchants, None

    def read(self, card, text):
        self.secret = self.secret or gemini.key()
        while self.models:
            try:
                return gemini.ask(self.models[0], self.secret, card, self.merchants, text), self.models[0]
            except gemini.OutOfQuota:
                self.models.pop(0)
        raise gemini.OutOfQuota


def run(catalog, state, fetched, read, today, learn=False):
    """Compare fetched pages with the catalog. Returns the proposed changes as Markdown."""
    merchants = {m["id"]: m["name"] for m in catalog["merchants"]}
    seen, pending, flags = state["pages"], state["pending"], state["flags"]
    proposals = []
    for url, (problem, text) in fetched.items():
        if problem:
            state["unreadable"][url] = problem
            continue
        state["unreadable"].pop(url, None)
        mark = pages.fingerprint(text)
        if url not in seen:
            # First sight of a page: the catalog was checked by hand when it was added.
            seen[url] = [mark]
            continue
        if mark in seen[url]:
            pending.pop(url, None)
            continue
        if learn:
            seen[url] = [*seen[url], mark][-VERSIONS:]
            pending.pop(url, None)
            continue
        done = pending.setdefault(url, {"mark": mark, "cards": [], "differs": False})
        if done["mark"] != mark:
            done.update(mark=mark, cards=[], differs=False)
        for card in [c for c in catalog["cards"] if c["source"] == url and c["id"] not in done["cards"]]:
            try:
                answer, model = read(card, text)
            except gemini.OutOfQuota:
                break
            ours = cat.pairs(card["baseRate"], cat.current(card, today))
            theirs = ours
            flags.pop(card["id"], None)
            if answer is None:
                flags[card["id"]] = "The page changed, but the AI gave no usable answer."
            elif not answer["cardOnPage"]:
                flags[card["id"]] = "The page no longer seems to state this card's rates."
            else:
                theirs = cat.pairs(answer["baseRate"], answer["rules"])
                # The AI leaves out limited-time rates, so matching our lasting rate is no change.
                plain = cat.lasting(card, today)
                for place in ours.keys() | plain.keys():
                    if theirs.get(place) == plain.get(place) and place in ours:
                        theirs[place] = ours[place]
                if ours != theirs:
                    text_block = describe(card, ours, theirs, answer, model, merchants)
                    if gemini.unsupported(answer, text):
                        flags[card["id"]] = "The AI saw a change but misquoted the page.\n\n" + text_block
                    elif not cat.apply(catalog, card["id"], theirs, today):
                        flags[card["id"]] = "This card has choices, dates or conditions, so change it by hand.\n\n" + text_block
                    else:
                        proposals.append(text_block)
            done["cards"].append(card["id"])
            done["differs"] |= card["id"] in flags or answer is not None and ours != theirs
        else:
            # After a real change, forget older versions, so that changing back is noticed too.
            seen[url] = [mark] if done["differs"] else [*seen[url], mark][-VERSIONS:]
            pending.pop(url)
    return proposals


def ending(catalog, today, days=30):
    """Dated rates that stop soon with nothing after them. Earlier ones already have a successor."""
    limit = (dt.date.fromisoformat(today) + dt.timedelta(days)).isoformat()
    found = []
    for card in catalog["cards"]:
        last = max((r["validThrough"] for r in card["rules"] if "validThrough" in r), default=None)
        if last and last <= limit:
            found.append(f'- [{card["issuer"]} {card["name"]}]({card["source"]}): {"ended" if last < today else "ends"} {last}')
    return found


def by_hand(catalog, state, manual, today):
    names = {c["id"]: f'{c["issuer"]} {c["name"]}' for c in catalog["cards"]}
    lines = ["Updated by the weekly check. Nothing here has been changed for you.", "", "## Changes to look at", ""]
    lines += [f"**{names[i]}**: {text}\n" for i, text in sorted(state["flags"].items()) if i in names] or ["None."]
    lines += ["", "## Dated rates ending within 30 days", "", *(ending(catalog, today) or ["None."])]
    groups = collections.defaultdict(list)
    for card in catalog["cards"]:
        reason = manual.get(card["id"]) or state["unreadable"].get(card["source"])
        if reason:
            groups[reason].append(f'[{card["issuer"]} {card["name"]}]({card["source"]})')
    lines += ["", f"## Pages the check can't read: {sum(map(len, groups.values()))} cards", ""]
    lines += [f"- **{reason}**: {', '.join(cards)}" for reason, cards in sorted(groups.items())] or ["None."]
    if state["pending"]:
        lines += ["", f'{len(state["pending"])} changed pages are waiting for tomorrow\'s free AI requests.']
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--pending", action="store_true")
    parser.add_argument("--learn", action="store_true", help="accept every page as it is now, without asking the AI")
    args = parser.parse_args()

    today = dt.date.today().isoformat()
    catalog = cat.load()
    state = {"pages": {}, "pending": {}, "flags": {}, "unreadable": {},
             **(json.loads(STATE.read_text()) if STATE.exists() else {})}
    manual = json.loads((cat.ROOT / "manual.json").read_text())
    wanted = collections.defaultdict(set)
    for card in catalog["cards"]:
        if not args.pending or card["source"] in state["pending"]:
            wanted[card["source"]] |= pages.rates(card, today)
    before = {id_ for id_ in state["flags"]}

    fetched = pages.fetch(wanted)
    opened = sum(problem is None for problem, _ in fetched.values())
    if fetched and not args.pending and opened < len(fetched) / 4:
        raise SystemExit(f"Only {opened} of {len(fetched)} pages opened. Leaving everything as it was.")
    merchants = {m["id"]: m["name"] for m in catalog["merchants"]}
    proposals = run(catalog, state, fetched, Reader(merchants).read, today, args.learn)
    live = {card["source"] for card in catalog["cards"]}
    for part in ("pages", "pending", "unreadable"):
        state[part] = {url: value for url, value in sorted(state[part].items()) if url in live}

    if proposals:
        cat.save(catalog)
    STATE.write_text(json.dumps(state, indent=1, ensure_ascii=False) + "\n")
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob("*.md"):
        old.unlink()
    (OUT / "by-hand.md").write_text(by_hand(catalog, state, manual, today))
    if state["flags"].keys() - before:
        (OUT / "new-flags.md").write_text(f'{len(state["flags"].keys() - before)} new card(s) to look at by hand. See the list above.\n')
    if proposals:
        intro = ("Merging this sends these rates to customers' phones. Closing it keeps the current rates.\n\n"
                 "Check each line against the bank's page, including spending limits, which are not checked here.\n\n")
        (OUT / "pull-request.md").write_text(intro + "\n\n".join(proposals) + "\n")
    print(f'{opened} of {len(fetched)} pages read, {len(proposals)} cards to change, {len(state["flags"])} flagged, '
          f'{len(state["pending"])} waiting, {len(state["unreadable"])} unreadable')
    for url, problem in sorted(state["unreadable"].items()):
        print(f"  {problem}: {url}")


if __name__ == "__main__":
    main()
