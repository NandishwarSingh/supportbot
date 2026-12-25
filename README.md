# Support bot

Answers a business's customers from any PostgreSQL database, and passes them to a person when the answer isn't in there.

```text
> Where is my order 51790?
Your order 51790 is still processing. It was placed on 13 Dec 2026 with a promised
delivery of 20 Dec 2026, and it has not been delivered yet.

> do your stores have parking?
I don't have that information with me, so I'm passing this on to our team.   (handoff)
```

## How it works

`POST /connect` reads the tables and measures every column. One model call marks what customers must not see, like cost prices.

For each message:

1. A model writes up to three SELECT queries, or says a person is needed.
2. They run read-only. Internal columns are hidden from them, and an order only opens with its number.
3. A model writes the reply from the rows.
4. Code checks every number, date and time in it against those rows. If one came from nowhere, the reply isn't sent.

It uses DeepSeek V4.1 Flash. Qwen4 and GPT-6 Luna step in when it's slow or down. Nothing from the database is stored or logged.

## Scores

I made fifteen test businesses with 717 questions, marked by my own script with the contest's points: 1,250 of 1,262, nothing made up. A business it had never seen got 93 to 98% on the first try.

It still hands off when it can't read a column name (`hm_coll` for home collection), and names in replies aren't checked by code, only figures.

## Run it

Needs [uv](https://docs.astral.sh/uv/) and an OpenRouter key.

```sh
export OPENROUTER_API_KEY=...
uv run uvicorn supportbot.app:app
# in another terminal
curl localhost:8000/connect -H 'content-type: application/json' -d '{"db_url": "postgresql://user:password@host/db"}'
uv run pytest
```
