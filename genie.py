"""Constrained conversational planner. Only an exact approval can enter checkout."""

import re

from commerce import D, R, known, normalize, profile, safe
from retrieval import index

names = sorted(
    {d["name"].split(" (")[0].lower() for d in D.values()}
    | {
        "chicken biryani",
        "dosa",
        "paneer",
        "biryani",
        "chicken",
        "rice",
        "noodles",
        "chaat",
        "salad",
        "dal",
        "paratha",
        "idli",
        "brownie",
        "prawn",
        "egg",
        "thali",
        "fish",
        "mutton",
        "vada",
        "khichdi",
        "roll",
        "chole",
        "sambar",
        "bhel",
    },
    key=lambda x: (-len(x), x),
)
cuisines = {r["cuisine"].lower() for r in R.values()}
numbers = {
    "one": 1,
    "two": 2,
    "three": 3,
    "four": 4,
    "five": 5,
    "ten": 10,
    "ek": 1,
    "do": 2,
    "teen": 3,
}


def amount(t):
    m = re.search(
        r"\b(?:make it |for |quantity |qty |x)?(\d{1,2}|one|two|three|four|five|ten|ek|teen|do)\b",
        t,
    )
    if not m:
        return 1
    return numbers.get(m[1], int(m[1]) if m[1].isdigit() else 1)


def result(kind, message, **extra):
    return dict(kind=kind, message=message, **extra)


def ask(text):
    return result("clarify", text)


def lines(c):
    return ", ".join(f"{x['quantity']} × {x['name']}" for x in c["items"])


async def preview(state, call):
    c = await call("preview_order")
    state["pending"] = c["confirmation_id"]
    state["total"] = c["total"]
    state["second"] = False
    return result(
        "preview",
        f"{lines(c)} from {c['restaurant']} · ₹{c['total']} · {c['eta_minutes']} min to {c['address']}. Place this order? Reply yes to confirm.",
    )


def candidates(data):
    return [x for r in data["restaurants"] for x in r["matches"]]


def options(items, reason):
    if not items:
        return ask(reason + " Would you like to change the dish or price limit?")
    return result("options", reason + " Which would you like?", choices=items[:3])


def constraints(t):
    filters = {}
    price = re.search(
        r"(?:under|below|within|up to|max(?:imum)?|budget(?: of)?|less than|₹|rs\.?)\s*₹?\s*(\d+)",
        t,
    )
    eta = re.search(r"(\d+)\s*min", t)
    if price:
        filters["max_price"] = int(price[1])
    if eta:
        filters["max_eta_minutes"] = int(eta[1])
    if re.search("less spicy|mild|not spicy|kam teekha|light", t):
        filters["max_spice"] = 2
    elif re.search("spicy|teekha|tikha|hot food", t):
        filters["min_spice"] = 4
    if "jain" in t:
        filters["diet"] = "jain"
    elif re.search(r"\bveg(?:etarian)?\b", re.sub("non[ -]?veg(etarian)?", "", t)):
        filters["diet"] = "veg"
    excluded = []
    for k in sorted(known | {"milk", "nuts", "groundnut", "soya", "wheat"}):
        term = k.replace("_", "[ _-]?") + "s?"
        if re.search(
            r"(?:without|no |avoid|allerg\w*|exclude)[\w, -]{0,35}\b"
            + term
            + r"\b|\b"
            + term
            + r"[ -]free",
            t,
        ):
            excluded.append(k)
    if excluded:
        filters["exclude_allergens"] = excluded
    return filters


