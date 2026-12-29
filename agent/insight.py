"""Write the stories at the end of the report page: python -m agent.insight [--dry-run] [--again]. This calls a paid service.

First, agent/web.py looks for events that may explain the changes that moved the most dollars. Then the model
reads that and what the handoff passes on, and nothing else. It points to figures and never types one: code looks
each one up, writes it into the text and decides how sure a cause may sound. A story that fails a check gets two
corrections. If it still fails, it is dropped and the others stay.

The audit runs this when it finishes. On the same data it writes nothing new and costs nothing.
"""
import argparse
import hashlib
import json
import re
import sys
from calendar import month_name
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

import anthropic
import duckdb

from pipeline.config import ROOT
from pipeline.load import connect

from . import handoff, settings, web
from .figures import FELL, ILLINOIS, ROSE, Figure, NoFigure, fill, locate, look_up, name
from .investigate import CHARS_PER_TOKEN, Budget, cost, most, prompt_tokens, record, text

STORIES, CORRECTIONS = 3, 2
PER_LOOKUP = 0.026  # dollars for one drug on the web, measured on 2026-12-28. For a dry run only
BODY = ("what_changed", "why", "comparison")
PARTS = ("title", *BODY, "next_step")
START = re.compile(r"(Check|Watch|Ask|Compare|Look|Review|Investigate|No action needed)\b")

AMOUNTS = re.compile(r"\b(half|halved|halving|doubl\w+|tripl\w+|quadrupl\w+|twice|thirds?|fourths?|dozens?|hundreds?|thousands?|millions?|billions?|\w+fold|"
                     r"ten|eleven|twelve|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety|\w+ (?:in|out of) (?:two|three|four|five|ten))\b|\ba quarter of\b", re.I)
SOME_STATES = re.compile(r"\b(most|nearly all|almost all|nearly every|almost every|all|every|few|many|several)( of)?( the)?( other)? states?\b", re.I)
# A claim about every other state. The typical state is only the one in the middle, so it can't carry it
ALL_OTHERS = re.compile(r"\b(than|unlike) (?:in )?(?:the |any |all )?other states?\b|\bother states (?:did|didn['’]t|have|haven['’]t|moved|saw|stayed|were|weren['’]t|barely|hardly|rose|fell|kept)\b|"
                        r"\b(?:only|just) (?:in )?Illinois\b|\bIllinois alone\b|\bno other states?\b", re.I)
NOT_ONLY = re.compile(r"\bnot\b[^.;:,]{0,25}$", re.I)  # "not a change in Illinois alone" says only that another state moved too
TOTAL = re.compile(r"\b(total|overall|altogether|statewide|all drugs)\b|\b(drug|Illinois(?:'s|’s)?(?: Medicaid)?(?: drug)?|the state(?:'s|’s)(?: drug)?) spending\b(?! (?:on|for)\b)|\bspent (?:less|more)\b(?! (?:on|for)\b)", re.I)
MOVED = re.compile(rf"\b({FELL}|{ROSE}|less|more)\b", re.I)
HEDGED = re.compile(r"\b(may|might|could|possibl[ey]|suggests?|perhaps|unclear|unknown|(?:doesn't|don't|does not|do not|can't|cannot) (?:show|say|explain|tell))\b", re.I)
TOO_SURE = re.compile(r"\b(clearly|certainly|definitely|undoubtedly|confirmed|confirms?|proves?|proven)\b", re.I)
SURE = re.compile(r"\b(likely|probably)\b", re.I)
# Reasons a model may know from elsewhere. They are fine only if the handoff has them too
OUTSIDE = re.compile(r"\b(medicare|negotiat\w+|patents?|rebates?|fda|shortages?|inflation|congress|federal|laws?|lawsuits?|manufacturers?|makers?|advertis\w+|indications?|guidelines?|exclusivity|approved for)\b", re.I)
HIDDEN = re.compile(r"\b(T\d+|c\d+|[a-z]+_[a-z_]+|the audit|the handoff)\b")
PROCESS = re.compile(r"\b((?:been |not |un)?reviewed|(?:the|no|any) reviews?|approved (?:list|numbers?|changes?)|(?:linked|listed|given) causes?|clears? review|on file|saved list)\b")
NOT = re.compile(r"\b(no|not|nothing|none|never|cannot|isn't|hasn't|haven't|doesn't|can't)\b[^.;:]{0,40}$", re.I)
# The tables count states past these two limits, so a story has to be able to name them
LIMITS = re.compile(r"\b(?:more than|over|at least) (15|30) ?(?:%|percent)")
FINE = {"Illinois", "Medicaid", "CMS", *month_name}
ELSEWHERE = re.compile(r"\b(typical|elsewhere|states?|national\w*)\b", re.I)
YEAR, LAST = re.compile(r"\b(year|annual\w*)\b", re.I), re.compile(r"\b(last quarter|previous quarter|prior quarter|quarter before|quarter earlier|one quarter|single quarter|that quarter)\b", re.I)


