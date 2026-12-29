"""One case, start to finish: show the evidence, answer the agent's questions, check what it decides.

Whatever goes wrong (a refusal, a cut-off reply, a limit, no answer), the numbers stay held for a person.
"""
import copy
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import anthropic

from . import packet, rules, settings
from .causes import ALL_CAUSES, CAUSES, VERDICTS
from .checks import approval_problem, evidence_problems, form_problems, official
from .data import BadQuery


class Budget:
    """Money spent, shared by every case in a run. Each call first sets aside the most it could cost.

    A call usually costs far less than that. So one that doesn't fit beside the calls still running waits for them.
    """

    def __init__(self, limit: float):
        self.limit, self.spent, self.held, self.running, self._change = limit, 0.0, 0.0, 0, threading.Condition()

    def reserve(self, most: float) -> bool:
        with self._change:
            while self.spent + self.held + most > self.limit:
                if not self.running or self.spent + most > self.limit:
                    return False
                self._change.wait()
            self.held += most
            self.running += 1
            return True

    def settle(self, most: float, spent: float) -> None:
        with self._change:
            self.held -= most
            self.running -= 1
            self.spent += spent
            self._change.notify_all()

    def stop(self) -> None:
        with self._change:
            self.limit = 0.0
            self._change.notify_all()


def most(model: settings.Model, tokens: int) -> float:
    """The most a call can cost with a prompt of up to this many tokens: all of it new, and the longest reply."""
    _, written, _, out = model.prices
    return (tokens * written + settings.MAX_TOKENS * out) / 1e6


def cost(model: settings.Model, usage) -> float:
    new, written, read, out = model.prices
    return (usage.input_tokens * new + (usage.cache_creation_input_tokens or 0) * written
            + (usage.cache_read_input_tokens or 0) * read + usage.output_tokens * out) / 1e6


def prompt_tokens(usage) -> int:
    return usage.input_tokens + (usage.cache_creation_input_tokens or 0) + (usage.cache_read_input_tokens or 0)


def text(**extra) -> dict:
    return {"type": "string", **extra}


def record(**properties) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def tools(notices: bool) -> list[dict]:
    finding = dict(
        number=text(description="n1, n2 and so on"),
        explanation=text(description="Two or three plain sentences: what happened, and why the other explanations don't fit"),
        verdict=text(enum=list(VERDICTS)),
        cause=text(enum=list(ALL_CAUSES), description="A cause that belongs to the verdict"),
        other_drug=text(description="For switched_drug or wrong_drug: the other drug's name as written in the tables. Otherwise empty"),
        evidence={"type": "array", "items": record(
            table=text(description="T1, S1 and so on"), row=text(description="The value in the table's first column"),
            column=text(), value=text(description="The value exactly as shown"), shows=text(description="What this figure tells us, in a few words"))})
    if notices:
        finding["notices"] = {"type": "array", "description": "Notices that support the finding. Empty if none does",
                              "items": record(doc_id=text(), quote=text(description="Words copied exactly from the notice"))}
    out = [
        {"name": "run_sql", "description": "Run one DuckDB SELECT when the tables leave a question open. Returns up to 40 rows as a new table "
            "you can cite. Name computed columns with AS, and make the first column a unique label. Tables: "
            "drug_quarters (every state: state, drug, drug_type, quarter, spend, units, prescriptions, price_per_unit, units_per_prescription, "
            "cost_per_prescription, price_vs_national, row_count, hidden_rows, spend_change_pct, prescriptions_change_pct, price_change_pct, enrollment, typical_units_per_prescription, first_reported); "
            "illinois_rows (drug, drug_code, payment_type, quarter, status, units, prescriptions, spend, price_per_unit, national_price, file_version); "
            "state_totals (state, payment_type, quarter, row_count, hidden_rows, prescriptions, spend); "
            "code_states (drug_code, quarter, states_reporting, typical_units_per_prescription); "
            "drug_list (drug, listed_name, form, status, note, first_listed, last_listed, since_first_saved_list: if true, the start is unknown). State is a code such as 'IL', quarter is text such as '2025-Q3', spend is in dollars.",
         "strict": True, "input_schema": record(sql=text(), why=text(description="The question this answers"))}]
    if notices:
        out += [
            {"name": "search_notices", "description": "Find official Illinois notices that contain the most of these words. Use a drug name or a topic, such as 'prior authorization'.",
             "strict": True, "input_schema": record(words={"type": "array", "items": text()})},
            {"name": "read_notice", "description": "Read one official notice.", "strict": True, "input_schema": record(doc_id=text())}]
    return out + [{"name": "submit_findings", "description": "Give your decision on every number. Call it once, when you are done.",
                   "strict": True, "input_schema": record(findings={"type": "array", "items": record(**finding)})}]


