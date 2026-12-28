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

from . import packet, settings
from .causes import ALL_CAUSES, CAUSES, VERDICTS
from .checks import approval_problem, evidence_problems, form_problems, official
from .data import BadQuery


class Budget:
    """Money spent, shared by every case in a run. Each call first sets aside the most it could cost."""

    def __init__(self, limit: float):
        self.limit, self.spent, self.held, self._lock = limit, 0.0, 0.0, threading.Lock()

    def reserve(self, most: float) -> bool:
        with self._lock:
            if self.spent + self.held + most > self.limit:
                return False
            self.held += most
            return True

    def settle(self, most: float, spent: float) -> None:
        with self._lock:
            self.held -= most
            self.spent += spent

    def stop(self) -> None:
        with self._lock:
            self.limit = 0.0


def most(model: str) -> float:
    """The most one call can cost: the longest prompt allowed, all new, and the longest reply."""
    _, written, _, out = settings.PRICES[model]
    return (settings.MAX_PROMPT * written + settings.MAX_TOKENS * out) / 1e6


def cost(model: str, usage) -> float:
    new, written, read, out = settings.PRICES[model]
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
            "cost_per_prescription, price_vs_national, row_count, hidden_rows, spend_change_pct, prescriptions_change_pct, price_change_pct, enrollment); "
            "illinois_rows (drug, drug_code, payment_type, quarter, status, units, prescriptions, spend, price_per_unit, national_price, file_version); "
            "state_totals (state, payment_type, quarter, row_count, hidden_rows, prescriptions, spend); code_states (drug_code, quarter, states_reporting); "
            "drug_list (drug, listed_name, form, status, note, first_listed, last_listed). State is a code such as 'IL', quarter is text such as '2025-Q3', spend is in dollars.",
         "strict": True, "input_schema": record(sql=text(), why=text(description="The question this answers"))}]
    if notices:
        out += [
            {"name": "search_notices", "description": "Find official Illinois notices that contain the most of these words. Use a drug name or a topic, such as 'prior authorization'.",
             "strict": True, "input_schema": record(words={"type": "array", "items": text()})},
            {"name": "read_notice", "description": "Read one official notice.", "strict": True, "input_schema": record(doc_id=text())}]
    return out + [{"name": "submit_findings", "description": "Give your decision on every number. Call it once, when you are done.",
                   "strict": True, "input_schema": record(findings={"type": "array", "items": record(**finding)})}]


def system(notices: bool) -> str:
    causes = "\n\n".join(f"For **{v}**:\n" + "\n".join(f"- `{c}`: {t}" for c, t in group.items()) for v, group in CAUSES.items())
    about = ("If a policy might explain the change, `search_notices` and `read_notice` search official Illinois notices. A notice supports an "
             "explanation only if it names the drug or covers all drugs, and its date fits. It is never enough by itself: the figures must agree. " if notices else "")
    return Path(__file__).with_name("instructions.md").read_text().format(causes=causes, notices=about, calls=settings.MAX_CALLS)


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


def decide(con, case: packet.Case, findings: list[dict]) -> list[dict]:
    """Turn checked findings into final answers. Doubtful ones become unclear, which means a person."""
    out = []
    for n in case.numbers:
        f = next(x for x in findings if x["number"] == n.id)
        why = "the agent isn't sure" if f["verdict"] == "unclear" else None
        if f["verdict"] == "approve":
            why = approval_problem(con, n, f)
        out.append({"drug": n.drug, "quarter": n.quarter,
                    "verdict": "unclear" if why else f["verdict"], "cause": "no_explanation" if why else f["cause"], "to_person": why,
                    "agent_verdict": f["verdict"], "agent_cause": f["cause"], "explanation": f["explanation"], "other_drug": f["other_drug"],
                    "official": official(con, n, f), "notices": f.get("notices", []),
                    # A table of the agent's own has a title in its own words, so only the code's titles are kept
                    "evidence": [{"table": case.tables[e["table"]].title if e["table"].startswith("T") else "a query of the agent's own",
                                  **{k: e[k] for k in ("row", "column", "value", "shows", "sql")}} for e in f["evidence"] if "sql" in e]})
    return out