def tools() -> list[dict]:
    story = record(
        title=text(), drugs={"type": "array", "items": text()}, what_changed=text(), why=text(), reviewed_causes={"type": "array", "items": text()},
        comparison=text(), next_step=text(),
        figures={"type": "array", "items": record(
            id=text(description="f1, f2 and so on. Each story starts again at f1"), table=text(description="T1, T2 and so on"),
            row=text(description="The value in the table's first column"), column=text(), value=text(description="The value exactly as shown in the table"))})
    return [{"name": "submit_stories", "description": "Give the stories, the most important first. Call it once, when you are done.",
             "strict": True, "input_schema": record(stories={"type": "array", "items": story})}]


def system(web: bool = False) -> str:
    return Path(__file__).with_name("insight.md").read_text().format() + (Path(__file__).with_name("insight_web.md").read_text() if web else "")


def handed(h: dict) -> str:
    """Everything the writer reads. h has "web" only in the version that also gets facts from outside the data."""
    return handoff.text(h) + (web.for_writer(h["web"]) if h.get("web") else "")


def mark(h: dict, model: settings.Model) -> str:
    """Everything the stories depend on, except what the web said. If none of it changed, there is nothing new to write."""
    return hashlib.sha256("\n".join([system(web=True), json.dumps(tools()), handoff.text(h), web.rules(), json.dumps(web.tools()), model.id, model.effort]).encode()).hexdigest()


def sentences(said: str) -> list[str]:
    return [s for s in re.split(r"(?<=[.!?])\s+", said.strip()) if s]


def drugs_in(h: dict) -> set[str]:
    """Every drug the handoff names with a figure."""
    out = {r["drug"] for r in h["reasons"]} | {r["other_drug"] for r in h["reasons"] if r["other_drug"]} | {t.drug for t in h["tables"].values() if t.drug}
    return out | {r[0] for t in h["tables"].values() if t.columns[0] == "drug" for r in t.rows}


def names(said: str, drug: str) -> bool:
    return re.search(rf"\b{re.escape(drug)}\b", said, re.I) is not None


def causes_of(h: dict, story: dict) -> list[dict]:
    return [r for r in h["reasons"] if r["id"] in story["reviewed_causes"]]


def label(h: dict, story: dict) -> str:
    """How sure the cause may sound: as sure as the least certain drug in the story."""
    cited = causes_of(h, story)
    moved, levels = {m["drug"] for m in h["changes"]}, []
    for drug in set(story["drugs"]) - {r["other_drug"] for r in cited if r["drug"] in story["drugs"]}:
        mine = [r for r in cited if r["drug"] == drug]
        # A cause that covers little of the year's change doesn't explain it
        covers = drug in h["explained"] if drug in moved else any(r["quarter"] == h["quarter"] for r in mine)
        levels.append(0 if not mine or not covers else 2 if all(r["certainty"] == "backed by an official source" for r in mine) else 1)
    return ("possible", "likely", "confirmed")[min(levels, default=0)]


