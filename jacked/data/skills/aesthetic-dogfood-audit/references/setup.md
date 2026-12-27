# Dogfood audit: set up the run

## When to use this — vs `/qa` and `/ux`

This is the **comprehensive end-to-end dogfood** — the widest and deepest of the three:
- **This skill** — walk the WHOLE product as EVERY persona, judging both **function**
  (does each flow actually work + show correct data) and **finish** (does it look right
  and is it discoverable). Use it for "evaluate the entire product", "dogfood it",
  "go through every persona and workflow".
- **`/qa`** — does a *specific change* work? Visual + interaction + console checks scoped
  to the changed UI. Faster, single-agent, change-scoped.
- **`/ux`** — a parallel multi-aspect UX review across pages. Lighter than this full
  persona×journey crawl.

When in doubt and the ask is "look at the whole thing / is it any good", it's this one.

## Step A, options 1 to 3: an isolated copy

1. **A PR / preview / ephemeral environment** — a Vercel / Netlify / Cloudflare Pages preview
   deploy, a Railway per-PR review app, a Heroku review app, any per-branch env. Find it from
   the PR's deploy checks (`gh pr checks`, the "View deployment" links) or the CI config.
   Convenient, but a preview URL by itself does NOT prove its DB or integrations are isolated
   (see Step B) — verify before trusting it.
2. **Spin it up locally yourself** — the FULL stack: the dev server (`package.json`
   `dev`/`start`, a `Makefile`/`justfile` target, `docker compose up`, a `Procfile`,
   `manage.py runserver`, `rails s`, `uv run`/`flask run`) AND a local database with
   **seed/fixture data** (a `docker compose` DB, a SQLite file, a `seed`/`migrate`/`fixtures`
   command). Load `.env.local`/`.env.example`, start it **in the background**, `curl` the
   root/health until it serves. This is the default and the easiest one to *prove* isolated.
3. **A disposable staging/sandbox** the user names and confirms is safe — fake data only.

## Repo-callable — point it at a repo and go

Auto-detect the rest, exactly as `/qa` does (read `~/.claude/skills/qa/SKILL.md` Steps 1, 4, 5):
1. **Browser tool** — Chrome DevTools MCP (preferred) → Playwright MCP → Claude-in-Chrome
   → `agent-browser` CLI. If none, print the setup hint and stop.
2. **App URL** — the **isolated** instance from above (preview env, or spin one up); use
   `$ARGUMENTS` only if it's explicitly a safe isolated/throwaway URL. Detect a running server
   with `lsof -i -P -sTCP:LISTEN | grep -E ':(3000|3001|4200|5000|5173|5174|8000|8080|8765|8888) '`.
3. **Personas + credentials** — discover the product's roles/personas from the codebase:
   auth/RBAC config, role enums, seed/fixture data, a permissions matrix, `.env` test
   creds (announce variable names only, never values — `/qa` Step 5). If you can't infer
   the personas, ask the user to name them and provide a login for each. **Never fake a
   login**; if a persona has no credentials, audit as far as its wall and say so.
