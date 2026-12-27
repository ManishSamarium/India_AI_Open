# Twiggy Genie

**[Open the live app](https://twiggy-genie-301p.onrender.com)** · [MCP endpoint](https://twiggy-genie-301p.onrender.com/mcp) (bearer token required) · [API docs](https://twiggy-genie-301p.onrender.com/docs)

The free demo can take about a minute to wake up. Accounts, carts and orders can disappear on restart. Please use sample addresses and check your preferences after a restart.

A simulated food delivery app across Bengaluru, Chennai, Delhi, Hyderabad, Mumbai and Pune. Browse 120 restaurants and 3,000 dishes through chat or connect an MCP client to the same checkout system.

**[Architecture and safeguards](ARCHITECTURE.md)** · **[Evaluation output](results.json)** · **[Original dataset guide](data/README.md)**

## Run locally

Use Python 3.12 in the project root. No model key or external database is required.

```sh
python -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
python -m uvicorn app:app --host 127.0.0.1 --port 8000
```

On Windows PowerShell, activate with `.venv\Scripts\Activate.ps1`. Open [Genie](http://127.0.0.1:8000) or [FastAPI docs](http://127.0.0.1:8000/docs). SQLite initializes automatically at `twiggy.db`. Override `DB_PATH` to use another writable location.

Alternatively run `docker build -t twiggy .` and `docker run --rm -p 8000:8000 -v twiggy-data:/storage twiggy`.

## Try a conversation

A new browser starts as a fresh guest. Choose **Sign in → Create an account** for a reusable profile. Profile edits reset the cart. Set the address and optionally coordinates for ETA. The default is Bengaluru, vegetarian, ₹800, city centre.

- “Order something spicy under ₹300 that arrives in 30 minutes, no peanuts.” Review the preview. Reply “yes” to simulate checkout, then “track order”.
- With a fresh Bengaluru cart and ₹1,500 budget, try “order spicy paneer”, “make it two”, “swap the paneer for something less spicy”, then “yes”.
- “Show me mild vegetarian lunch options” followed by “first one” selects a suggestion. “My usual” uses the latest order.
- “Mujhe teekha khana 300 ke andar chahiye” uses the local Hinglish parser. The mic fills the input for review. Voice output is optional. Browser support and microphone permission vary.

Expand each tool trace to inspect arguments. The live cart and latest delivery status update through SSE. The simulator advances every 20 seconds. Nothing is charged or delivered.

- “What should I eat right now?” ranks available matches using the time in India. “Show the cheapest dosas within 30 minutes” sorts by price before limiting the results. Try “second one” and then “make it two”.
- If a new allergy conflicts with a cart item, Genie asks you to remove or replace it. Save important restrictions in the profile so external clients enforce them as well.

## Optional Groq search

The public demo runs without a model key. Set `GROQ_API_KEY` as a server environment secret and restart to enable an optional fallback for unfamiliar food descriptions. When enabled, the fallback sends the unmatched utterance and the list of dish and cuisine names to Groq's `llama-3.3-70b-versatile`. Inform users before enabling it. Avoid entering personal data. Provider limits and charges may apply. No menu descriptions, session credentials, profile records or order history are added to the prompt.

Only one validated `search_restaurants` proposal can be used. The app shows choices and waits for a selection. Malformed responses, tool substitutions, provider failures and timeouts fall back to clarification. The provider adapter is tested with mocked responses. The reported evaluation is for the default keyless configuration.

## Connect to MCP

For the hosted demo set `BASE=https://twiggy-genie-301p.onrender.com` in the block below. Set BASE to the server root with no trailing slash. The public test route creates a different user on every call. Keep the same token for the entire session.

```sh
BASE=http://127.0.0.1:8000
TOKEN=$(curl -fsS "$BASE/api/eval/token" \
  -H 'Content-Type: application/json' \
  -d '{"diet":"veg","allergens":["peanut"],"city":"Bengaluru","budget":500}' \
  | python -c 'import json,sys; print(json.load(sys.stdin)["token"])')
```

The JSON response is `{"token":"..."}`. Tokens last 24 hours. Allowed diets are `veg`, `jain`, `eggetarian`, `nonveg`. GET `/api/options` returns supported cities and allergens.

Use Streamable HTTP at `$BASE/mcp` with header `Authorization: Bearer <token>`. Run `python smoke.py "$BASE"` to exercise a real Python MCP SDK client, including initialize, tools/list, all eight tools, denied requests and cancellation. For Inspector, run `npx @modelcontextprotocol/inspector`, choose Streamable HTTP, use the proxy connection and add the bearer header. If the proxy forwards an Origin header, set `INSPECTOR_ORIGIN` to its exact trusted origin before starting the server.

| Tool | Example arguments | Result |
| --- | --- | --- |
| search_restaurants | `{"cuisine":"South Indian","veg":true,"max_price":350,"min_rating":4,"max_eta_minutes":60}` | Open matching restaurants with up to five dishes each |
| get_menu | `{"restaurant_id":"R001"}` | Full profile-compatible menu |
| add_to_cart | `{"dish_id":"D0001","quantity":1}` | Updated cart. Use mode set with quantity zero to remove, or mode swap with replace_dish_id |
| view_cart | `{}` | Items, total, budget, ETA |
| preview_order | `{}` | Cart, address, single-use confirmation_id, expires_at |
| place_order | `{"confirmation_id":"<preview ID>"}` | Confirmed order with order_id |
| track_order | `{"order_id":"<order ID>"}` | Status. Omit ID for latest |
| cancel_order | `{"order_id":"<order ID>"}` | Cancellation before preparation |

Show the preview and wait for explicit approval. For totals above ₹2,000 within budget, send `{"first_confirmation_id":"<first ID>"}` to preview_order after the first approval. Ask again and use the NEW ID with `"confirm_high_value":true` in place_order. An expired ticket or edited cart requires a fresh preview.

## Commerce HTTP API

Use the same bearer token. POST JSON to `/api/tools/<tool_name>` with the arguments above. For example:

```sh
curl -fsS "$BASE/api/tools/get_menu" -H "Authorization: Bearer $TOKEN" \
  -H 'Content-Type: application/json' -d '{"restaurant_id":"R001"}'
```

POST `/api/signup` accepts email, password and profile. POST `/api/login` accepts email and password. Both return a token. POST `/api/logout` revokes it. GET or PUT `/api/profile` reads or replaces the profile. GET `/api/orders` returns recent personal orders. POST `/api/chat` with `{"text":"show cart"}` streams NDJSON. GET `/api/events` streams SSE.

## Reproduce the evaluation

Run `python -m unittest -v` for 21 isolated tests. Start the server in another terminal and run `python smoke.py` and `python evaluate.py`. Both scripts accept an optional server root URL. Use a disposable database. The evaluation overwrites results.json.

| Local run on Python 3.12 | Result |
| --- | ---: |
| Sample requests | 40 |
| Task success | 36/40 (90%) |
| Detected constraint violations | 0 |
| Mean tool calls per request | 2.725 |
| Mean end-to-end chat latency | 335.7 ms |
| External model cost | USD 0 |

Each request has a fresh test profile. Latency covers the HTTP chat request through the last streamed event, excluding user creation and the independent order-history check. The evaluator checks dish metadata, location, availability, diet, allergens, budget, requested ETA and expected actions. A preview never counts as a placed order. Clarification and refusal are valid where expected. The bulk request tests the budget warning. The two-approval path is exercised separately in the integration suite. The isolated tests also cover stale checkout buttons, new allergy declarations, negated cancellation, time-aware recommendations, true minimum price and model output validation. The first-turn evaluator does not prove arbitrary follow-up correctness. Latency varies by host. Compute and hosting are excluded from model cost.

**What failed.** Cases 15 and 29 ask for chicken biryani in Delhi and Pune. Cases 20 and 34 request a dessert under ₹150 in Mumbai and Hyderabad. Those city/category combinations are absent. Genie asks before substituting and these four remain exact-task failures. Another quality issue surfaced in case 35, where a constraint-compliant peanut sweet ranked first for dinner. Meal ranking now prefers savoury options and the new run returns Jeera Rice. Restaurant descriptions are excluded before search. A direct test covers the injected R007 record because the named restaurant in sample 6 is absent.

## Deploy on Render

Use this repository's root **render.yaml** as a Blueprint or create a Python web service on branch **main**. Set Python 3.12, build with `pip install -r requirements.txt`, start with `uvicorn app:app --host 0.0.0.0 --port $PORT --workers 1`, and use `/api/options` as the health check. No API keys are required.

The included free configuration is for demos. [Render Free](https://render.com/docs/free) sleeps after idle time and loses local files, including SQLite. For continuous availability and persistent users, select always-on compute, mount a persistent disk at `/var/data` and set `DB_PATH=/var/data/twiggy.db` before launch. Verify the public root and run `python smoke.py https://YOUR-SERVICE.onrender.com` before sharing. Do not commit secrets or the database.

## Scope

Genie uses deterministic conversation rules and a local TF-IDF dish matcher. It supports bounded ordering language and does not call a hosted LLM in the default deployment. Review [ARCHITECTURE.md](ARCHITECTURE.md) for the exact constraints, assumptions and production limitations. Catalogue tags cannot guarantee real-world allergy safety.