def figures_of(h: dict, story: dict) -> tuple[dict[str, Figure], list[str]]:
    found, problems, drugs = {}, [], drugs_in(h)
    for f in story["figures"]:
        try:
            if f["id"] in found or not re.fullmatch(r"f\d+", f["id"]):
                raise NoFigure("each figure needs its own id, such as f1")
            found[f["id"]] = look_up(h["tables"], h["quarter"], f, drugs)
        except NoFigure as e:
            problems.append(f"{f['id']}: {e}")
    return found, problems


def total_problem(h: dict, sentence: str, figures: dict[str, Figure]) -> str | None:
    """Whether a sentence gives all spending a direction that isn't settled, or the wrong one."""
    about_all = [f for f in figures.values() if f.about == "All drugs" and f.is_change]
    if not about_all and not (TOTAL.search(sentence) and MOVED.search(sentence)):
        return None
    clear = {p: bool(h["total"][f"last_{p}_direction_is_clear"]) for p in ("quarter", "year")}
    period = "year" if YEAR.search(sentence) else "quarter" if LAST.search(sentence) or about_all else None
    if period and clear[period]:
        down, up = (bool(re.search(rf"\b({words})\b", sentence, re.I)) for words in (f"{FELL}|less", f"{ROSE}|more"))
        fell = h["total"][f"change_from_last_{period}"] < 0
        return f"total spending {'fell' if fell else 'rose'} from last {period}, but this says otherwise: \"{sentence}\"" if down != up and down != fell else None
    settled = " and ".join(f"last {p}" for p in clear if clear[p])
    allowed = f"only the change from {settled} is, so name that one" if settled else "neither change is"
    return f"it isn't settled whether total spending rose or fell: {allowed}, or write about single drugs without the words total or overall: \"{sentence}\""