def system(notices: bool, model: settings.Model) -> str:
    causes = "\n\n".join(f"For **{v}**:\n" + "\n".join(f"- `{c}`: {t}" for c, t in group.items()) for v, group in CAUSES.items())
    about = ("If a policy might explain the change, `search_notices` and `read_notice` search official Illinois notices. A notice supports an "
             "explanation only if it names the drug or covers all drugs, and its date fits. It is never enough by itself: the figures must agree. " if notices else "")
    return Path(__file__).with_name("instructions.md").read_text().format(causes=causes, notices=about, calls=model.max_calls)


@dataclass
class Result:
    case: str
    answers: list[dict]
    stopped: str | None  # why there is no usable answer
    try_again: bool = False  # it stopped for a reason that has nothing to do with the case
    cost: float = 0.0
    calls: int = 0
    log: list = field(default_factory=list)


def search(con, words: list[str]) -> str:
    rows = con.cursor().execute("""
        select doc_id, published, title, len(list_filter(?::varchar[], lambda w: contains(lower(title || ' ' || text), lower(w)))) as hits
        from notices where hits > 0 order by hits desc, published desc limit 8""", [[w for w in words if w.strip()]]).fetchall()
    return "\n".join(["doc_id | published | title", *(" | ".join(map(str, r[:3])) for r in rows)]) if rows else "No notice contains these words."


def use_tool(con, case: packet.Case, name: str, given: dict) -> tuple[str, bool]:
    """Run one tool. Returns what to tell the model, and whether it is an error."""
    if name == "run_sql":
        try:
            found = packet.add(con, case, given["why"], given["sql"], prefix="S").text()
            return found if len(found) <= settings.MAX_RESULT else found[:settings.MAX_RESULT] + "\n(cut off here: ask for less)", False
        except BadQuery as e:
            return str(e), True
    if name == "search_notices":
        return search(con, given["words"]), False
    if name == "read_notice":
        row = con.cursor().execute("select published, title, text from notices where doc_id = ?", [given["doc_id"]]).fetchone()
        return (f"{row[1]}\nPublished {row[0]}\n\n{row[2][:settings.MAX_RESULT]}", False) if row else ("There is no such notice.", True)
    return f"There is no tool called {name}.", True


def decide(con, case: packet.Case, findings: list[dict], bad: dict[str, list[str]]) -> list[dict]:
    """Turn checked findings into final answers. Doubtful ones become unclear, which means a person.

    bad: the numbers whose evidence didn't hold up, with what was wrong. Theirs doesn't count as an answer.
    """
    out = []
    for n in case.numbers:
        f = next(x for x in findings if x["number"] == n.id)
        why = "the agent isn't sure" if f["verdict"] == "unclear" else None
        if f["verdict"] == "approve":
            why = approval_problem(con, n, f)
        said = f["verdict"], f["cause"]
        if n.id in bad:
            why, said = "its evidence didn't hold up: " + "; ".join(bad[n.id]), ("unclear", "no_explanation")
        out.append({"drug": n.drug, "quarter": n.quarter,
                    "verdict": "unclear" if why else f["verdict"], "cause": "no_explanation" if why else f["cause"], "to_person": why,
                    "agent_verdict": said[0], "agent_cause": said[1], "explanation": f["explanation"], "other_drug": f["other_drug"],
                    "official": official(con, n, f), "notices": f.get("notices", []),
                    # A table of the agent's own has a title in its own words, so only the code's titles are kept
                    "evidence": [{"table": case.tables[e["table"]].title if e["table"].startswith("T") else "a query of the agent's own",
                                  **{k: e[k] for k in ("row", "column", "value", "shows", "sql")}} for e in f["evidence"] if "sql" in e]})
    return out


