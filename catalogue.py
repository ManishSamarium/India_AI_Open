import json
import secrets
import time
from typing import Annotated, Literal

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from commerce import (
    Cart,
    D,
    Menu,
    Order,
    Preview,
    R,
    Restaurant,
    Search,
    cart,
    current,
    digest,
    find,
    menu,
    normalize,
    order,
    profile,
    safe,
    save_cart,
    travel,
    tx,
    uid,
    user,
)

mcp = FastMCP(
    "Twiggy",
    host="0.0.0.0",
    stateless_http=True,
    json_response=True,
    log_level="WARNING",
)


@mcp.tool()
def search_restaurants(
    query: str = "",
    dish_query: str = "",
    cuisine: str = "",
    veg: bool = False,
    max_price: int | None = None,
    min_rating: float = 0,
    max_eta_minutes: int | None = None,
    min_spice: int = 1,
    max_spice: int = 5,
    diet: Literal["veg", "nonveg", "eggetarian", "jain"] = "nonveg",
    exclude_allergens: list[str] | None = None,
    open_only: bool = True,
    sort_by: Literal["rating", "price", "eta"] = "rating",
    restaurant_id: str | None = None,
) -> Search:
    """Search the user's city by dish, restaurant or cuisine. Profile rules always apply. Returns up to five matching dishes per restaurant, with total ETA in minutes."""
    p = profile()
    blocked = normalize(exclude_allergens or [])
    results = []
    for rid, r in R.items():
        if restaurant_id and rid != restaurant_id:
            continue
        if (
            r["city"] != p.city
            or (open_only and not r["is_open"])
            or r["rating"] < min_rating
            or cuisine.lower() not in r["cuisine"].lower()
        ):
            continue
        matches = []
        for d in menu(r, p):
            if (
                query.lower().strip()
                not in " ".join([r["name"], r["cuisine"], d.name]).lower()
            ):
                continue
            if dish_query.lower() not in d.name.lower():
                continue
            if max_price is not None and d.price > max_price:
                continue
            if max_eta_minutes is not None and d.eta_minutes > max_eta_minutes:
                continue
            if not min_spice <= d.spice_level <= max_spice:
                continue
            if veg and d.veg_type != "veg":
                continue
            if safe(D[d.id], diet, blocked):
                matches.append(d)
        if matches:
            matches.sort(key=lambda x: (-x.rating, x.eta_minutes, x.price))
            if sort_by == "price":
                matches.sort(key=lambda x: x.price)
            if sort_by == "eta":
                matches.sort(key=lambda x: x.eta_minutes)
            results.append(
                Restaurant(
                    **r,
                    travel_minutes=travel(r, p),
                    eta_minutes=min(d.eta_minutes for d in matches),
                    matches=matches[:5],
                )
            )
    results.sort(key=lambda r: (-r.rating, r.eta_minutes))
    if sort_by == "price":
        results.sort(key=lambda r: r.matches[0].price)
    if sort_by == "eta":
        results.sort(key=lambda r: r.eta_minutes)
    return Search(restaurants=results)


@mcp.tool()
def get_menu(restaurant_id: str) -> Menu:
    """Return the full profile-compatible menu with prices and delivery estimates."""
    r = R.get(restaurant_id)
    dishes = menu(r, profile())
    return Menu(
        restaurant_id=restaurant_id, name=r["name"], is_open=r["is_open"], dishes=dishes
    )


@mcp.tool()
def add_to_cart(
    dish_id: str,
    quantity: Annotated[int, Field(ge=0, le=99)] = 1,
    mode: Literal["add", "set", "swap"] = "add",
    replace_dish_id: str | None = None,
    restaurant_id: str | None = None,
) -> Cart:
    """Add a dish, set its absolute quantity (zero removes it), or atomically swap replace_dish_id for dish_id. Every edit invalidates checkout."""
    with tx() as con:
        p, items = current(user(con))
        if dish_id not in D or (
            restaurant_id and D[dish_id]["restaurant_id"] != restaurant_id
        ):
            raise ValueError("Unknown dish at this restaurant")
        if mode == "swap":
            if replace_dish_id not in items or not quantity:
                raise ValueError("Choose an item in the cart to swap")
            del items[replace_dish_id]
        if not quantity:
            if mode != "set" or dish_id not in items:
                raise ValueError("Use set with a cart item to remove it")
            del items[dish_id]
        else:
            items[dish_id] = quantity + (0 if mode == "set" else items.get(dish_id, 0))
        result = cart(p, items)
        save_cart(con, items)
        return result


@mcp.tool()
def view_cart() -> Cart:
    """View the current user's cart, price and budget."""
    with tx() as con:
        return cart(*current(user(con)))


@mcp.tool()
def preview_order(first_confirmation_id: str | None = None) -> Preview:
    """Review cart, address and total. Show the user and ask for approval. Ticket expires in 5 minutes. Above ₹2000, after the first approval call preview_order again with first_confirmation_id and ask again using the new ID."""
    with tx() as con:
        p, items = current(user(con))
        c = cart(p, items)
        if not items:
            raise ValueError("Your cart is empty")
        stage = "initial:"
        if first_confirmation_id is not None:
            row = user(con)
            if (
                not c.requires_double_confirmation
                or row["expires"] is None
                or time.time() >= row["expires"]
                or not secrets.compare_digest(
                    row["ticket"] or "", "initial:" + digest(first_confirmation_id)
                )
            ):
                raise ValueError("First confirmation missing, stale or expired")
            stage = "second:"
        ticket = secrets.token_urlsafe(32)
        expires = int(time.time() + 300)
        con.execute(
            "update users set ticket=?,expires=? where id=?",
            (stage + digest(ticket), expires, uid.get()),
        )
        return Preview(
            **c.model_dump(),
            confirmation_id=ticket,
            expires_at=expires,
            address=p.address + ", " + p.city,
        )


@mcp.tool()
def place_order(confirmation_id: str, confirm_high_value: bool = False) -> Order:
    """Place only after explicit approval of a fresh preview. Set confirm_high_value only after a second approval for totals above ₹2000."""
    with tx() as con:
        row = user(con)
        if (
            not row["ticket"]
            or not secrets.compare_digest(
                digest(confirmation_id), row["ticket"].split(":")[-1]
            )
            or time.time() >= row["expires"]
        ):
            raise ValueError("Invalid or expired confirmation. Preview the cart again.")
        p, items = current(row)
        c = cart(p, items)
        if c.requires_double_confirmation and (
            not confirm_high_value or not row["ticket"].startswith("second:")
        ):
            raise ValueError(
                "Call preview_order with first_confirmation_id, then ask again to confirm this total above ₹2,000"
            )
        oid = "TG-" + secrets.token_hex(6).upper()
        con.execute(
            "insert into orders(id,owner,created,body) values(?,?,?,?)",
            (
                oid,
                uid.get(),
                time.time(),
                json.dumps(dict(**c.model_dump(), address=p.address + ", " + p.city)),
            ),
        )
        save_cart(con, {})
        return order(find(con, oid))


@mcp.tool()
def track_order(order_id: str | None = None) -> Order:
    """Track a personal order or the latest one if omitted."""
    with tx() as con:
        return order(find(con, order_id))


@mcp.tool()
def cancel_order(order_id: str) -> Order:
    """Cancel a personal order before preparation starts."""
    with tx() as con:
        o = order(find(con, order_id))
        if o.status not in ("PLACED", "ACCEPTED"):
            raise ValueError("Cancellation window closed")
        con.execute(
            "update orders set cancelled=1 where owner=? and id=?",
            (uid.get(), order_id),
        )
        return order(find(con, order_id))