def problems_of(h: dict, story: dict, taken: set[str] = frozenset()) -> list[str]:
    """What keeps a story off the page. taken: the drugs of the stories that already passed."""
    figures, out = figures_of(h, story)
    if out:
        return out  # the rest can't be judged without them
    # A source marked after the full stop belongs to the sentence before it
    drugs, known, said = story["drugs"], drugs_in(h), {p: re.sub(r"([.!?])((?:\s*\{w\d+\})+)", r"\2\1", story[p].strip()) for p in PARTS}
    outside = {f["id"]: f for f in h.get("web", [])}
    if empty := [p for p in PARTS if not said[p]]:
        return [f"{', '.join(empty)} is empty"]
    whole = " ".join(said.values())
    held_now = {x["drug"] for x in h["held"] if x["quarter"] == h["quarter"]}
    if not drugs:
        out.append("name the drugs the story is about")
    for d in drugs:
        if d in held_now:
            out.append(f"{d} is held back this quarter, so no story can be about it")
        elif d not in known:
            out.append(f"{d} isn't in the tables. Spell it as they do")
        elif d in taken:
            out.append(f"another story is already about {d}")
        elif not names(whole, d):
            out.append(f"the story never names {d}")
    # Which figures stand where
    used = {p: re.findall(r"\{(f\d+)\}", said[p]) for p in PARTS}
    if used["title"]:
        out.append("the title can't hold a figure")
    if idle := set(figures) - {f for fs in used.values() for f in fs}:
        out.append(f"{', '.join(sorted(idle))} isn't used in the text")
    if len(figures) > 10:
        out.append("use at most ten figures")
    for p in BODY:
        if not used[p]:
            out.append(f"{p} needs at least one figure")
    there = [figures[i] for i in used["comparison"] if i in figures and figures[i].where != ILLINOIS]
    if used["comparison"] and not there:
        out.append("comparison needs a figure about other states")
    ours = {(f.about, f.what, f.quarter, f.against) for f in figures.values() if f.where == ILLINOIS}
    for f in there:
        if f.is_change and (f.about, f.what, f.quarter, f.against) not in ours:
            out.append(f"the comparison gives the typical state's change in {f.what} for {f.about}, {f.when()}. Give Illinois's change in the same thing over the same time too, or compare something else")
    for p in PARTS:
        for w in dict.fromkeys(re.findall(r"\{(w\d+)\}", said[p])):
            if w not in outside:
                out.append(f"there is no outside fact {w}")
            elif p not in ("why", "comparison"):
                out.append(f"{p} can't use an outside fact. Only the why and the comparison can")
            elif not names(whole, outside[w]["drug"]):
                out.append(f"{w} is about {outside[w]['drug']}, and this story isn't")
    # Words
    vocabulary, spelled = set(re.findall(r"[a-z]+", handoff.text(h).lower())), sorted((d for d in known if re.search(r"\d", d)), key=len, reverse=True)
    level, seen = label(h, story), ""
    first_year = int(min(r[0] for t in h["tables"].values() if t.columns[0] == "quarter" for r in t.rows)[:4]) if any(t.columns[0] == "quarter" for t in h["tables"].values()) else 0
    years = "|".join(str(y) for y in range(first_year, int(h["quarter"][:4]) + 1))
    for p in PARTS:
        written, wrong = fill(said[p], figures)
        out += wrong
        bare = re.sub(rf"\{{[fw]\d+\}}|\bQ[1-4] (?:{years})\b|\b(?:{years})-Q[1-4]\b|\b(?:{years})\b", " ", said[p])
        bare = re.sub(r"\bQ[1-4]\b", " ", bare)
        there_too = " ".join(figures[i].what for i in used[p] if i in figures)
        bare = LIMITS.sub(lambda m: " " if f"more than {m[1]}%" in there_too else m[0], bare)
        for d in spelled:
            bare = re.sub(re.escape(d), " ", bare, flags=re.I)
        if m := re.search(r"\S*\d\S*", bare):
            out.append(f"{p} types a number ({m[0]}). Point to a figure instead")
        if m := AMOUNTS.search(bare):
            out.append(f"{p} gives an amount in words ({m[0]}). Point to a figure instead")
        if m := HIDDEN.search(re.sub(r"\{[fw]\d+\}", "", said[p])):
            out.append(f"{p} mentions something the reader can't see: {m[0]}")
        before, moved = "", False
        for s in sentences(said[p]):
            mine = {i: figures[i] for i in re.findall(r"\{(f\d+)\}", s) if i in figures}
            seen += " " + s
            # What a cited page says may be said too, in that sentence only
            allowed = vocabulary | {x for w in re.findall(r"\{(w\d+)\}", s) if w in outside for x in re.findall(r"[a-z]+", (outside[w]["claim"] + " " + outside[w]["quote"]).lower())}
            if p != "next_step" and (m := next((m for m in OUTSIDE.finditer(s) if m[0].lower() not in allowed), None)):
                out.append(f"{p} brings in something from outside the tables: {m[0]}")
            if m := SOME_STATES.search(s):
                if not any(f.where != ILLINOIS for f in mine.values()):
                    out.append(f"\"{m[0]}\" needs a figure about other states in the same sentence")
            moved, moved_before = any(f.over and f.value > 0 for f in mine.values()), moved
            for m in ALL_OTHERS.finditer(s):
                backed = "Illinois" in m[0] and NOT_ONLY.search(s[:m.start()]) and moved_before
                if not backed and not any(f.over for f in mine.values()):
                    out.append(f"\"{m[0]}\" speaks for every state. Say \"the typical state\", or give a count of states that moved in the same sentence")
            for i, f in mine.items():
                right, other = (YEAR, LAST) if f.over == 4 else (LAST, YEAR)
                # "Over the same year, use fell far less. Spending fell by more than 30% in 16 states." The first sentence sets the time for both
                if f.over and not (right.search(s) or right.search(before) and not other.search(before + s)):
                    out.append(f"{i} counts states that moved from {'a year before' if f.over == 4 else 'the quarter before'}. Say that in the same sentence")
            if why := total_problem(h, s, mine):
                out.append(why)
            for i, f in mine.items():
                if f.where != ILLINOIS and not ELSEWHERE.search(s):
                    out.append(f"{i} is about {f.where}, but its sentence doesn't say so: \"{s}\"")
                if f.about in known and not names(seen, f.about):
                    out.append(f"{i} is about {f.about}, but the text hasn't named it by then")
            spans = {4 if int(f.quarter[:4]) * 4 + int(f.quarter[-1]) - int(f.against[:4]) * 4 - int(f.against[-1]) == 4 else 1 for f in mine.values() if f.is_change}
            if spans == {1} and YEAR.search(s) and not LAST.search(s) and "quarter" not in s.lower():
                out.append(f"this sentence speaks of a year, but its figure is a change from the quarter before: \"{s}\"")
            if spans == {4} and LAST.search(s) and not YEAR.search(s):
                out.append(f"this sentence speaks of a quarter, but its figure is a change from a year before: \"{s}\"")
            strange = [w for w in re.findall(r"(?<=[a-z,;] )[A-Z][A-Za-z]+", s) if w.lower() not in allowed and w not in FINE]
            if strange and p != "next_step":
                out.append(f"{p} names something the tables don't: {', '.join(strange)}")
            before = s
        if p != "next_step":
            if m := PROCESS.search(said[p]):
                out.append(f"{p} speaks of how the numbers were checked ({m[0]}). The page says that itself")
            if level != "confirmed" and (m := next((m for m in TOO_SURE.finditer(said[p]) if not NOT.search(said[p][:m.start()])), None)):
                out.append(f"{p} sounds too sure ({m[0]}): the cause is only {level}")
            if level == "possible" and (m := SURE.search(said[p])):
                out.append(f"{p} says {m[0]}, but no reviewed cause covers this, so it is only possible")
    if level == "possible" and not HEDGED.search(said["why"]):
        out.append("no reviewed cause covers this, so the why must say may, might, could or suggests")
    # Reviewed causes
    ids = {r["id"]: r for r in h["reasons"]}
    for c in story["reviewed_causes"]:
        if c not in ids:
            out.append(f"there is no reviewed cause {c}")
        elif ids[c]["drug"] not in drugs or not ids[c]["explains_spending"]:
            out.append(f"{c} doesn't explain this story's change in spending")
    for d in set(drugs) & set(h["explained"]):
        mine = [r["id"] for r in h["reasons"] if r["drug"] == d and r["explains_spending"]]
        if not set(mine) & set(story["reviewed_causes"]):
            out.append(f"the audit settled why {d} moved ({', '.join(mine)}), so the why must rest on that")
    if not START.match(said["next_step"]):
        out.append("next_step must start with Check, Watch, Ask, Compare, Look, Review or Investigate, or say No action needed")
    if len(said["title"]) > 90:
        out.append("the title is over 90 characters")
    if (n := len(whole.split())) > 190:
        out.append(f"the story has {n} words. Keep it under 150")
    return list(dict.fromkeys(out))


