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