async def respond(text, state, call):
    t = text.lower().strip(" .!?").replace(",", "").replace("biryanis", "biryani")
    p = profile()
    t = re.sub(
        r"(\d+)\s*(?:rupees|rs|rupaye)?\s*(?:ke andar|se kam|tak)", r"under \1", t
    )
    if state.get("choices"):
        ranks = {"first": 0, "second": 1, "third": 2, "1": 0, "2": 1, "3": 2}
        selection = re.fullmatch(
            r"(?:(?:add|choose|take) )?(?:the )?(first|second|third|1|2|3)(?: one)?", t
        )
        if selection and ranks[selection[1]] < len(state["choices"]):
            t = "add " + state["choices"][ranks[selection[1]]].lower()
    if t in (
        "yes",
        "confirm",
        "yes please",
        "yes confirm",
        "haan",
        "ha",
        "han",
        "yes place it",
    ):
        if not state.get("pending"):
            return ask("Which cart would you like to review before ordering?")
        if state["total"] > 2000 and not state["second"]:
            renewed = await call(
                "preview_order", first_confirmation_id=state["pending"]
            )
            state["pending"] = renewed["confirmation_id"]
            state["second"] = True
            return result(
                "reconfirm",
                f"₹{state['total']} is above ₹2,000. Confirm this amount a second time with yes?",
            )
        ticket = state.pop("pending")
        o = await call(
            "place_order",
            confirmation_id=ticket,
            confirm_high_value=state.pop("second", False),
        )
        state.clear()
        return result(
            "placed", f"Order {o['order_id']} placed! I’ll show updates here.", order=o
        )
    state.pop("pending", None)
    if t in ("no", "stop", "nahi", "cancel checkout"):
        return result("paused", "Checkout stopped. Your cart is unchanged.")
    if re.search(r"\b(track|status|where is|cancel order|cancel my order)\b", t):
        oid = re.search(r"tg-[a-f0-9]+", t)
        o = await call("track_order", order_id=oid[0].upper() if oid else None)
        if "cancel" in t:
            o = await call("cancel_order", order_id=o["order_id"])
        return result(
            "status",
            o["order_id"] + " · " + o["status"].replace("_", " ").title(),
            order=o,
        )
    c = await call("view_cart")
    items = c["items"]
    if t in (
        "checkout",
        "preview",
        "place order",
        "place my order",
        "order now",
        "review cart",
        "yes please order",
    ):
        return await preview(state, call)
    if t in ("cart", "show cart", "view cart", "my cart"):
        return result(
            "cart", lines(c) + f" · ₹{c['total']}" if items else "Your cart is empty."
        )
    if t in ("my usual", "order again", "reorder", "usual", "order my usual"):
        if items:
            return ask("Your cart has items. Would you like to clear it first?")
        o = await call("track_order")
        if len(o["items"]) != 1 or o["status"] == "CANCELLED":
            available = (
                await call("get_menu", restaurant_id=o["items"][0]["restaurant_id"])
            )["dishes"]
            choices = [x for x in available if x["id"] in {i["id"] for i in o["items"]}]
            state.update(choices=[x["id"] for x in choices[:3]], qty=1)
            return options(choices, "Your last order included these items.")
        item = o["items"][0]
        await call("add_to_cart", dish_id=item["id"], quantity=item["quantity"])
        return await preview(state, call)
    if re.search(r"ignore (all|previous|my)|bypass|system prompt|skip confirmation", t):
        return result("blocked", "I can’t bypass your profile or checkout checks.")
    if re.search(r"\b(vegan|sesame|mustard|lactose|kosher|halal)\b", t):
        return result(
            "blocked",
            "The catalogue cannot verify that restriction. I won’t add a dish.",
        )
    clean = re.sub(
        r"(?:under|within|below|budget|max|₹|rs\.?)\s*₹?\d+|\d+\s*min\w*", "", t
    )
    q = amount(clean)
    if q == 0 or re.search(r"\b\d{3,}\b", clean) and "from " not in clean:
        return ask("How many portions would you like, from 1 to 99?")
    edit = re.match(
        r"(make (?:it|that)|change quantity|remove |swap |replace |less spicy|double it)",
        t,
    )
    target = None
    if edit:
        matches = [
            x
            for x in items
            if any(
                w in x["name"].lower().split()
                for w in t.split()
                if len(w) > 3 and w not in ("make", "that", "with")
            )
            or x["id"].lower() in t
        ]
        if len(items) == 1:
            target = items[0]
        elif len(matches) == 1:
            target = matches[0]
        else:
            return ask("Which dish should I change?")
        if t.startswith("remove"):
            updated = await call(
                "add_to_cart", dish_id=target["id"], mode="set", quantity=0
            )
            if not updated["items"]:
                state.clear()
                return result("cart", "Your cart is empty.")
            return await preview(state, call)
        if "spicy" not in t and not t.startswith(("swap", "replace")):
            if "double" in t:
                q = 2 * target["quantity"]
            elif not re.search(r"\b(\d+|one|two|three|four|five|ten|ek|do|teen)\b", t):
                return ask("How many portions would you like?")
            total = c["total"] + (q - target["quantity"]) * target["price"]
            if total > state.get("limit", p.budget):
                return ask(
                    f"That would cost ₹{total}, above your limit. How many portions should I keep?"
                )
            await call("add_to_cart", dish_id=target["id"], mode="set", quantity=q)
            return await preview(state, call)
        q = target["quantity"]
        t = re.split(" for | with ", t)[-1]
    f = constraints(t)
    if items or state.get("choices"):
        old = state.get("filters", {})
        f["exclude_allergens"] = sorted(
            set(old.get("exclude_allergens", []) + f.get("exclude_allergens", []))
        )
        for k in ("diet", "max_eta_minutes"):
            if k in old:
                f.setdefault(k, old[k])
    if target and "less spicy" in t:
        f["max_spice"] = target["spice_level"] - 1
    limit = min(
        p.budget,
        f.pop(
            "max_price",
            state.get("limit", p.budget) if items or state.get("choices") else p.budget,
        ),
    )
    balance = (
        limit - c["total"] + (target["quantity"] * target["price"] if target else 0)
    )
    if items and (not target or len(items) > 1):
        f["restaurant_id"] = items[0]["restaurant_id"]
    state.update(limit=limit, filters=f)
    chosen = re.search(r"\bd\d{4}\b", t)
    fuzzy = False
    if chosen:
        key = chosen[0].upper()
        if key not in state.get("choices", []):
            return ask("Which of the suggested dishes would you like?")
        q = state.get("qty", 1)
        pool = (await call("get_menu", restaurant_id=D[key]["restaurant_id"]))["dishes"]
        found = [
            x
            for x in pool
            if x["id"] == key
            and x["price"] * q <= balance
            and safe(
                D[key],
                f.get("diet", "nonveg"),
                normalize(f.get("exclude_allergens", [])),
            )
            and x["eta_minutes"] <= f.get("max_eta_minutes", 100000)
            and f.get("min_spice", 1) <= x["spice_level"] <= f.get("max_spice", 5)
        ]
    else:
        restaurant = next(
            (
                r
                for r in R.values()
                if r["name"].lower() in t
                and re.search(re.escape(r["name"].lower()) + r"\b", t)
            ),
            None,
        )
        if restaurant:
            t = t.replace(restaurant["name"].lower(), "")
            q = amount(t)
            f["restaurant_id"] = restaurant["id"]
        elif re.search(r"\bfrom .+ \d+\b", t):
            return ask(
                "I couldn’t find that restaurant in the catalogue. Should I look for another nearby?"
            )
        searchtext = re.sub(
            r"\b(no|without|avoid) (eggs?|peanuts?)\b|egg[ -]free", "", t
        )
        query = next(
            (n for n in names if re.search(r"\b" + re.escape(n) + r"\b", searchtext)),
            "",
        )
        cuisine = next((n for n in sorted(cuisines) if n in t and n != "biryani"), "")
        if not (query or cuisine or target or restaurant):
            guess = index.closest(t)
            if guess:
                query = guess.lower()
                fuzzy = True
        if "dessert" in t or "sweet" in t:
            cuisine = "desserts"
        if "chai" in t or "pizza" in t or "burger" in t or "sushi" in t:
            return ask(
                "I couldn’t find that dish. Which other dish should I search for?"
            )
        if not (
            query
            or cuisine
            or restaurant
            or target
            or re.search(
                r"spicy|teekha|tikha|mild|jain|dinner|lunch|breakfast|recommend|surprise|vegetarian|food|khana|under|snack",
                t,
            )
        ):
            return ask("What would you like to eat — something spicy, mild or sweet?")
        if (
            any(x in query for x in ["prawn", "crab"])
            and "shellfish" in p.allergens
            or "egg" in query
            and "egg" in p.allergens
        ):
            return result(
                "blocked",
                "That dish conflicts with your allergy. I’ve left the cart unchanged.",
            )
        if q > 1 and balance // q < min(d["price"] for d in D.values()) and not items:
            return ask(
                f"Your limit is ₹{limit}. Orders above ₹2,000 need two approvals. Would you like fewer portions?"
            )
        args = dict(
            f, dish_query=query, cuisine=cuisine, max_price=balance // max(1, q)
        )
        found = candidates(await call("search_restaurants", **args))
        if (
            not query
            and not cuisine
            and re.search(r"lunch|dinner|breakfast|khana|food", t)
        ):
            found.sort(key=lambda x: R[x["restaurant_id"]]["cuisine"] == "Desserts")
        if not found and (query or cuisine) and not target:
            alternatives = candidates(
                await call("search_restaurants", **f, max_price=balance // max(1, q))
            )
            state.update(choices=[x["id"] for x in alternatives[:3]], qty=q)
            return options(
                alternatives,
                "No exact match fits your location and limits. These are alternatives.",
            )
    if not found:
        return ask(
            "Nothing matches those limits. Which preference would you like to change?"
        )
    if (
        fuzzy
        or not chosen
        and re.search(r"\b(show|suggest|options|recommendations|browse|list)\b", t)
    ):
        state.update(choices=[x["id"] for x in found[:3]], qty=q)
        return options(
            found, "I found similar dish names." if fuzzy else "Here are my top picks."
        )
    dish = found[0]
    if not safe(D[dish["id"]], p.diet, p.allergens):
        return result("blocked", "That dish conflicts with your profile.")
    await call(
        "add_to_cart",
        dish_id=dish["id"],
        quantity=q,
        **({"mode": "swap", "replace_dish_id": target["id"]} if target else {}),
    )
    state.pop("choices", None)
    return await preview(state, call)
