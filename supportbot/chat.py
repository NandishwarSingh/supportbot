"""One customer message, from question to checked reply: plan, look up, write, check."""
import asyncio
import datetime as dt
import json
import re
import time
from dataclasses import dataclass, field

from . import prompts
from .figures import Known
from .lock import CLOSED, NEEDS_NUMBER, NUMBER, UNSAFE, Refused
from .models import NoReply
from .source import MOST_ROWS

LONGEST = 1000   # characters the contest allows in an answer
REMEMBERED = 8   # turns of the conversation shown to the model
AGAIN = 2        # times the plan may be corrected
SMALL_TALK = re.compile(r"\b(hi+|hello|hey|good (morning|afternoon|evening|night|day)|thanks?|thank you|thx|ty|bye|ok(ay)?|great|nice|cool|perfect"
                        r"|namaste|namaskar|shukriya|dhanyava+d|theek hai|thik hai|accha|acha)\b", re.I)


@dataclass
class Turn:
    message: str
    answer: str = ""
    handoff: bool = False
    queries: list[str] = field(default_factory=list)


@dataclass
class Result:
    query: str
    columns: list[str] = field(default_factory=list)
    rows: list[tuple] = field(default_factory=list)
    problem: str = ""

    @property
    def empty(self):
        return all(v is None for r in self.rows for v in r)


@dataclass
class Session:
    turns: list[Turn] = field(default_factory=list)
    busy: asyncio.Lock = field(default_factory=asyncio.Lock)  # messages of one conversation are answered in order


class HandOff(Exception):
    """Ends the work on a message: a person takes over, and the customer is told `line`."""
    def __init__(self, line=prompts.HANDOFF):
        super().__init__(line)
        self.line = line


async def reply(source, session, message, models, seconds, trace=None):
    """Answers one message and remembers it. `trace` collects what happened at each step, for tests only."""
    turn = Turn(message)
    trace = trace if trace is not None else {}
    try:
        turn.answer = await answer(source, session, turn, models, time.monotonic() + seconds, trace)
    except HandOff as h:
        turn.answer, turn.handoff = h.line, True
    except NoReply:
        turn.answer, turn.handoff = prompts.HANDOFF, True
        trace["why"] = "no model replied in time"
    session.turns.append(turn)
    return turn


async def answer(source, session, turn, models, until, trace):
    today = f"{source.today:%A, %d %B %Y}"
    messages = [t.message for t in session.turns] + [turn.message]
    system = prompts.PLAN.format(business=source.business, today=today, guide=source.guide)
    asked = [{"role": "system", "content": system}, {"role": "user", "content": conversation(session, turn) + likely_names(source, messages)}]

    results, corrected = [], 0
    while True:
        plan = await models.ask(asked, until)
        trace.setdefault("plans", []).append(plan)
        if found := re.match(r"\W*HANDOFF\b\W*(.*)", plan, re.S):
            trace["why"] = found[1]
            raise HandOff
        queries = queries_in(plan)
        said = None if queries else re.match(r"\W*SAY:\s*(.+)", plan, re.S)
        if said and SMALL_TALK.search(turn.message) and not Known([], messages).missing(said[1]):
            return tidy(said[1])
        results = await look_up(source, queries, messages)
        trace["results"] = results
        problems = [f"This query failed: {r.query}\nError: {r.problem}" for r in results if r.problem]
        if not problems and not all(r.empty for r in results):
            break
        if corrected == AGAIN or corrected and not problems:
            break
        corrected += 1
        asked += [{"role": "assistant", "content": plan},
                  {"role": "user", "content": prompts.FAILED.format(problems="\n\n".join(problems)) if problems else prompts.EMPTY}]
    results = [r for r in results if not r.problem]
    if not results:
        trace["why"] = "no query worked"
        raise HandOff
    turn.queries = [r.query for r in results]
    return await write(source, session, turn, results, models, until, trace, today)


