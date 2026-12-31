"""Rules for catalog.json: checking it, comparing it, and applying simple rate changes."""
import datetime as dt
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parent
PATH = ROOT / "catalog.json"

# Apps already installed reject the whole file if it uses a word they don't know, so these lists are frozen.
CATEGORIES = {
    "dining": "restaurants", "groceries": "supermarkets", "superstore": "Walmart, Target and other superstores",
    "wholesaleClub": "warehouse clubs", "gas": "gas stations", "evCharging": "electric vehicle charging",
    "transit": "local transit, commuting, taxis and rideshare", "airline": "flights booked with any airline",
    "hotel": "hotels booked directly with any hotel", "otherTravel": "general travel such as car rental and cruises",
    "drugstore": "drugstores", "homeImprovement": "home improvement stores", "departmentStore": "department stores",
    "onlineRetail": "online shopping", "streaming": "streaming services", "entertainment": "entertainment and tickets",
    "fitness": "gyms and fitness", "telecom": "phone, internet and cable", "utilities": "home utilities",
}
ALL_CATEGORIES = {*CATEGORIES, "other"}
NETWORKS = {"visa", "mastercard", "amex", "discover"}
VERSION = r"\d{4}-\d{2}-\d{2}\.\d{1,4}"
BASE = "everything else"
# Newer versions of the app may know more periods. Older ones skip a credit they can't read.
CREDIT_PERIODS = {"month", "quarter", "half", "year"}
CREDIT_KEYS = {"id", "name", "dollars", "period", "where", "months", "anniversary", "enroll", "merchants", "shops", "categories", "validThrough"}


def load(path=PATH):
    return json.loads(pathlib.Path(path).read_text())


def save(catalog, path=PATH):
    pathlib.Path(path).write_text(json.dumps(catalog, indent=1, ensure_ascii=False))


def is_day(text):
    try:
        return isinstance(text, str) and len(text) == 10 and bool(dt.date.fromisoformat(text))
    except ValueError:
        return False