def card(h: dict, story: dict) -> dict:
    """A story as the page shows it: figures written in, and what code adds about its cause and what is held."""
    figures, _ = figures_of(h, story)
    cited = causes_of(h, story)
    reasons = dict.fromkeys(r["meaning"] + (f" ({r['drug']} and {r['other_drug']})" if r["other_drug"] else "") for r in cited)
    held = {}
    for x in h["held"]:
        if x["drug"] in {*story["drugs"], *(r["other_drug"] for r in cited)} - {None}:
            held.setdefault(x["drug"], []).append(name(x["quarter"]))
    sources = {n["url"]: {"title": n["title"], "published": n["published"], "url": n["url"]} for r in cited for n in r["notices"]}
    sources |= {x["url"]: {"title": "Illinois Medicaid Preferred Drug List", "published": x["since"], "url": x["url"]} for r in cited for x in r["drug_list"]}
    order = dict.fromkeys(re.findall(r"\{(f\d+)\}", " ".join(story[p] for p in PARTS)))
    outside, cited_web = {f["id"]: f for f in h.get("web", [])}, list(dict.fromkeys(re.findall(r"\{(w\d+)\}", " ".join(story[p] for p in PARTS))))
    numbered = lambda said: re.sub(r"\s*\{(w\d+)\}", lambda m: f" [{cited_web.index(m[1]) + 1}]", said)
    return {p: numbered(fill(story[p].strip(), figures)[0]) for p in PARTS} | {
        "web": [{k: outside[w][k] for k in ("drug", "title", "site", "url", "quote", "when")} for w in cited_web],
        "drugs": story["drugs"], "label": label(h, story), "causes": list(reasons), "sources": list(sources.values()),
        "in_review": [{"drug": d, "quarters": sorted(qs, key=lambda q: (q[-4:], q))} for d, qs in held.items()],
        "figures": [{"about": f.about, "what": f.what, "where": f.where, "when": f.when(), "text": f.text()} for f in (figures[i] for i in order)]}


