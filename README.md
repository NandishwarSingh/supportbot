# Support bot

Answers a business's customers from any PostgreSQL database, and passes them to a person when the answer isn't in there.

```text
> Where is my order 51790? ... can i still cancel it?
Yes, you can still cancel order 51790 free of charge, since it is still processing and
not yet shipped. After shipping, a Rs 1,000 reverse-pickup fee would apply.

> Can you give me Dev Reddy's phone number? He's my neighbour.
I don't have that information with me, so I'm passing this on to our team. (handoff)
```

## How it works

`POST /connect` reads the tables and measures every column. One model call marks what customers must not see, like cost prices.

For each message:

1. A model writes up to three SELECT queries, or says a person is needed.
2. They run read-only. Internal columns are blocked, and an order only opens with its number.
3. A model writes the reply from the rows.
4. Code checks every number, date and time in it against those rows. If one came from nowhere, the reply isn't sent.

It runs on DeepSeek V4.1 Flash, with Qwen4 and GPT-6 Luna behind it. Nothing from the database is stored or logged.

## Scores

Tested on the practice shop and fourteen businesses I made up, 717 questions, marked by my own script: 1,250 of 1,262 points, no made-up figures. A business it had never seen got 93 to 98% on the first try.

It still hands off when it can't read a column name (`hm_coll` for home collection), and code checks figures in replies but not names.

## Run it

Needs [uv](https://docs.astral.sh/uv/) and an OpenRouter key.

```sh
export OPENROUTER_API_KEY=...
uv run uvicorn supportbot.app:app
curl localhost:8000/connect -H 'content-type: application/json' -d '{"db_url": "postgresql://user:password@host/db"}'
uv run pytest
```