def is_rate(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value <= 50


def problems(catalog):
    """Everything the app would reject, plus rates too high to be real."""
    found = []
    if catalog.get("schema") != 1:
        found.append("schema must be 1")
    if not re.fullmatch(VERSION, str(catalog.get("version"))):
        found.append("version must be yyyy-MM-dd.N")
    ids = {"card": [c["id"] for c in catalog["cards"]], "program": [p["id"] for p in catalog["programs"]],
           "merchant": [m["id"] for m in catalog["merchants"]],
           "rule": [r["id"] for c in catalog["cards"] for r in c["rules"]]}
    for kind, all_ids in ids.items():
        found += [f"duplicate {kind} {i}" for i in {i for i in all_ids if all_ids.count(i) > 1}]
    for program in catalog["programs"]:
        if not program["defaultCentsPerPoint"] > 0:
            found.append(f'{program["id"]}: value must be positive')
    for merchant in catalog["merchants"]:
        if merchant["category"] not in ALL_CATEGORIES or set(merchant.get("acceptedNetworks") or []) - NETWORKS:
            found.append(f'{merchant["id"]}: unknown category or network')
    for card in catalog["cards"]:
        name = card["id"]
        if not (card["name"] and card["issuer"]) or card["network"] not in NETWORKS:
            found.append(f"{name}: bad name, issuer or network")
        if "program" in card and card["program"] not in ids["program"]:
            found.append(f"{name}: unknown program")
        if not str(card.get("source")).startswith("https://"):
            found.append(f"{name}: missing source")
        if not is_day(card.get("reviewed")):
            found.append(f"{name}: missing review date")
        if not is_rate(card["baseRate"]):
            found.append(f"{name}: bad base rate")
            continue
        for rule in card["rules"]:
            options = rule.get("options", [])
            places = [*rule.get("categories", []), *(c for o in options for c in o["categories"])]
            merchants = rule.get("merchants", [])
            if not is_rate(rule["rate"]) or rule["rate"] < card["baseRate"]:
                found.append(f'{rule["id"]}: bad rate')
            if not (rule.get("categories") or merchants or options):
                found.append(f'{rule["id"]}: covers nothing')
            if set(places) - ALL_CATEGORIES:
                found.append(f'{rule["id"]}: unknown category')
            if {*merchants, *rule.get("excludedMerchants", [])} - set(ids["merchant"]):
                found.append(f'{rule["id"]}: unknown merchant')
            if any(k in rule and not is_day(rule[k]) for k in ("validFrom", "validThrough")):
                found.append(f'{rule["id"]}: bad date')
            count = rule.get("choiceCount", 0)
            if count != 0 if not options else not 1 <= count <= len(options):
                found.append(f'{rule["id"]}: bad choice count')
            cap = rule.get("cap")
            if cap and (type(cap["dollars"]) is not int or cap["period"] not in ("month", "quarter", "year")):
                found.append(f'{rule["id"]}: bad cap')
        found += credit_problems(card, set(ids["merchant"]))
    credit_ids = [c["id"] for card in catalog["cards"] for c in card.get("credits", [])]
    found += [f"duplicate credit {i}" for i in {i for i in credit_ids if credit_ids.count(i) > 1}]
    return sorted(found)


def credit_problems(card, merchants):
    credits = card.get("credits", [])
    found = [] if not credits or str(card.get("creditSource")).startswith("https://") else [f'{card["id"]}: missing credit source']
    for credit in credits:
        name = credit["id"]
        amounts = [credit.get("dollars"), *credit.get("months", {}).values()]
        if not name.startswith(card["id"] + ".") or set(credit) - CREDIT_KEYS or not (credit.get("name") and credit.get("where")):
            found.append(f"{name}: bad credit")
        if any(isinstance(a, bool) or not isinstance(a, (int, float)) or not 0 < a <= 2000 for a in amounts):
            found.append(f"{name}: bad amount")
        if credit.get("period") not in CREDIT_PERIODS or (credit.get("anniversary") and credit["period"] != "year"):
            found.append(f"{name}: bad period")
        if credit.get("months") and (credit["period"] != "month" or set(credit["months"]) - {str(m) for m in range(1, 13)}):
            found.append(f"{name}: bad months")
        if set(credit.get("merchants", [])) - merchants or set(credit.get("categories", [])) - ALL_CATEGORIES:
            found.append(f"{name}: unknown merchant or category")
        if "validThrough" in credit and not is_day(credit["validThrough"]):
            found.append(f"{name}: bad date")
    return found


def dropped(old, new):
    """IDs customers' saved wallets may refer to that are gone."""
    return sorted(f"{kind}: {i} is missing" for kind in ("cards", "programs", "merchants")
                  for i in {x["id"] for x in old[kind]} - {x["id"] for x in new[kind]})


def order(version):
    return [int(part) for part in re.split(r"[-.]", version)]


def current(card, today):
    return [r for r in card["rules"] if r.get("validFrom", "") <= today and r.get("validThrough", "9999") >= today]


def places(rule):
    return [*rule.get("categories", []), *("@" + m for m in rule.get("merchants", [])),
            *(c for option in rule.get("options", []) for c in option["categories"])]


def pairs(base, rules):
    """Every {where: rate} the rules promise. The best rate wins where they overlap."""
    best = {BASE: float(base)}
    for rule in rules:
        if rule["rate"] > base:
            for place in places(rule):
                best[place] = max(best.get(place, 0), float(rule["rate"]))
    return best


def lasting(card, today):
    """What the card earns without limited-time rates or ones the customer must activate."""
    return pairs(card["baseRate"], [r for r in current(card, today) if "validThrough" not in r and "requirement" not in r])


def number(value):
    return int(value) if float(value).is_integer() else value


def apply(catalog, card_id, wanted, today):
    """Change one card so that it promises `wanted`. False means a person has to do it; the catalog is then unchanged."""
    index = next(i for i, c in enumerate(catalog["cards"]) if c["id"] == card_id)
    card = json.loads(json.dumps(catalog["cards"][index]))
    rules = current(card, today)
    now = pairs(card["baseRate"], rules)
    if any(k in rule for rule in card["rules"] for k in ("options", "requirement", "validFrom", "validThrough")):
        return False
    card["baseRate"] = number(wanted[BASE])
    left = {p for p in now.keys() | wanted.keys() if p != BASE and now.get(p) != wanted.get(p)}
    for rule in rules:
        targets = {wanted.get(p) for p in places(rule)}
        if len(targets) == 1 and None not in targets and set(places(rule)) & left:
            left -= set(places(rule))
            rule["rate"] = number(targets.pop())
    for rule in rules:
        rule_left = {p for p in places(rule) if p in left}
        if "categories" in rule:
            rule["categories"] = [c for c in rule["categories"] if c not in rule_left]
        if "merchants" in rule:
            rule["merchants"] = [m for m in rule["merchants"] if "@" + m not in rule_left]
    card["rules"] = [r for r in card["rules"] if places(r)]
    for rate in sorted({wanted[p] for p in left if p in wanted}, reverse=True):
        added = sorted(p for p in left if wanted.get(p) == rate)
        rule = {"id": f"{card_id}.{today.replace('-', '')}-{rate:g}", "rate": number(rate)}
        if categories := [p for p in added if p[0] != "@"]:
            rule["categories"] = categories
        if merchants := [p[1:] for p in added if p[0] == "@"]:
            rule["merchants"] = merchants
        card["rules"].append(rule)
    card["reviewed"] = today
    changed = {**catalog, "cards": [*catalog["cards"][:index], card, *catalog["cards"][index + 1:]]}
    if pairs(card["baseRate"], current(card, today)) != wanted or problems(changed):
        return False
    catalog["cards"] = changed["cards"]
    return True


if __name__ == "__main__":
    import sys
    bad = problems(load())
    sys.exit("\n".join(bad) if bad else print("catalog.json is valid"))
