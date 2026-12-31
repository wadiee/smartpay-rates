# Smart Pay card rates

Reward rates for US credit cards, used by the Smart Pay app. Collected from public pages. Not affiliated with or endorsed by any bank. Rates can be wrong or out of date, so check the card's own terms.

## How it works

- Every Monday, **Check rates** opens each card's page. When the wording around a rate changes, Gemini reads the page and the result is compared with `catalog.json`.
- Differences become a pull request showing the old rate, the new rate and the bank's wording. **Merging publishes it. Closing it changes nothing.**
- Anything unclear goes in the issue **Cards to check by hand**, along with pages that refuse automated visitors and dated rates about to end.
- **Publish rates** tests the catalog and puts it on GitHub Pages as `catalog-v1.json`. Phones check once a day.

## Changing a rate by hand

Edit `catalog.json`, open a pull request and merge it. Never remove or rename an ID: saved wallets depend on them. The version is set when publishing. After handling a flagged card, remove it from `flags` in `state.json`.

```sh
python3 -m unittest
python3 check.py
```

## Credits

Cards can have `credits`, such as $10 a month at a certain shop, and a `creditSource` page. The weekly check doesn't read them, so recheck them by hand each January. Older versions of the app ignore them.