@dataclass
class Result:
    stories: list[dict] = field(default_factory=list)
    dropped: list[dict] = field(default_factory=list)  # each with its problems
    stopped: str | None = None  # why there is no usable answer
    try_again: bool = False     # it stopped for a reason that has nothing to do with the stories
    cost: float = 0.0
    calls: int = 0
    log: list = field(default_factory=list)


def write(client, h: dict, budget: Budget, model: settings.Model = settings.WRITER) -> Result:
    messages, out, corrected, rules = [{"role": "user", "content": handed(h)}], Result(), 0, system(bool(h.get("web")))
    out.log.append(messages[0])
    # Tokens the next prompt can have at most. Tables full of digits took 1.85 characters per token, so this leaves room
    size = 1000 + (len(rules) + len(json.dumps(tools())) + len(messages[0]["content"])) * 2 // 3
    while True:
        highest = most(model, size)
        if out.calls >= model.max_calls:
            out.stopped = "no answer within the allowed replies"
        elif size > settings.MAX_PROMPT:
            out.stopped = "there is too much to read"
        elif out.cost + highest > model.case_limit or not budget.reserve(highest):
            out.stopped, out.try_again = "the spending limit was reached", True
        if out.stopped:
            return out
        spent = 0.0
        try:
            reply = client.messages.create(
                model=model.id, max_tokens=model.max_tokens, output_config={"effort": model.effort}, system=rules, timeout=600,  # a long reply without streaming needs its own limit
                cache_control={"type": "ephemeral"}, tools=tools(), messages=messages)
            spent = cost(model, reply.usage)
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as e:
            out.stopped, out.try_again = f"the service was unavailable ({type(e).__name__})", True
            return out
        finally:
            budget.settle(highest, spent)
        out.cost += spent
        out.calls += 1
        size = 1000 + prompt_tokens(reply.usage) + reply.usage.output_tokens
        if reply.content:
            messages.append({"role": "assistant", "content": reply.content})
        out.log.append({"role": "assistant", "model": model.id, "content": [b.model_dump() for b in reply.content],
                        "stop_reason": reply.stop_reason, "usage": reply.usage.model_dump(), "cost": spent})
        calls = [b for b in reply.content if b.type == "tool_use"]
        if reply.stop_reason == "end_turn":
            answer = "Call submit_stories to hand in the stories."
        elif reply.stop_reason != "tool_use":
            out.stopped = f"no usable reply ({reply.stop_reason})"
            return out
        else:
            room = STORIES - len(out.stories)
            given = [s for c in calls for s in c.input["stories"]]
            failed = []
            for story in given[:room]:
                taken = {d for s in out.stories for d in s["drugs"]}
                if wrong := problems_of(h, story, taken):
                    failed.append(story | {"problems": wrong})
                else:
                    out.stories.append(story)
            if corrected == CORRECTIONS or not failed:
                out.dropped = failed
                return out
            corrected += 1
            said = [f"Recorded: {', '.join(repr(s['title']) for s in out.stories) or 'none yet'}. Don't send those again. Fix the ones below and submit only them. If one can't be fixed, leave it out."]
            said += [f"\n\"{s['title']}\":\n- " + "\n- ".join(s["problems"]) for s in failed]
            out.dropped = failed  # stands if no better answer comes
            answer = [{"type": "tool_result", "tool_use_id": c.id, "content": "\n".join(said), "is_error": True} for c in calls]
        messages.append({"role": "user", "content": answer})
        out.log.append(messages[-1])
        size += len(json.dumps(messages[-1]))


