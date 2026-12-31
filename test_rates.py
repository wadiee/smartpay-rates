import copy
import unittest

import catalog as cat
import check
import gemini
import pages

DAY = "2026-12-28"
URL = "https://bank.example/card"


def sample(**extra):
    card = {"id": "a", "name": "A", "issuer": "Bank", "network": "visa", "baseRate": 1, "source": URL, "reviewed": DAY,
            "rules": [{"id": "a.three", "rate": 3, "categories": ["dining", "gas"], **extra}]}
    return {"schema": 1, "version": "2026-12-28.1", "programs": [], "cards": [card],
            "merchants": [{"id": "shop", "name": "Shop", "category": "other"}]}


def answer(base=1, rules=((3, ["dining", "gas"], "3% dining and gas"),), on_page=True):
    return {"cardOnPage": on_page, "baseRate": base, "baseQuote": "1% elsewhere",
            "rules": [{"rate": r, "categories": c, "merchants": [], "quote": q, "customerChooses": False} for r, c, q in rules]}


class CatalogTests(unittest.TestCase):
    def test_shipped_catalog(self):
        catalog = cat.load()
        self.assertEqual(cat.problems(catalog), [])
        self.assertGreaterEqual(len(catalog["cards"]), 149)

    def test_problems(self):
        for change in (lambda c: c.update(schema=2), lambda c: c.update(version="new"),
                       lambda c: c["cards"].append(c["cards"][0]), lambda c: c["cards"][0].update(baseRate=-1),
                       lambda c: c["cards"][0].update(baseRate=4), lambda c: c["cards"][0].update(source="http://x"),
                       lambda c: c["cards"][0].update(program="none"), lambda c: c["cards"][0]["rules"][0].update(rate=500),
                       lambda c: c["cards"][0]["rules"][0].update(categories=["pets"]),
                       lambda c: c["cards"][0]["rules"][0].update(categories=[]),
                       lambda c: c["cards"][0]["rules"][0].update(merchants=["nobody"]),
                       lambda c: c["cards"][0]["rules"][0].update(validThrough="2026-02-30"),
                       lambda c: c["cards"][0]["rules"][0].update(choiceCount=1)):
            bad = sample()
            change(bad)
            self.assertNotEqual(cat.problems(bad), [])
        self.assertEqual(cat.problems(sample()), [])

    def test_dropped(self):
        new = sample()
        new["cards"] = []
        self.assertEqual(cat.dropped(sample(), new), ["cards: a is missing"])

    def test_apply(self):
        for wanted in ({cat.BASE: 1, "dining": 4, "gas": 4}, {cat.BASE: 1, "dining": 3}, {cat.BASE: 2, "dining": 3, "gas": 3},
                       {cat.BASE: 1, "dining": 5, "gas": 3, "@shop": 5}, {cat.BASE: 1.5}):
            catalog = sample()
            self.assertTrue(cat.apply(catalog, "a", wanted, DAY), wanted)
            card = catalog["cards"][0]
            self.assertEqual(cat.pairs(card["baseRate"], card["rules"]), wanted)
        catalog = sample()
        cat.apply(catalog, "a", {cat.BASE: 1, "dining": 4, "gas": 4}, DAY)
        self.assertEqual(catalog["cards"][0]["rules"], [{"id": "a.three", "rate": 4, "categories": ["dining", "gas"]}])

    def test_apply_leaves_special_cards_alone(self):
        for extra in ({"requirement": "Activate"}, {"validThrough": "2027-03-31"},
                      {"options": [{"name": "Gas", "categories": ["gas"]}], "choiceCount": 1}):
            catalog = sample(**extra)
            before = copy.deepcopy(catalog)
            self.assertFalse(cat.apply(catalog, "a", {cat.BASE: 1, "dining": 4}, DAY))
            self.assertEqual(catalog, before)
        self.assertFalse(cat.apply(sample(), "a", {cat.BASE: 1, "dining": 90, "gas": 90}, DAY))


class PageTests(unittest.TestCase):
    def test_finding_rates(self):
        self.assertEqual(pages.missing("Earn 3X points and 1.5% back", {3, 1.5, 5}), [5])
        self.assertEqual(pages.missing("13% 3.5% 4 bonus points", {3, 4, 5}), [3, 5])

    def test_fingerprint_ignores_everything_but_rates(self):
        one = pages.fingerprint("Welcome! Earn 3% back on dining. Copyright 2026")
        self.assertEqual(one, pages.fingerprint("Hello. Earn 3%  back on dining. Copyright 2026 Bank"))
        self.assertEqual(one, pages.fingerprint("Earn 3% back on dining. 18.49% to 27.49% variable. 10% off tours. 19.99% APR"))
        self.assertNotEqual(one, pages.fingerprint("Welcome! Earn 1.25X on all. Earn 3% back on dining"))
        self.assertNotEqual(one, pages.fingerprint("Welcome! Earn 4% back on dining. Copyright 2026"))

    def test_refusals(self):
        self.assertTrue(pages.refused("Access Denied. You don't have permission"))
        self.assertFalse(pages.refused("Earn 3% on dining"))


