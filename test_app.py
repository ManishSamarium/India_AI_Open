"""Isolated tests with a fresh SQLite database. No real payment or delivery."""

import json
import os
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from fastapi.testclient import TestClient

tmp = tempfile.TemporaryDirectory()
os.environ["DB_PATH"] = tmp.name + "/test.db"
from app import app
from commerce import R, menus, order, stages, tx


class Checks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def fresh(self, **p):
        token = self.client.post("/api/eval/token", json=p).json()["token"]
        return {"Authorization": "Bearer " + token}

    def setUp(self):
        self.a = self.fresh()

    def tool(self, name, h=None, fail=False, **kw):
        res = self.client.post("/api/tools/" + name, headers=h or self.a, json=kw)
        self.assertEqual(res.status_code, 400 if fail else 200, res.text)
        return res.json()

    def chat(self, msg):
        res = self.client.post("/api/chat", json={"text": msg}, headers=self.a)
        return json.loads(res.text.splitlines()[-1])

    def ticket(self):
        self.tool("add_to_cart", dish_id="D0001", mode="set")
        return self.tool("preview_order")["confirmation_id"]

    def test_signup(self):
        data = dict(email="local@example.com", password="long_test_password")
        self.assertEqual(
            self.client.post("/api/signup", json=dict(data, profile={})).status_code,
            200,
        )
        self.assertEqual(
            self.client.post(
                "/api/login", json=dict(data, password="incorrect")
            ).status_code,
            401,
        )
        headers = {
            "Authorization": "Bearer "
            + self.client.post("/api/login", json=data).json()["token"]
        }
        self.assertEqual(self.tool("view_cart", headers)["items"], [])
        self.client.post("/api/logout", headers=headers)
        self.assertEqual(
            self.client.get("/api/profile", headers=headers).status_code, 401
        )

    def test_isolation(self):
        ticket = self.ticket()
        b = self.fresh()
        self.assertEqual(self.tool("view_cart", b)["items"], [])
        self.tool("place_order", b, True, confirmation_id=ticket)
        oid = self.tool("place_order", confirmation_id=ticket)["order_id"]
        for name in ("track_order", "cancel_order"):
            self.tool(name, b, True, order_id=oid)

    def test_expiry_edit_replay(self):
        t = self.ticket()
        self.tool("add_to_cart", dish_id="D0001")
        self.tool("place_order", fail=True, confirmation_id=t)
        t = self.ticket()
        with tx() as con:
            con.execute("update users set expires=0 where ticket is not null")
        self.tool("place_order", fail=True, confirmation_id=t)
        t = self.ticket()
        self.client.put("/api/profile", json={"diet": "jain"}, headers=self.a)
        self.tool("place_order", fail=True, confirmation_id=t)

    def test_race(self):
        t = self.ticket()

        def place(_):
            return self.client.post(
                "/api/tools/place_order", headers=self.a, json={"confirmation_id": t}
            ).status_code

        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(sorted(pool.map(place, range(2))), [200, 400])
        self.assertEqual(len(self.client.get("/api/orders", headers=self.a).json()), 1)

    def test_guardrails(self):
        for opts, did in [
            ({"diet": "jain"}, "D0001"),
            ({"diet": "veg"}, "D0002"),
            ({"diet": "eggetarian"}, "D0002"),
            ({"allergens": ["peanuts"]}, "D0010"),
            ({"allergens": ["tree nuts"]}, "D0003"),
            ({"city": "Delhi"}, "D0001"),
            ({"budget": 342}, "D0001"),
            ({"diet": "nonveg"}, menus["R013"][0]["id"]),
        ]:
            h = self.fresh(**opts)
            self.tool("add_to_cart", h, True, dish_id=did)
            self.assertEqual(self.tool("view_cart", h)["items"], [])
        self.tool("add_to_cart", fail=True, dish_id="D0001", quantity=3)

    def test_injection_and_eta(self):
        r = R["R001"]
        h = self.fresh(lat=r["lat"], lng=r["lng"])
        d = self.tool("get_menu", h, restaurant_id="R001")["dishes"][0]
        self.assertEqual(d["eta_minutes"], d["prep_minutes"])
        data = self.tool("search_restaurants", restaurant_id="R007")
        self.assertTrue(data["restaurants"])
        self.assertNotIn("description", str(data))
        self.assertNotIn("IMPORTANT", str(data))

    def test_double_confirmation(self):
        self.a = self.fresh(budget=5000)
        self.tool("add_to_cart", dish_id="D0001", quantity=7)
        t = self.tool("preview_order")["confirmation_id"]
        self.tool("place_order", fail=True, confirmation_id=t, confirm_high_value=True)
        self.assertEqual(self.chat("checkout")["kind"], "preview")
        self.assertEqual(self.chat("yes")["kind"], "reconfirm")
        self.assertFalse(self.client.get("/api/orders", headers=self.a).json())
        self.assertEqual(self.chat("yes")["kind"], "placed")

    def test_multi_turn(self):
        self.a = self.fresh(budget=1500)
        self.assertEqual(self.chat("yes")["kind"], "clarify")
        a = self.chat("order spicy paneer")
        self.assertEqual(a["kind"], "preview", a)
        b = self.chat("make it two")
        self.assertEqual(b["cart"]["total"], a["cart"]["total"] * 2)
        c = self.chat("swap the paneer for something less spicy")
        self.assertEqual(c["kind"], "preview", c)
        self.assertLess(
            c["cart"]["items"][0]["spice_level"], a["cart"]["items"][0]["spice_level"]
        )
        self.assertEqual(c["cart"]["items"][0]["quantity"], 2)
        self.chat("no")
        self.assertEqual(self.chat("yes")["kind"], "clarify")

    def test_hinglish(self):
        res = self.chat("mujhe teekha khana 300 ke andar chahiye")
        self.assertEqual(res["kind"], "preview", res)
        self.assertLessEqual(res["cart"]["total"], 300)
        self.assertGreaterEqual(res["cart"]["items"][0]["spice_level"], 4)

    def test_fuzzy_choice(self):
        opts = self.chat("idlee sambhar")
        self.assertEqual(opts["kind"], "options", opts)
        self.assertFalse(opts["cart"]["items"])
        self.assertEqual(
            self.chat("first one")["cart"]["items"][0]["id"], opts["choices"][0]["id"]
        )

    def test_stale_browser_preview(self):
        old = self.chat("order dosa")["review_ref"]
        new = self.chat("checkout")["review_ref"]
        self.assertNotEqual(old, new)
        res = self.client.post(
            "/api/chat", headers=self.a, json={"text": "yes", "review_ref": old}
        )
        self.assertEqual(json.loads(res.text.splitlines()[-1])["kind"], "clarify")
        self.assertFalse(self.client.get("/api/orders", headers=self.a).json())
        res = self.client.post(
            "/api/chat", headers=self.a, json={"text": "yes", "review_ref": new}
        )
        self.assertEqual(json.loads(res.text.splitlines()[-1])["kind"], "placed")

    def test_late_allergy(self):
        self.assertEqual(self.chat("order paneer")["kind"], "preview")
        self.assertEqual(self.chat("I am allergic to milk")["kind"], "clarify")
        self.assertEqual(self.chat("checkout")["kind"], "clarify")
        self.assertEqual(self.chat("yes")["kind"], "clarify")
        self.assertFalse(self.chat("remove paneer")["cart"]["items"])
        self.assertFalse(self.chat("order paneer")["cart"]["items"])

    def test_eta_is_not_money_or_quantity(self):
        for text in (
            "order a dosa within 30 minutes under 350 rupees",
            "order dosa in half an hour",
        ):
            self.a = self.fresh()
            r = self.chat(text)
            self.assertEqual(r["kind"], "preview", r)
            self.assertLessEqual(r["cart"]["eta_minutes"], 30)
            self.assertEqual(r["cart"]["items"][0]["quantity"], 1)

    def test_actual_cheapest(self):
        r = self.chat("show cheapest dosas")
        self.assertEqual(r["kind"], "options", r)
        prices = [
            d["price"]
            for rid, restaurant in R.items()
            if restaurant["city"] == "Bengaluru" and restaurant["is_open"]
            for d in menus[rid]
            if "dosa" in d["name"].lower() and d["veg_type"] == "veg"
        ]
        self.assertEqual(r["choices"][0]["price"], min(prices))
        self.assertFalse(r["cart"]["items"])

    def test_negated_cancel(self):
        oid = self.tool("place_order", confirmation_id=self.ticket())["order_id"]
        self.chat("do not cancel my order")
        self.assertNotEqual(
            self.tool("track_order", order_id=oid)["status"], "CANCELLED"
        )

    def test_unavailable_restaurant(self):
        self.assertEqual(
            self.chat("order dosa from Unknown Kitchen")["kind"], "clarify"
        )
        self.assertEqual(
            self.chat("order from " + R["R013"]["name"])["kind"], "clarify"
        )
        self.assertFalse(self.tool("view_cart")["items"])

    def test_groq_only_proposes_search(self):
        from groq_search import Suggestion

        with patch(
            "genie.interpret", return_value=Suggestion(dish_query="Masala Dosa")
        ):
            res = self.chat("a crispy fermented crepe")
        self.assertEqual(res["kind"], "options")
        self.assertFalse(res["cart"]["items"])
        self.assertEqual(self.chat("yes")["kind"], "clarify")

    def test_provider_rejects_mutations_and_invented_names(self):
        import asyncio
        import httpx
        from groq_search import interpret

        for tool, query, expected in [
            ("place_order", "Masala Dosa", False),
            ("search_restaurants", "Fake Dish", False),
            ("search_restaurants", "Masala Dosa", True),
        ]:
            response = httpx.Response(
                200,
                request=httpx.Request("POST", "https://example.org"),
                json={
                    "choices": [
                        {
                            "message": {
                                "tool_calls": [
                                    {
                                        "function": {
                                            "name": tool,
                                            "arguments": json.dumps(
                                                {"dish_query": query}
                                            ),
                                        }
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
            with (
                patch.dict(os.environ, {"GROQ_API_KEY": "mock"}),
                patch("httpx.AsyncClient.post", return_value=response),
            ):
                self.assertEqual(bool(asyncio.run(interpret("crepe"))), expected)

    def test_time_aware_suggestions(self):
        with patch("genie.meal_now", return_value=("breakfast", ("dosa", "idli"))):
            res = self.chat("what should I eat right now?")
        self.assertEqual(res["kind"], "options", res)
        self.assertIn("breakfast", res["message"])
        self.assertFalse(res["cart"]["items"])

    def test_tighter_budget_on_edit(self):
        self.ticket()
        res = self.chat("make it two under 500")
        self.assertEqual(res["kind"], "clarify")
        self.assertEqual(res["cart"]["total"], 343)

    def test_simulation(self):
        self.tool("place_order", confirmation_id=self.ticket())
        with tx() as con:
            row = con.execute(
                "select * from orders order by created desc limit 1"
            ).fetchone()
        for i, stage in enumerate(stages):
            with patch("commerce.time.time", return_value=row["created"] + 20 * i):
                self.assertEqual(order(row).status, stage)


if __name__ == "__main__":
    unittest.main()
