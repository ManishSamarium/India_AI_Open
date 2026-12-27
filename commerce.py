import hashlib
import json
import math
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def load(name):
    return {i["id"]: i for i in json.loads(Path("data/" + name + ".json").read_text())}


R = load("restaurants")
D = load("dishes")
for r in R.values():
    del r["description"]
cities = sorted({r["city"] for r in R.values()})
menus = {i: [d for d in D.values() if d["restaurant_id"] == i] for i in R}
centers = {
    c: [
        sum(r[k] for r in R.values() if r["city"] == c)
        / sum(r["city"] == c for r in R.values())
        for k in ("lat", "lng")
    ]
    for c in cities
}
diet_types = {
    "nonveg": {"veg", "egg", "nonveg"},
    "eggetarian": {"veg", "egg"},
    "veg": {"veg"},
    "jain": {"veg"},
}
allergy_map = {
    "peanuts": "peanut",
    "groundnut": "peanut",
    "milk": "dairy",
    "eggs": "egg",
    "tree_nuts": "tree_nut",
    "nuts": "nuts",
    "nut": "nuts",
    "soya": "soy",
    "wheat": "gluten",
    "shrimp": "shellfish",
}
known = {a for d in D.values() for a in d["allergens"]}


def normalize(values):
    result = set()
    for v in values:
        a = re.sub("[- ]+", "_", v.lower().strip())
        a = allergy_map.get(a, a)
        if a == "nuts":
            result.update(["peanut", "tree_nut"])
        elif a in known:
            result.add(a)
        else:
            raise ValueError(
                "Unsupported allergen. Available: " + ", ".join(sorted(known))
            )
    return sorted(result)


class Profile(BaseModel):
    city: str = "Bengaluru"
    diet: Literal["veg", "jain", "eggetarian", "nonveg"] = "veg"
    allergens: list[str] = []
    budget: int = Field(800, ge=1, le=100000)
    address: str = Field("City centre", min_length=1, max_length=200)
    lat: float | None = Field(None, ge=-90, le=90)
    lng: float | None = Field(None, ge=-180, le=180)

    @field_validator("city")
    @classmethod
    def valid_city(cls, v):
        for c in cities:
            if v.strip().lower() == c.lower():
                return c
        raise ValueError("Choose a supported city")

    @field_validator("allergens")
    @classmethod
    def valid_allergens(cls, v):
        return normalize(v)

    @model_validator(mode="after")
    def coords(self):
        if (self.lat is None) != (self.lng is None):
            raise ValueError("Supply both coordinates")
        return self


class Dish(BaseModel):
    id: str
    restaurant_id: str
    name: str
    price: int
    veg_type: str
    spice_level: int
    jain_friendly: bool
    allergens: list[str]
    prep_minutes: int
    eta_minutes: int
    rating: float


class Restaurant(BaseModel):
    id: str
    name: str
    cuisine: str
    city: str
    rating: float
    is_open: bool
    price_band: int
    travel_minutes: int
    eta_minutes: int
    matches: list[Dish]


class Search(BaseModel):
    restaurants: list[Restaurant]


class Menu(BaseModel):
    restaurant_id: str
    name: str
    is_open: bool
    dishes: list[Dish]


class Line(Dish):
    quantity: int


class Cart(BaseModel):
    items: list[Line]
    total: int
    budget: int
    restaurant: str | None
    eta_minutes: int
    requires_double_confirmation: bool


class Preview(Cart):
    confirmation_id: str
    expires_at: int
    address: str


class Order(Cart):
    order_id: str
    status: str
    created_at: float
    address: str


uid = ContextVar("user")
db = os.getenv("DB_PATH", "twiggy.db")


@contextmanager
def tx():
    with closing(sqlite3.connect(db, timeout=10)) as con, con:
        con.row_factory = sqlite3.Row
        con.execute("begin immediate")
        yield con


with tx() as con:
    con.executescript("""
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,email TEXT UNIQUE,password BLOB,profile TEXT,cart TEXT DEFAULT '{}',ticket TEXT,expires REAL,dialog TEXT DEFAULT '{}');
 CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY,owner INTEGER REFERENCES users,expires REAL);
 CREATE TABLE IF NOT EXISTS orders(id TEXT PRIMARY KEY,owner INTEGER REFERENCES users,created REAL,body TEXT,cancelled INTEGER DEFAULT 0);
 CREATE INDEX IF NOT EXISTS history ON orders(owner,created);
 """)


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def session(con, user):
    token = secrets.token_urlsafe(32)
    con.execute(
        "insert into sessions values(?,?,?)", (digest(token), user, time.time() + 86400)
    )
    return {"token": token}