def investigate(client, con, case_id: str, numbers: list[dict], budget: Budget, notices: bool = True,
                model: settings.Model = settings.FIRST) -> Result:
    case = packet.build(con, case_id, numbers, notices)
    result = Result(case_id, [], None)
    messages = [{"role": "user", "content": packet.text(case)}]
    result.log.append(messages[0])
    reminded = corrected = False
    # Tokens the next prompt can have at most: what was counted so far, plus one for every new character
    size = 1000 + len(system(notices, model)) + len(json.dumps(tools(notices))) + len(messages[0]["content"])
    while True:
        highest = most(model, size)
        if result.calls >= model.max_calls:
            result.stopped = "no answer within the allowed replies"
        elif result.cost + highest > model.case_limit:
            result.stopped = "the case reached its spending limit"
        elif size > settings.MAX_PROMPT:
            result.stopped = "the case grew too long"
        elif not budget.reserve(highest):
            result.stopped, result.try_again = "the run reached its spending limit", True
        if result.stopped:
            return result
        spent = 0.0
        try:
            reply = client.messages.create(
                model=model.id, max_tokens=settings.MAX_TOKENS, output_config={"effort": model.effort},
                system=[{"type": "text", "text": system(notices, model), "cache_control": {"type": "ephemeral"}}],
                cache_control={"type": "ephemeral"}, tools=tools(notices), messages=messages)
            spent = cost(model, reply.usage)
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as e:
            result.try_again = True
            result.stopped = f"the service was unavailable ({type(e).__name__})"  # after the library's own retries
            return result  # anything else, such as a bad key, stops the whole run
        finally:
            budget.settle(highest, spent)
        result.cost += spent
        result.calls += 1
        size = 1000 + prompt_tokens(reply.usage) + reply.usage.output_tokens
        if reply.content:  # an empty reply can't be sent back
            messages.append({"role": "assistant", "content": reply.content})
        result.log.append({"role": "assistant", "model": model.id, "content": [b.model_dump() for b in reply.content],
                           "stop_reason": reply.stop_reason, "usage": reply.usage.model_dump(), "cost": spent})

        if reply.stop_reason == "end_turn" and not reminded:
            reminded = True
            answer = "Call submit_findings to record your decision. Use the verdict unclear if the evidence doesn't settle it."
        elif reply.stop_reason != "tool_use":
            result.stopped = f"no usable reply ({reply.stop_reason})"  # its tool calls may be cut off, so none is run
            return result
        else:
            answer = []
            for call in (b for b in reply.content if b.type == "tool_use"):
                if call.name == "submit_findings":
                    findings = copy.deepcopy(call.input["findings"])  # the checks add to it; the message must stay as sent
                    problems = form_problems(case, findings)
                    bad = {f["number"]: found for f in findings if (found := evidence_problems(con, case, f))}
                    # After one correction, a number that still has bad evidence doesn't hold back the others in the case
                    if not problems and (not bad or corrected and len(bad) < len(findings)):
                        result.answers = decide(con, case, findings, bad)
                        return result
                    problems += [f"{number}: {p}" for number, found in bad.items() for p in found]
                    if corrected:
                        result.stopped = "its evidence didn't hold up: " + "; ".join(problems)
                        return result
                    corrected = True
                    said, error = "Not recorded. Fix this and submit again, or use unclear:\n- " + "\n- ".join(problems), True
                else:
                    said, error = use_tool(con, case, call.name, call.input)
                answer.append({"type": "tool_result", "tool_use_id": call.id, "content": said, "is_error": error})
            answer.append({"type": "text", "text": f"Replies left: {model.max_calls - result.calls}."})
        messages.append({"role": "user", "content": answer})
        result.log.append(messages[-1])
        size += len(json.dumps(messages[-1]))


def save(result: Result, folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(result.__dict__, indent=1, default=str))


@dataclass
class Job:
    name: str  # for the saved file; never sent
    con: object
    case: str
    numbers: list[dict]
    rules: list[tuple]  # what the simple rules say about each number; never sent


def dollars(job: Job) -> float:
    """The size of a case: the largest number in it, now or a quarter ago."""
    if any(n["drug"] is None for n in job.numbers):
        return float("inf")
    return max(job.con.cursor().execute("select coalesce(max(spend), 0) from drug_quarters where state = 'IL' and drug = ? and quarter in (?, ?)",
                                        [n["drug"], n["quarter"], packet.shift(n["quarter"], -1)]).fetchone()[0] for n in job.numbers)


def disputed(job: Job, result: Result) -> list[int]:
    """Which answers held up in code but name another cause than the simple rules. Doubtful ones go to a person anyway."""
    return [i for i, (x, rule) in enumerate(zip(result.answers, job.rules)) if x["to_person"] is None and rules.disagree(rule, x["verdict"], x["cause"])]