async def write(source, session, turn, results, models, until, trace, today):
    """Turns the rows into a reply, and doesn't let a figure through that isn't in them."""
    messages = [t.message for t in session.turns] + [turn.message]
    # The queries count too: a 3% tax or a 60% child price is a number in them, taken from the business's own rules.
    known = Known([row for r in results for row in r.rows] + [[len(r.rows) for r in results]], messages + turn.queries + [str(source.today)],
                  about=" ".join(turn.queries + [c for r in results for c in r.columns] + source.notes(turn.queries)))
    asked = [{"role": "system", "content": prompts.WRITE.format(business=source.business, today=today)},
             {"role": "user", "content": conversation(session, turn) + "\n\n" + "\n\n".join(map(table, results))}]
    for _ in range(2):
        said = await models.ask(asked, until, think=False)
        trace.setdefault("replies", []).append(said)
        if re.match(r"\W*HANDOFF\b", said):
            trace["why"] = "the rows don't answer it"
            raise HandOff
        text = tidy(said)
        if not (missing := known.missing(text)):
            return text
        trace.setdefault("unfounded", []).append(missing)
        asked += [{"role": "assistant", "content": said}, {"role": "user", "content": prompts.UNFOUNDED.format(figures=", ".join(missing))}]
    trace["why"] = "couldn't write it without unfounded figures"
    raise HandOff


async def look_up(source, queries, messages):
    """Runs the planned queries side by side. A closed column or somebody's record ends in a handoff."""
    if not queries:
        return [Result("", problem="there was no SELECT query in the reply")]
    typed = [n for m in messages for n in NUMBER.findall(m)]

    async def one(query):
        try:
            return Result(query, *await source.look_up(query, typed))
        except Refused as r:
            if r.why == UNSAFE:
                return Result(query, problem=r.about)
            raise HandOff({CLOSED: prompts.PRIVATE, NEEDS_NUMBER: prompts.NEEDS_NUMBER}[r.why]) from None
        except Exception as e:
            return Result(query, problem=str(e).split("\nLINE")[0][:300] or type(e).__name__)

    return await asyncio.gather(*map(one, queries))


def queries_in(plan):
    """The SELECT queries in a plan, at most three. A semicolon inside a text value doesn't end one, and a line of
    talk before a query is dropped."""
    block = re.findall(r"```\w*\s*(.*?)```", plan, re.S)
    text = ";\n".join(block) if block else plan
    parts = re.findall(r"(?:'(?:[^']|'')*'|[^;'])+", text)
    starts = [re.search(r"\bSELECT\b|\bWITH\s+\w+\s+AS\b|(?<=\n)\s*(?i:select|with)\b|^\s*(?i:select|with)\b", p) for p in parts]
    return [p[s.start():].strip() for p, s in zip(parts, starts) if s][:3]


def conversation(session, turn):
    out = []
    for t in session.turns[-REMEMBERED:]:
        out.append(f"Customer: {t.message}")
        out += [f"(looked up with: {' '.join(q.split())})" for q in t.queries]
        out.append(f"Assistant: {t.answer}")
    return "\n".join(out + [f"Customer: {turn.message}"])


def likely_names(source, messages):
    found = source.names.like(messages[-1:]) or source.names.like(messages[-3:])
    return prompts.NAMES + "\n".join(f"  {value!r} in {', '.join(places[:3])}" for value, places in found) if found else ""


def table(result):
    """Rows the way the writing step sees them."""
    head = f"Query: {result.query}\n"
    if not result.rows:
        return head + "It returned no rows."
    shown = result.rows[:MOST_ROWS]
    more = f"\n(There are more than {MOST_ROWS} rows. The rest are not shown, so don't count them.)" if len(result.rows) > MOST_ROWS else ""
    return head + f"Rows ({len(shown)}):\n" + "\n".join([" | ".join(result.columns)] + [" | ".join(map(cell, r)) for r in shown]) + more


def cell(value):
    if value is None:
        return "(empty)"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, default=str)
    if isinstance(value, dt.datetime):
        value = f"{value:%d %b %Y %H:%M}"
    elif isinstance(value, dt.date):
        value = f"{value:%d %b %Y}"
    elif isinstance(value, dt.time):
        value = f"{value:%H:%M}"
    text = re.sub(r"\s+", " ", str(value))
    return text if len(text) <= 1500 else text[:1500] + "..."


def tidy(text):
    """Plain text that fits: no markdown, and cut at the end of a sentence if it's too long."""
    text = re.sub(r"[*_`#]{2,}|`|^\s*#+\s*|^\s*[*-]\s+|(?<!\w)[*_](?=\w)|(?<=\w)[*_](?!\w)", "", text.strip(), flags=re.M)
    text = re.sub(r"\n{2,}", "\n", text).strip().strip('"')
    if len(text) <= LONGEST:
        return text
    cut = text[:LONGEST]
    end = max(cut.rfind(". "), cut.rfind("\n"))
    return cut[:end + 1].strip() if end > 200 else cut[:cut.rfind(" ")]