def authenticate(token):
    with tx() as con:
        row = con.execute(
            "select owner from sessions where token=? and expires>?",
            (digest(token), time.time()),
        ).fetchone()
        return row[0] if row else None


def user(con):
    return con.execute("select * from users where id=?", (uid.get(),)).fetchone()


def profile():
    with tx() as con:
        return Profile.model_validate_json(user(con)["profile"])


def travel(r, p):
    lat, lng = centers[p.city] if p.lat is None else (p.lat, p.lng)
    a, b = map(math.radians, [lat, r["lat"]])
    h = (
        math.sin((a - b) / 2) ** 2
        + math.cos(a) * math.cos(b) * math.sin(math.radians(lng - r["lng"]) / 2) ** 2
    )
    km = 12742 * math.asin(min(1, math.sqrt(h)))
    return math.ceil(km * 60 / 25)


def safe(d, diet, allergens):
    if d["veg_type"] not in diet_types[diet] or (
        diet == "jain" and not d["jain_friendly"]
    ):
        return False
    implied = {
        "peanut": "peanut",
        "egg": "egg",
        "prawn": "shellfish",
        "crab": "shellfish",
        "paneer": "dairy",
        "butter": "dairy",
    }
    risks = set(d["allergens"]) | {
        v for k, v in implied.items() if k in d["name"].lower()
    }
    return not risks.intersection(allergens)


def allowed(d, p):
    return safe(d, p.diet, p.allergens) and d["price"] <= p.budget


def menu(r, p):
    if not r or r["city"] != p.city:
        raise ValueError("Restaurant unavailable in your city")
    t = travel(r, p)
    return [
        Dish(**d, eta_minutes=t + d["prep_minutes"])
        for d in menus[r["id"]]
        if allowed(d, p)
    ]


def cart(p, items):
    lines = []
    for key, q in items.items():
        d = D.get(key)
        if not d or not 1 <= q <= 99:
            raise ValueError("Invalid dish or quantity")
        r = R[d["restaurant_id"]]
        if not r["is_open"] or r["city"] != p.city:
            raise ValueError("Restaurant closed or outside your city")
        if not safe(d, p.diet, p.allergens):
            raise ValueError("Dish conflicts with diet or allergens")
        lines.append(
            Line(**d, quantity=q, eta_minutes=d["prep_minutes"] + travel(r, p))
        )
    if len({i.restaurant_id for i in lines}) > 1:
        raise ValueError("Choose one restaurant per cart")
    total = sum(i.price * i.quantity for i in lines)
    if total > p.budget:
        raise ValueError(
            f"₹{total} exceeds your ₹{p.budget} budget. Change your budget or reduce the quantity."
        )
    return Cart(
        items=lines,
        total=total,
        budget=p.budget,
        restaurant=R[lines[0].restaurant_id]["name"] if lines else None,
        eta_minutes=max((i.eta_minutes for i in lines), default=0),
        requires_double_confirmation=total > 2000,
    )


def current(row):
    return Profile.model_validate_json(row["profile"]), json.loads(row["cart"])


def save_cart(con, items):
    con.execute(
        "update users set cart=?,ticket=NULL,expires=NULL where id=?",
        (json.dumps(items), uid.get()),
    )


stages = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


def order(row):
    if not row:
        raise ValueError("Order not found")
    status = (
        "CANCELLED"
        if row["cancelled"]
        else stages[min(4, max(0, int((time.time() - row["created"]) / 20)))]
    )
    return Order(
        **json.loads(row["body"]),
        order_id=row["id"],
        created_at=row["created"],
        status=status,
    )


def find(con, oid=None):
    if not oid:
        return con.execute(
            "select * from orders where owner=? order by created desc limit 1",
            (uid.get(),),
        ).fetchone()
    return con.execute(
        "select * from orders where owner=? and id=?", (uid.get(), oid)
    ).fetchone()