def to_person(answer: dict, why: str) -> dict:
    return answer | {"verdict": "unclear", "cause": "no_explanation", "to_person": why}


def settle(job: Job, first: Result, second: Result) -> Result:
    """Put the second look in place of the first one. Its costs and calls are added.

    The numbers in a case can explain each other, so it replaces every answer that held up, not only the disputed one.
    Doubtful ones stay with a person.
    """
    out = Result(job.case, list(first.answers), None, second.try_again, first.cost + second.cost, first.calls + second.calls)
    if not second.answers:
        for i in disputed(job, first):
            out.answers[i] = to_person(first.answers[i], f"the second look gave no answer: {second.stopped}") | {"moved_up": True}
        return out
    for i, (mine, (rule, _)) in enumerate(zip(first.answers, job.rules)):
        if mine["to_person"] is not None:
            continue
        answer = second.answers[i] | {"model": settings.SECOND.id, "moved_up": True, "first_verdict": mine["verdict"], "first_cause": mine["cause"]}
        if answer["verdict"] == "approve" and "approve" not in (mine["verdict"], rule):
            answer = to_person(answer, "only the second look would approve it")
        out.answers[i] = answer
    return out


def review(client, jobs: list[Job], budget: Budget, notices: bool, folder: Path, done) -> str | None:
    """Run many cases side by side and call done(job, result) when each is settled. Returns the error that stopped the run, if any.

    The first model reads every case. Only then does code pick the largest disputed ones for a second look.
    """
    lock, waiting = threading.Lock(), []

    def look(job: Job, model: settings.Model, name: str) -> Result | None:
        if budget.limit == 0:
            return None  # the run was stopped: leave the case out instead of recording an answer it never gave
        result = investigate(client, job.con, job.case, job.numbers, budget, notices, model)
        save(result, folder, name)
        return result

    def first(job: Job) -> None:
        if (result := look(job, settings.FIRST, job.name)) is None:
            return
        result.answers = [x | {"model": settings.FIRST.id, "moved_up": False} for x in result.answers]
        with lock:
            waiting.append((job, result)) if disputed(job, result) else done(job, result)

    def second(pair) -> None:
        job, result = pair
        if (again := look(job, settings.SECOND, f"{job.name}-second")) is not None:
            with lock:
                done(job, settle(job, result, again))

    def each(work, items) -> None:
        def guarded(item):
            try:
                work(item)
            except Exception:
                budget.stop()  # the cases still waiting must not go on spending
                raise
        with ThreadPoolExecutor(settings.PARALLEL) as pool:
            list(pool.map(guarded, items))

    try:
        each(first, jobs)
        waiting.sort(key=lambda pair: (-dollars(pair[0]), pair[0].name))
        for job, result in waiting[settings.MAX_SECOND:]:
            for i in disputed(job, result):
                result.answers[i] = to_person(result.answers[i], f"the simple rules name another cause, and only {settings.MAX_SECOND} cases get a second look")
            done(job, result)
        each(second, waiting[:settings.MAX_SECOND])
    except Exception as e:  # such as no key
        return f"{type(e).__name__}: {str(e)[:300]}"
    return None


# For a dry run only, from the first 8 cases: replies per case, and tokens per reply with thinking
CHARS_PER_TOKEN, REPLIES, REPLY_TOKENS = 2.4, 2, 1600


def estimate(jobs: list[Job], notices: bool) -> str:
    """Rough dollars for these cases. Each prompt is written to the cache once and read back on every reply."""
    def one(prompt: float, model: settings.Model) -> float:
        _, written, read, out = model.prices
        grown = REPLIES * REPLY_TOKENS
        return (prompt * written + (REPLIES - 1) * (prompt + grown) * read + grown * (written + out)) / 1e6

    shared = len(system(notices, settings.FIRST)) + len(json.dumps(tools(notices)))
    prompts = [(shared + len(packet.text(packet.build(j.con, j.case, j.numbers, notices)))) / CHARS_PER_TOKEN for j in jobs]
    again = sorted(prompts)[-settings.MAX_SECOND:]
    return (f"about ${sum(one(p, settings.FIRST) for p in prompts):.2f} on {settings.FIRST.id}, plus up to "
            f"${sum(one(p, settings.SECOND) for p in again):.2f} if {len(again)} cases get a second look on {settings.SECOND.id}. Nothing was sent.")
