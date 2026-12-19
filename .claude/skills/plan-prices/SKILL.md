---
name: plan-prices
description: Check published list prices for every plan jacked can show. Re-read each source page in jacked/data/plan_prices.json and report what moved. Do not guess a number the page did not print. Edit that file only when asked to apply the quoted numbers.
---

# Check plan prices

`jacked/data/plan_prices.json` is the list jacked shows. The usage-window catalog is a different file. Do not put a price in `usage_plans.json`.

A card shows a row only when `provider`, `subscription_type` and `rate_limit_tier` all match the account. An account with a tier does not inherit a parent row. `attach: false` is still checked here and is not shown on a card. Two seat prices and no stored seat type stay `attach: false`. Grok and Antigravity cards stay blank until those accounts store a subscription type. Do not invent that stored string, and do not read a live auth file.

## Check

1. Read `jacked/data/plan_prices.json`. The numbers in that file are the claim. This skill does not keep a second copy.
2. Scrape each distinct `source` with the firecrawl CLI. US list, markdown, HTML pages only:

   ```
   firecrawl scrape <url> --format markdown --country US
   ```

   Never pass a PDF URL. Never pass `--max-pages`. On 2026-12-19 this machine's scrape body had no `parsers` field. If the CLI grows a parsers option, set it to an empty list. A page that comes back in another currency is not the USD list. Scrape again with `--country US`, or say the USD figure is missing.
3. For each row, compare `amount`, `display`, `usage_multiple`, `compared_to`, `multiple_scope` and every number in `note` to a sentence on that page. A number in the note that the page no longer prints is drift. A plan on the page that no row and no note mentions is drift.
4. These are not the subscription price: API credits printed beside a plan, a tax line, and an annual per-month figure when the row is the monthly list. The old plan name (Max 20x on Ultra) is not the current multiple. Read the multiple the page prints now.
5. Do not edit the file unless asked to apply the quoted numbers. Then change only the fields whose page sentence was shown, and say a release ships the file.

## Report

One line per drift, then the rows that still match:

`provider / subscription_type / tier: file <value> | page "<quote>" | <url>`

No number that the page did not print. `attach: false` rows are in the report too.