def investigate(client, con, case_id: str, numbers: list[dict], budget: Budget, notices: bool = True) -> Result:
    case = packet.build(con, case_id, numbers, notices)
    result = Result(case_id, [], None)
    messages = [{"role": "user", "content": packet.text(case)}]
    result.log.append(messages[0])
    reminded = corrected = False
    size, highest = 0, most(settings.MODEL)
    while True:
        if result.calls >= settings.MAX_CALLS:
            result.stopped = "no answer within the allowed replies"
        elif result.cost + highest > settings.CASE_LIMIT:
            result.stopped = "the case reached its spending limit"
        elif size > settings.MAX_PROMPT - 4 * settings.MAX_RESULT:  # room for a few more results
            result.stopped = "the case grew too long"
        elif not budget.reserve(highest):
            result.stopped, result.try_again = "the run reached its spending limit", True
        if result.stopped:
            return result
        spent = 0.0
        try:
            reply = client.messages.create(
                model=settings.MODEL, max_tokens=settings.MAX_TOKENS, output_config={"effort": settings.EFFORT},
                system=[{"type": "text", "text": system(notices), "cache_control": {"type": "ephemeral"}}],
                cache_control={"type": "ephemeral"}, tools=tools(notices), messages=messages)
            spent = cost(settings.MODEL, reply.usage)
        except (anthropic.RateLimitError, anthropic.APIConnectionError, anthropic.InternalServerError) as e:
            result.try_again = True
            result.stopped = f"the service was unavailable ({type(e).__name__})"  # after the library's own retries
            return result  # anything else, such as a bad key, stops the whole run
        finally:
            budget.settle(highest, spent)
        result.cost += spent
        result.calls += 1
        size = prompt_tokens(reply.usage) + reply.usage.output_tokens
        if reply.content:  # an empty reply can't be sent back
            messages.append({"role": "assistant", "content": reply.content})
        result.log.append({"role": "assistant", "content": [b.model_dump() for b in reply.content],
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
                    problems += [f"{f['number']}: {p}" for f in findings for p in evidence_problems(con, case, f)]
                    if not problems:
                        result.answers = decide(con, case, findings)
                        return result
                    if corrected:
                        result.stopped = "its evidence didn't hold up: " + "; ".join(problems)
                        return result
                    corrected = True
                    said, error = "Not recorded. Fix this and submit again, or use unclear:\n- " + "\n- ".join(problems), True
                else:
                    said, error = use_tool(con, case, call.name, call.input)
                answer.append({"type": "tool_result", "tool_use_id": call.id, "content": said, "is_error": error})
            answer.append({"type": "text", "text": f"Replies left: {settings.MAX_CALLS - result.calls}."})
        messages.append({"role": "user", "content": answer})
        result.log.append(messages[-1])


def save(result: Result, folder: Path, name: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.json").write_text(json.dumps(result.__dict__, indent=1, default=str))


@dataclass
class Job:
    name: str  # for the saved file; never sent
    con: object
    case: str
    numbers: list[dict]


def review(client, jobs: list[Job], budget: Budget, notices: bool, folder: Path, done) -> str | None:
    """Run many cases side by side and call done(job, result) after each. Returns the error that stopped the run, if any."""
    lock = threading.Lock()

    def one(job: Job) -> None:
        if budget.limit == 0:
            return  # the run was stopped: leave the case out instead of recording an answer it never gave
        try:
            result = investigate(client, job.con, job.case, job.numbers, budget, notices)
            save(result, folder, job.name)
            with lock:
                done(job, result)
        except Exception:
            budget.stop()  # the cases still waiting must not go on spending
            raise

    try:
        with ThreadPoolExecutor(settings.PARALLEL) as pool:
            list(pool.map(one, jobs))
    except Exception as e:  # such as no key
        return f"{type(e).__name__}: {str(e)[:300]}"
    return None


# For a dry run only: digits make short tokens. Replies per case, and tokens per reply with thinking
CHARS_PER_TOKEN, REPLIES, REPLY_TOKENS = 2.5, 4, 1500


def estimate(jobs: list[Job], notices: bool) -> float:
    """Rough dollars for these cases. Each prompt is written to the cache once and read back on every reply."""
    _, written, read, out = settings.PRICES[settings.MODEL]
    shared, grown, total = len(system(notices)) + len(json.dumps(tools(notices))), REPLIES * REPLY_TOKENS, 0.0
    for job in jobs:
        prompt = (shared + len(packet.text(packet.build(job.con, job.case, job.numbers, notices)))) / CHARS_PER_TOKEN
        total += (prompt * written + (REPLIES - 1) * (prompt + grown) * read + grown * (written + out)) / 1e6
    return total