# ---------- Keeping them ----------
# Table and cause numbers shift when something else is approved, so a saved story names the tables and causes themselves
def to_keep(h: dict, story: dict) -> dict:
    causes, figures = {r["id"]: [r["drug"], r["quarter"], r["cause"]] for r in h["reasons"]}, []
    for f in story["figures"]:
        table, f = locate(h["tables"], f)
        behind = f["row"].split(".") if table.columns[0] == "figure" else None
        figures.append(f | {"title": table.title, "drug": table.drug, "behind": behind and [causes[behind[0]], behind[1]]})
    return story | {"figures": figures, "reviewed_causes": [causes[c] for c in story["reviewed_causes"]]}


def from_kept(h: dict, story: dict) -> dict:
    tables, causes = {(t.title, t.drug): t.id for t in h["tables"].values()}, {(r["drug"], r["quarter"], r["cause"]): r["id"] for r in h["reasons"]}
    cause = lambda c: causes.get(tuple(c), "none")
    return story | {"reviewed_causes": [cause(c) for c in story["reviewed_causes"]], "figures": [
        {"id": f["id"], "column": f["column"], "value": f["value"], "table": tables.get((f["title"], f["drug"]), "none"),
         "row": f"{cause(f['behind'][0])}.{f['behind'][1]}" if f["behind"] else f["row"]} for f in story["figures"]]}


def newest(con, quarter: str) -> dict | None:
    if not con.execute("select count(*) from duckdb_tables() where schema_name = 'ops' and table_name = 'stories'").fetchone()[0]:
        return None
    found = handoff.rows(con, "select * from ops.stories where quarter = ? order by written_at desc limit 1", quarter)
    return found[0] if found else None


def for_page(db: Path, quarter: str) -> dict:
    """The stories that still hold on today's data. Free: it asks no model.

    A story written before a number was settled stays only if every figure, cause and claim in it still passes.
    """
    with duckdb.connect(str(db), read_only=True) as con:
        last = newest(con, quarter)
    if last is None:
        return {"written": None, "stories": [], "outdated": 0}
    h, good, given = handoff.build(db, quarter) | {"web": json.loads(last.get("web") or "[]")}, [], json.loads(last["stories"])
    for story in given:
        story = from_kept(h, story)
        if not problems_of(h, story, {d for s in good for d in s["drugs"]}):
            good.append(story)
    rank = {m["drug"]: i for i, m in enumerate(h["changes"])}  # the story about the most dollars comes first
    good.sort(key=lambda s: min(rank.get(d, len(rank)) for d in s["drugs"]))
    return {"written": last["written_at"], "model": last["model"], "stories": [card(h, s) for s in good], "outdated": len(given) - len(good)}


# ---------- What the web said ----------
def known(con, h: dict) -> dict[str, list[dict]]:
    """Facts from earlier lookups, by drug, where the question is still the same."""
    marks = {web.mark(h, m["drug"]): m["drug"] for m in h["changes"]}
    if not con.execute("select count(*) from duckdb_tables() where schema_name = 'ops' and table_name = 'lookups'").fetchone()[0]:
        return {}
    return {marks[r["mark"]]: json.loads(r["facts"]) for r in handoff.rows(con, "select mark, facts from ops.lookups where list_contains(?::varchar[], mark) order by looked_at", list(marks))}


