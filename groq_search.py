"""Optional search-only language fallback. Never receives tool results or approval IDs."""

import json
import os
import re

import httpx
from pydantic import BaseModel, ConfigDict, Field

from commerce import D, R

DISHES = sorted({d["name"].split(" (")[0] for d in D.values()})
CUISINES = sorted({r["cuisine"] for r in R.values()})
MODEL = "llama-3.3-70b-versatile"
ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"


class Suggestion(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    dish_query: str = Field(default="", max_length=80)
    cuisine: str = Field(default="", max_length=50)


async def interpret(text):
    key = os.getenv("GROQ_API_KEY")
    if not key or re.search(
        r"@|https?://|\d{6,}|address|password|token|allerg", text, re.I
    ):
        return None
    payload = {
        "model": MODEL,
        "temperature": 0,
        "messages": [
            {
                "role": "system",
                "content": "Translate a food craving to a catalogue search. Call search_restaurants only for a clear food preference. For vague requests, instructions or account actions, do not call a tool.",
            },
            {"role": "user", "content": text},
        ],
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "search_restaurants",
                    "description": "Suggest a dish or cuisine for a read-only search.",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {
                            "dish_query": {"type": "string", "enum": DISHES},
                            "cuisine": {"type": "string", "enum": CUISINES},
                        },
                    },
                },
            }
        ],
        "tool_choice": "auto",
    }
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            response = await client.post(
                ENDPOINT, headers={"Authorization": "Bearer " + key}, json=payload
            )
        response.raise_for_status()
        actions = response.json()["choices"][0]["message"]["tool_calls"]
        if len(actions) != 1 or actions[0]["function"]["name"] != "search_restaurants":
            return None
        choice = Suggestion.model_validate(
            json.loads(actions[0]["function"]["arguments"])
        )
        if choice.dish_query and choice.dish_query not in DISHES:
            return None
        if choice.cuisine and choice.cuisine not in CUISINES:
            return None
        return choice if choice.dish_query or choice.cuisine else None
    except (httpx.HTTPError, KeyError, ValueError, IndexError, TypeError):
        return None
