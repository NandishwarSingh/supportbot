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
ENOUGH = 9       # seconds that must be left to look something up again
INSIDE = re.compile(r"\b(the|these|those|in|given|no|any) rows?\b(?!\s+\d)|\bdatabase\b|\bSQL\b", re.I)  # what a customer never hears about
# "Book 2 berths to Goa", but not "order 51790 status".
COMMAND = re.compile(r"\W*((please|pls|plz|kindly|hi|hello|ok)\W+)*(book|reserve|send|reschedule|arrange|(cancel|change)(?!\s+(ho|policy|charge|fee))|order\s+(me\s+)?(\d{1,2}|one|two|an?|the)\s+[a-z])", re.I)
NO_NUMBER = re.compile(r"\b(no|without|missing|needs?|not|didn't)\b[^.]{0,40}\b(order|booking|reference|ticket|loan|account|record)\b[^.]{0,20}\b(number|id)\b"
                       r"|\bno number\b|\bnumber (was |is )?(not|missing)\b", re.I)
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
    typed = [n for m in messages for n in NUMBER.findall(m)]
    if known := await source.recognise(typed):
        asked[1]["content"] += prompts.NUMBERS + "\n".join(f"  {said!r} is {place} {stored!r}" for said, place, stored in known)
        if any(source.is_record(place) for _, place, _ in known):
            asked[1]["content"] += prompts.RECORD
        typed += [stored for _, _, stored in known]

    if COMMAND.match(turn.message):
        asked[1]["content"] += prompts.REQUEST
    if source.tax_extra:
        asked[1]["content"] += prompts.TAX

    results = await find(source, models, asked, messages, typed, until, trace)
    if isinstance(results, str):
        return results
    text, missing = await write(source, session, turn, results, models, until, trace, today)
    if missing and until - time.monotonic() > ENOUGH:
        # Perhaps the question needs a sum the queries didn't do. The model that writes may not do it, so it's looked up.
        asked.append({"role": "user", "content": prompts.WORK_OUT.format(figures=", ".join(missing))})
        if more := await work_out(source, models, asked, typed, until, trace):
            results = more
            text, missing = await write(source, session, turn, results, models, until, trace, today)
    if missing:
        text, missing = await write(source, session, turn, results, models, until, trace, today, without=(text, missing))
    if missing:
        trace["why"] = "couldn't write it without unfounded figures"
        raise HandOff
    return text


async def find(source, models, asked, messages, typed, until, trace):
    """Has the queries planned and run, and corrected when they fail or find nothing. Adds the last plan to `asked`.
    Returns the results, or the line to say when there's nothing to look up."""
    corrected = 0
    while True:
        plan = await models.ask(asked, until)
        trace.setdefault("plans", []).append(plan)
        if found := re.match(r"\W*HANDOFF\b\W*(.*)", plan, re.S):
            trace["why"] = found[1]
            raise HandOff(prompts.NEEDS_NUMBER if NO_NUMBER.search(found[1]) else prompts.HANDOFF)
        asked.append({"role": "assistant", "content": plan})
        queries = queries_in(plan)
        said = None if queries else re.match(r"\W*SAY:\s*(.+)", plan, re.S)
        if said and SMALL_TALK.search(messages[-1]) and not Known([], messages).missing(said[1]):
            return tidy(said[1])
        results = await look_up(source, queries, typed)
        trace["results"] = results
        problems = [f"This query failed: {r.query}\nError: {r.problem}" for r in results if r.problem]
        if not problems and not all(r.empty for r in results) or corrected == AGAIN or corrected and not problems:
            break
        corrected += 1
        asked.append({"role": "user", "content": prompts.FAILED.format(problems="\n\n".join(problems)) if problems else prompts.EMPTY})
    results = [r for r in results if not r.problem]
    if not results:
        trace["why"] = "no query worked"
        raise HandOff
    return results


async def work_out(source, models, asked, typed, until, trace):
    """The results of better queries, or nothing if the ones there were are fine."""
    plan = await models.ask(asked, until)
    trace.setdefault("plans", []).append(plan)
    results = [r for r in await look_up(source, queries_in(plan), typed) if not r.problem and not r.empty] if queries_in(plan) else []
    if results:
        trace["results"] = results
    return results


async def write(source, session, turn, results, models, until, trace, today, without=None):
    """Turns the rows into a reply. Returns it with the figures in it that came from nowhere, which there should be none of.
    `without` holds an earlier reply and the figures it has to do without."""
    turn.queries = [r.query for r in results]
    messages = [t.message for t in session.turns] + [turn.message]
    # The queries count too: a 3% tax or a 60% child price is a number in them, taken from the business's own rules.
    known = Known([row for r in results for row in r.rows] + [[len(r.rows) for r in results]], messages + turn.queries + [str(source.today)],
                  about=" ".join(turn.queries + [c for r in results for c in r.columns] + source.notes(turn.queries)))
    asked = [{"role": "system", "content": prompts.WRITE.format(business=source.business, today=today)},
             {"role": "user", "content": conversation(session, turn) + "\n\n" + "\n\n".join(map(table, results)) + about_columns(source, turn.queries) + prompts.LANGUAGE.format(message=turn.message)}]
    if without:
        asked += [{"role": "assistant", "content": without[0]}, {"role": "user", "content": prompts.UNFOUNDED.format(figures=", ".join(without[1]))}]
    for last in (False, True):
        said = await models.ask(asked, until, think=False)
        trace.setdefault("replies", []).append(said)
        if not last and not without and re.match(r"\W*HANDOFF\b", said):
            # One reply in a few gives up on rows that do hold the answer, so giving up takes two.
            said = await models.ask(asked + [{"role": "assistant", "content": said}, {"role": "user", "content": prompts.SECOND_LOOK}], until, think=False)
            trace["replies"].append(said)
        if re.match(r"\W*HANDOFF\b", said) or last and INSIDE.search(said):
            trace["why"] = "the rows don't answer it"
            raise HandOff
        if not INSIDE.search(said):
            break
        asked += [{"role": "assistant", "content": said}, {"role": "user", "content": prompts.INSIDE}]
    text = tidy(said)
    if missing := known.missing(text):
        trace.setdefault("unfounded", []).append(missing)
    return text, missing


async def look_up(source, queries, typed):
    """Runs the planned queries side by side. A closed column or somebody's record ends in a handoff. `typed` holds the
    numbers the customer gave, which open their own records."""
    if not queries:
        return [Result("", problem="there was no SELECT query in the reply")]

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


def about_columns(source, queries):
    """Notes the business left on the columns that were used, such as "without GST"."""
    notes = source.notes(queries)
    return prompts.COLUMN_NOTES + "\n".join(f"  {n}" for n in dict.fromkeys(notes)) if notes else ""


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