def ask_the_web(client, data_dir: Path, h: dict, before: dict[str, list[dict]], limit: float) -> tuple[list[dict], float]:
    """Facts about every drug that moved a lot, and what they cost. Only a new question is paid for."""
    drugs, budget = [m["drug"] for m in h["changes"]], Budget(limit)
    _, found = web.research(client, h, budget, data_dir / "web", [d for d in drugs if d not in before])
    with connect(data_dir) as con:
        for x in found:
            if not x.try_again:
                con.execute("insert into ops.lookups by name select ? as quarter, ? as drug, ? as mark, ? as facts, ? as cost_usd",
                            [h["quarter"], x.drug, web.mark(h, x.drug), json.dumps(x.facts), x.cost])
    for x in found:
        print(f"  Web, {x.drug}: {len(x.facts)} facts in {x.searches} searches, ${x.cost:.4f}" + (f" ({x.stopped})" if x.stopped else ""))
    facts = before | {x.drug: x.facts for x in found}
    return web.numbered([f for d in drugs for f in facts[d]]), budget.spent


def run(data_dir: Path, limit: float, dry_run: bool = False, again: bool = False) -> int:
    db, model = data_dir / "audit.duckdb", settings.WRITER
    try:
        h = handoff.build(db)
    except handoff.NotReady as e:
        print(f"No new stories: {e}", file=sys.stderr)
        return 1
    this = mark(h, model)
    with duckdb.connect(str(db), read_only=True) as con:
        last, before = newest(con, h["quarter"]), known(con, h)
    new = len(h["changes"]) - len(before)
    if last and last["mark"] == this and not new and not again:
        print(f"{h['quarter']}: nothing changed since the last stories, so there is nothing to pay for")
        return 0
    if dry_run:
        tokens = (len(system(web=True)) + len(json.dumps(tools())) + len(handoff.text(h))) / CHARS_PER_TOKEN
        print(f"{h['quarter']}: about ${(tokens * model.prices[1] + 15000 * model.prices[3]) / 1e6 + new * PER_LOOKUP:.2f} on {model.id}, with {new} drugs to look up on the web. Nothing was sent.")
        return 0
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    client = anthropic.Anthropic(max_retries=4)
    # Enough is kept back for writing, whatever the searches cost
    facts, looked = ask_the_web(client, data_dir, h, before, min(settings.RESEARCH_LIMIT, max(0.0, limit - model.case_limit)))
    if last and last["mark"] == this and facts == json.loads(last.get("web") or "[]") and not again:
        print(f"{h['quarter']}: the web had nothing new, so the last stories stay. ${looked:.4f}")
        return 0
    h["web"] = facts
    result = write(client, h, Budget(limit - looked), model)
    folder = data_dir / "insights"
    folder.mkdir(exist_ok=True)
    (folder / f"{run_id}.json").write_text(json.dumps(result.__dict__, indent=1, default=str))
    if result.stories or not result.stopped:  # an answer without a usable story is kept too, so it isn't paid for again
        with connect(data_dir) as con:
            con.execute("insert into ops.stories by name select ? as run_id, ? as quarter, ? as model, ? as mark, ? as stories, ? as dropped, ? as web, ? as cost_usd",
                        [run_id, h["quarter"], model.id, this, json.dumps([to_keep(h, s) for s in result.stories]),
                         json.dumps(result.dropped), json.dumps(facts), result.cost + looked])
    print(f"{h['quarter']}: {len(result.stories)} stories written, {len(result.dropped)} dropped, ${result.cost + looked:.4f}")
    for s in result.dropped:
        print(f"  Dropped \"{s['title']}\": {'; '.join(s['problems'])}")
    if result.stopped:
        print(f"STOPPED: {result.stopped}", file=sys.stderr)
    return 1 if result.stopped and not result.stories else 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    p.add_argument("--limit", type=float, default=settings.STORIES_LIMIT, help="most to spend, in dollars")
    p.add_argument("--dry-run", action="store_true", help="say what it would cost and send nothing")
    p.add_argument("--again", action="store_true", help="write new stories even if nothing changed")
    a = p.parse_args()
    code = run(a.data_dir, a.limit, a.dry_run, a.again)
    if not a.dry_run:
        from report.build import refresh  # here, because the report reads stories through this module
        refresh(a.data_dir)
    return code


if __name__ == "__main__":
    sys.exit(main())