class CheckTests(unittest.TestCase):
    PAGE = "3% dining and gas. 4% dining and gas now! 1% elsewhere"

    def state(self, **pages_seen):
        return {"pages": {URL: ["old"]}, "pending": {}, "flags": {}, "unreadable": {}, **pages_seen}

    def run_with(self, reply, catalog=None, state=None, problem=None):
        catalog, state = catalog or sample(), state or self.state()

        def read(card, text):
            if reply is gemini.OutOfQuota:
                raise gemini.OutOfQuota
            return reply, "model"
        return check.run(catalog, state, {URL: (problem, self.PAGE)}, read, DAY), catalog, state

    def test_change_is_proposed(self):
        proposals, catalog, state = self.run_with(answer(rules=((4, ["dining", "gas"], "4% dining and gas now!"),)))
        self.assertEqual(len(proposals), 1)
        self.assertIn("| restaurants | 3 | 4 |", proposals[0])
        self.assertEqual(catalog["cards"][0]["rules"][0]["rate"], 4)
        self.assertEqual(state["pages"][URL], [pages.fingerprint(self.PAGE)])

    def test_page_versions_are_remembered_until_a_rate_changes(self):
        mark = pages.fingerprint(self.PAGE)
        _, _, state = self.run_with(answer())
        self.assertEqual(state["pages"][URL], ["old", mark])
        _, _, state = self.run_with(gemini.OutOfQuota, state=state)
        self.assertEqual(state["pending"], {})
        proposals, catalog, state = check.run(sample(), self.state(), {URL: (None, self.PAGE)}, None, DAY, learn=True), None, None
        self.assertEqual(proposals, [])

    def test_nothing_changes_without_evidence(self):
        for reply in (answer(), None, answer(on_page=False), answer(rules=((9, ["dining"], "9% dining"),)),
                      answer(rules=((9, ["dining"], ""),))):
            proposals, catalog, state = self.run_with(reply)
            self.assertEqual((proposals, catalog), ([], sample()))
            self.assertEqual(len(state["flags"]), 0 if reply == answer() else 1)

    def test_limited_time_rates_are_not_flagged(self):
        catalog = sample()
        catalog["cards"][0]["rules"].append({"id": "a.q", "rate": 5, "categories": ["dining", "transit"], "requirement": "Activate",
                                             "validThrough": "2026-12-31"})
        proposals, _, state = self.run_with(answer(), copy.deepcopy(catalog))
        self.assertEqual((proposals, state["flags"]), ([], {}))
        _, _, state = self.run_with(answer(rules=((4, ["dining", "gas"], "4% dining and gas now!"),)), catalog)
        self.assertEqual(list(state["flags"]), ["a"])

    def test_special_card_is_flagged(self):
        catalog = sample(requirement="Activate")
        proposals, _, state = self.run_with(answer(rules=((4, ["dining", "gas"], "4% dining and gas now!"),)), catalog)
        self.assertEqual((proposals, list(state["flags"])), ([], ["a"]))

    def test_out_of_quota_waits(self):
        _, _, state = self.run_with(gemini.OutOfQuota)
        self.assertEqual((state["pages"][URL], list(state["pending"])), (["old"], [URL]))
        _, _, state = self.run_with(answer(), state=state)
        self.assertEqual(state["pending"], {})

    def test_first_sight_and_unreadable_pages_ask_nothing(self):
        _, _, state = self.run_with(gemini.OutOfQuota, state=self.state(pages={}))
        self.assertEqual((state["pending"], list(state["pages"])), ({}, [URL]))
        _, _, state = self.run_with(gemini.OutOfQuota, problem="HTTP 403")
        self.assertEqual((state["pages"][URL], state["unreadable"]), (["old"], {URL: "HTTP 403"}))

    def test_page_text_cannot_format_or_notify(self):
        self.assertEqual(check.safe("a `b`\n@someone"), "`a b @someone`")


class Credits(unittest.TestCase):
    def test_bad_credits_are_caught(self):
        good = {"id": "a.x", "name": "X", "dollars": 10, "period": "month", "where": "Somewhere", "months": {"12": 35}}
        self.assertEqual(cat.credit_problems({"id": "a", "credits": [good], "creditSource": "https://bank.example"}, set()), [])
        self.assertEqual(cat.credit_problems({"id": "a"}, set()), [])
        self.assertTrue(cat.credit_problems({"id": "a", "credits": [good]}, set()))
        for change in ({"id": "b.x"}, {"dollars": 0}, {"dollars": True}, {"period": "week"}, {"anniversary": True}, {"months": {"13": 5}},
                       {"where": ""}, {"merchants": ["nowhere"]}, {"categories": ["nothing"]}, {"validThrough": "2027-13-01"}, {"extra": 1}):
            card = {"id": "a", "credits": [{**good, **change}], "creditSource": "https://bank.example"}
            self.assertTrue(cat.credit_problems(card, set()), change)


if __name__ == "__main__":
    unittest.main()
