"""Run an actual remote MCP client against a local or public instance."""

import asyncio
import sys

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client


async def check(url):
    async with httpx.AsyncClient(base_url=url, trust_env=False, timeout=30) as client:
        assert (await client.post("/mcp", json={})).status_code == 401
        token = (
            (
                await client.post(
                    "/api/eval/token",
                    json=dict(
                        city="Bengaluru", diet="veg", budget=500, allergens=["peanut"]
                    ),
                )
            )
            .raise_for_status()
            .json()["token"]
        )
        client.headers["Authorization"] = "Bearer " + token
        async with (
            streamable_http_client(url + "/mcp", http_client=client) as (r, w, _),
            ClientSession(r, w) as s,
        ):
            await s.initialize()
            tools = (await s.list_tools()).tools
            assert len(tools) == 8 and all(
                t.inputSchema and t.outputSchema for t in tools
            )

            async def call(name, error=False, **args):
                res = await s.call_tool(name, args)
                assert res.isError == error, (name, res)
                return res.structuredContent

            data = await call(
                "search_restaurants",
                cuisine="South Indian",
                max_price=350,
                min_rating=4.0,
                veg=True,
                max_eta_minutes=60,
            )
            assert data["restaurants"]
            for r in data["restaurants"]:
                assert r["rating"] >= 4 and r["is_open"] and "description" not in r
                for d in r["matches"]:
                    assert (
                        d["price"] <= 350
                        and d["eta_minutes"] <= 60
                        and d["veg_type"] == "veg"
                    )
            assert (await call("get_menu", restaurant_id="R001"))["dishes"]
            for dish in ["D0002", "D0010"]:
                await call("add_to_cart", True, dish_id=dish)
            await call("add_to_cart", dish_id="D0001")
            assert (await call("view_cart"))["total"] == 343
            await call("place_order", True)
            await call("place_order", True, confirmation_id="made-up")
            ticket = (await call("preview_order"))["confirmation_id"]
            placed = await call("place_order", confirmation_id=ticket)
            await call("place_order", True, confirmation_id=ticket)
            assert (await call("track_order", order_id=placed["order_id"]))[
                "status"
            ] == "PLACED"
            assert (await call("cancel_order", order_id=placed["order_id"]))[
                "status"
            ] == "CANCELLED"
            print(
                "PASS · all eight MCP tools, auth, filters, schemas, safety, single-use checkout and cancellation"
            )


if __name__ == "__main__":
    asyncio.run(
        check(sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8000")
    )
