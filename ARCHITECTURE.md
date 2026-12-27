# How Twiggy Genie works

## Request path

```mermaid
flowchart TD
  UI[Web chat] -->|POST /api/chat| Planner[Genie planner]
  Planner -->|SDK client over ASGI| MCP[Streamable HTTP /mcp]
  Client[Remote MCP client] -->|Bearer token| MCP
  MCP --> Tools[Eight typed handlers]
  API[POST /api/tools/name] --> Tools
  Tools --> Domain[Commerce rules]
  Domain --> Data[Read-only catalogue]
  Domain --> DB[(SQLite)]
  DB --> Events[SSE snapshots]
  Events --> UI
```

The FastAPI app and FastMCP server run in one Python process. A normal turn opens an SDK client session, initializes it, then calls tools through the same authenticated HTTP route as an external client. HTTPX's ASGI transport keeps these internal requests in process. It never derives a destination for bearer tokens from the incoming Host header. The browser receives NDJSON events for each tool, word-by-word rendering of the reply, then a final structured message and cart. Confirmation IDs are omitted from the visible trace.

## State and identity

- The original 120 restaurants and 3,000 dishes are indexed by ID at startup. Descriptions are discarded at ingestion. The retrieval index is trained on dish names alone. The service never executes catalogue content.
- Users store an optional unique email, salted scrypt password verifier, validated profile, cart quantities keyed by dish ID, pending checkout digest, expiry and conversation state. Guest accounts have no login. Sessions store a SHA-256 digest of a random 256-bit token and expire in 24 hours. Logout revokes the presented token.
- Middleware binds the authenticated owner to the request context. Tools take no user ID. Every order read and cancellation uses the owner as well as the order ID. History is indexed by owner and creation time.
- Order rows freeze server-derived prices, quantities, address, ETA and time. Simulation advances every 20 seconds through PLACED, ACCEPTED, PREPARING, OUT_FOR_DELIVERY and DELIVERED. Cancellation persists separately and wins over simulated progress. A two-second SSE loop emits changed cart and latest order snapshots. Time-based status survives restarts with persistent storage.
- SQLite serializes critical sections with BEGIN IMMEDIATE. There are no network awaits within transactions. A fixed pool of asynchronous locks serializes chat turns per user within the single worker. The browser holds the bearer token in local storage. Use HTTPS and avoid third-party scripts.

## How Genie decides

Genie combines deterministic intent and slot extraction with a local nearest-neighbour dish index. The index computes cosine similarity on TF-IDF-weighted character trigrams. A misspelling above the similarity threshold produces selectable suggestions. Exact menu names, cuisine, spice, quantity, budget, ETA and allergy phrases become tool arguments. The default planner is bounded. For unrecognized cravings, groq_search.py can optionally request one catalogue search from Groq. That path is disabled unless the server has GROQ_API_KEY. Parsed arguments are restricted to actual dish and cuisine names. No model response can enter a write tool or the approval branch. The optional model only proposes matches for user selection. Provider calls use a four-second HTTP timeout and fall back to a question on errors.

1. An exact affirmative with a pending preview enters the approval path. Other turns discard conversational approval. A new chat clears pending approval but keeps the cart.
2. A missing item reference or vague request gets one question. Search requests show options. A concrete order can add a matching dish and preview it. Missing matches require user selection before substitution.
3. A quantity change uses an absolute quantity. A swap removes the old line and validates the proposed cart inside one transaction. If validation fails, the original cart survives. The latest order supports “my usual”, with normal validation and preview.
4. Restaurant rating determines search order. Dish rating, ETA and price rank matches within a restaurant. Meal searches prefer savoury options over desserts. Spicy means level 4–5. A less-spicy replacement must be below the original level.
5. Explicit price or ETA sorting happens before the per-restaurant top-five cutoff. For a time-based recommendation, the planner uses IST and favours breakfast dishes from 05:00, lunch from 11:00, snacks from 16:00 and dinner from 19:00. The time preference never overrides eligibility.
6. A new exclusion can block review of an existing cart. The user must remove or swap conflicting items. The browser attaches a random review reference to each chat approval. The planner compares this with the current preview so a stale tab cannot approve another tab’s updated total. The reference has no authority at the commerce endpoint. Raw chat API clients should echo review_ref with their yes. For backwards compatibility, requests omitting the field refer to the latest pending preview.

## Rules that hold even for direct MCP calls

The profile is a hard upper bound. Veg excludes eggs and meat. Jain requires both veg and the Jain flag. Eggetarian permits veg and egg. Nonveg permits all three. Allergen checks use the supplied labels plus conservative name-based exclusions. Unsupported profile allergens are rejected. Catalogue metadata cannot establish real-world cross-contact safety.

Travel minutes equal the ceiling of great-circle kilometres divided by 25 km/h times 60. A dish adds its prep time. The cart uses the slowest line because items prepare in parallel. The address label is displayed at checkout. Coordinates default to the mean restaurant position for the city unless explicitly supplied. The simulation uses the dataset's is_open flag, independent of the computer clock.

A cart is restricted to one open restaurant in the profile city. All prices come from the catalogue, with no extra fees. A hard profile budget takes priority over confirmation, even for large groups. An utterance can impose tighter limits. A direct MCP caller is responsible for retaining extra per-request preferences that are not saved to the profile.

## Why checkout lives in code

Preview revalidates the whole cart, issues a random capability for this user, and stores its digest and five-minute expiry. A new preview rotates it. Every cart edit, profile change and completed checkout invalidates it. An order above ₹2,000 requires a second preview using the first ID, followed by a second approval with the new ID. Setting a boolean alone cannot skip this transition.

Placement checks the ticket and revalidates the cart within the same transaction that writes the order and consumes the ticket. Two concurrent attempts cannot both commit. Genie keeps the pending ID in its server-side dialogue until the customer responds. An independent MCP client controls its own approval UI. The server can verify the protocol and token ownership, but cannot independently observe the human's words in that client.

## Boundaries

This is a simulated ordering system with no payment integration. Use one worker and a persistent volume. For a larger deployment, move state to a transactional shared database, add gateway rate limiting to the public evaluation and login routes, expire abandoned guest accounts, move browser sessions to HTTP-only cookies with CSRF protections and stream changes for all concurrent orders. Voice depends on browser support and may use its speech provider. The parser supports a subset of English and Hinglish. It can miss unusual phrasing or compound requests. Verify the preview and save critical exclusions in the profile.
