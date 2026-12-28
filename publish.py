#!/usr/bin/env python3
"""Check catalog.json and write site/ for GitHub Pages. Usage: python3 publish.py LIVE_URL BUILD_NUMBER"""
import datetime as dt
import json
import sys
import urllib.error
import urllib.request

import catalog as cat
from pages import TLS

live_url, build = sys.argv[1], int(sys.argv[2])
new = cat.load()
# Phones only accept a higher version, so every publish gets its own. 100 leaves room for versions set by hand.
new["version"] = f"{dt.datetime.now(dt.timezone.utc):%Y-%m-%d}.{100 + build}"
bad = cat.problems(new)
try:
    with urllib.request.urlopen(live_url, timeout=30, context=TLS) as response:
        old = json.load(response)
    bad += cat.dropped(old, new)
    if cat.order(new["version"]) <= cat.order(old["version"]):
        bad.append(f'version {new["version"]} is not higher than {old["version"]}')
except urllib.error.HTTPError as error:
    if error.code != 404:
        raise
    print("Nothing is published yet")
if bad:
    sys.exit("Not published:\n" + "\n".join(bad))

site = cat.ROOT / "site"
site.mkdir(exist_ok=True)
(site / "catalog-v1.json").write_text(json.dumps(new, separators=(",", ":"), ensure_ascii=False))
(site / "index.html").write_text(
    '<!doctype html><html lang="en"><meta charset="utf-8"><title>Smart Pay card rates</title>'
    "<p>Card reward rates for the Smart Pay app, collected from public pages. Not affiliated with any bank. "
    'Check the card\'s own terms. <a href="catalog-v1.json">Data</a></p></html>')
print(f'Ready: {new["version"]}, {len(new["cards"])} cards')
