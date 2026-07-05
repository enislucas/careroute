# SETUP-AI.md — switching CareRoute's AI on (one-time, ~10 minutes)

CareRoute has AI built in, but it works fully **without it**: the "Extract constraints" button falls
back to a deterministic rule-based extractor. The AI upgrade buys you better reading of messy,
free-text care notes ("dialysis Mon/Wed, pretty groggy before noon — also the dog only tolerates
Maria") into routing constraints the optimizer can use.

To switch it on you need a DeepSeek API key — just a long password that lets the app talk to
DeepSeek's model and pay per use. No prior API experience needed.

## What it costs (real numbers)

- Pay-per-use, prepaid. Extracting constraints from one care note ≈ **well under 0.1¢**; a full
  40-patient scenario ≈ **a few cents**, once (results persist until you re-extract).
- DeepSeek is prepaid: top up a few dollars once; when the balance runs out, calls stop and the
  app falls back to the rule-based extractor. No subscription, no surprise bills.
- Official pricing: https://api-docs.deepseek.com/quick_start/pricing

## Step-by-step (do this once)

1. **Create the account** — go to **https://platform.deepseek.com** (the *API platform*, not the
   chat app) → "Sign up" → use your email → verify it.
2. **Top up** — left menu → **Billing / Top up** → smallest amount offered (a few dollars).
3. **Create the key** — left menu → **API Keys** → "Create new API key" → name it `careroute`
   → **copy it immediately** (shown only once; looks like `sk-...`).
4. **Give it to CareRoute** — either works, and CareRoute checks them in this order (first one
   found wins):
   1. the `DEEPSEEK_API_KEY` environment variable, or
   2. a plain text file at `data\deepseek_key.txt` (inside the CareRoute folder, next to
      `Run CareRoute.bat`) containing **only the key** (one line, nothing else). Beware
      `deepseek_key.txt.txt`. Leading/trailing whitespace and a stray BOM (some editors add one
      to "plain text" files) are trimmed automatically, so either saves fine.
5. **Restart CareRoute** — close the console window, double-click `Run CareRoute.bat` again.
   Constraint badges on the Patients page now show **AI** instead of **rules**.

## Safety facts (why this design)

- The key lives in a local file only; only the local Python server ever calls DeepSeek.
- The only data that leaves your machine is the care-note text being extracted, when you click
  "Extract constraints". Everything else (solver, maps, replanning) is 100% local.
- **Nothing the AI extracts enters the optimizer unconfirmed** — every constraint appears as a
  card with its confidence and the exact quote it came from; you tick the ones that are right.
  The AI ON/OFF toggle lets you quantify what the AI layer is worth in KPI deltas.
- No key / no internet / empty balance → the rule-based extractor takes over, clearly badged
  `rules`. The app never breaks because AI is unavailable.

## What's where

| Thing | Place |
|---|---|
| Your key | `DEEPSEEK_API_KEY` env var, or `data\deepseek_key.txt` (create it; never commit or share it) |
| Key lookup order (code) | `src/careroute/ai/llm.py`'s `_read_key()`: `DEEPSEEK_API_KEY` env var -> `data/deepseek_key.txt` -> optional `DEEPSEEK_KEY_FILE` path (read only if that env var is set and the file exists; unset by default) |
| Model / endpoint | `src/careroute/ai/llm.py` (`deepseek-chat` via `https://api.deepseek.com`) |
| Source badges | Patient constraint cards: **AI** vs **rules** |
| The value proof | Patients page → "AI constraints ON/OFF" toggle → KPI delta |
| Official pricing | https://api-docs.deepseek.com/quick_start/pricing |

## Using a different AI provider

Same process everywhere: account → billing → **API Keys** page → create key → paste into the key
file. Links:

- **OpenAI** — https://platform.openai.com/api-keys
- **Anthropic (Claude)** — https://console.anthropic.com/settings/keys
- **Google AI Studio (Gemini)** — https://aistudio.google.com/apikey
- **OpenRouter** (one key, many models) — https://openrouter.ai/keys
- **Groq** — https://console.groq.com/keys

Technical note: CareRoute speaks the OpenAI-compatible chat API, so any provider with an
OpenAI-compatible endpoint only needs `base_url` + model changed in `src/careroute/ai/llm.py` —
a two-line edit (see CLAUDE.md).
