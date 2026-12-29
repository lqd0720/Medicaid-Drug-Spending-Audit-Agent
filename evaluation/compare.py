"""Three versions of the stories, side by side, without saying which is which: python -m evaluation.compare [--reveal]

Haiku, Haiku with facts from the web, and Sonnet get the same handoff, instructions, checks and one correction.
Each runs once, and its first result counts. The page names them A, B and C in random order. Which is which is
in key.json, for after you have chosen. This calls a paid service. Nothing goes on the report page.
"""
import argparse
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from html import escape
from pathlib import Path

import anthropic

from agent import handoff, insight, settings, web
from agent.figures import NoFigure, name
from agent.investigate import Budget
from pipeline.config import ROOT

FOLDER, WEB = ROOT / "data" / "comparison", "Haiku with web search"
RESEARCH = 0.24  # dollars at most for looking things up, so that enough is left for Sonnet
ASK = ("Which version tells you something the charts don't?", "Which one has the causes you find most convincing?", "Which one would you keep on the report page?")


def refused(h: dict, dropped: list[dict]) -> list[dict]:
    """Stories code turned down after one correction. The report page would leave them out. Here they show what a version had to say, with the reason."""
    out = []
    for s in dropped:
        try:
            out.append(insight.card(h, s) | {"problems": s["problems"]})
        except (NoFigure, KeyError):  # a figure that doesn't exist can't be shown
            continue
    return out


def versions(client, h: dict, budget: Budget, folder: Path) -> dict[str, dict]:
    """What each version wrote. Sonnet goes last, with what is left: it needs room for one correction, as the others have."""
    folder.mkdir(parents=True, exist_ok=True)

    def keep(version: str, r: insight.Result, mine: dict, **more) -> dict:
        out = {"stories": [insight.card(mine, s) for s in r.stories], "dropped": r.dropped, "refused": refused(mine, r.dropped), "stopped": r.stopped, "calls": r.calls,
               "cost": r.cost + sum(x["cost"] for x in more.get("research", [])), "log": r.log, **more}
        (folder / f"log-{version.replace(' ', '-').lower()}.json").write_text(json.dumps(out, indent=1, default=str))  # at once: it was paid for
        return out

    def plain(version: str, model: settings.Model) -> dict:
        return keep(version, insight.write(client, h, budget, model), h)

    def searched() -> dict:
        looking = Budget(RESEARCH)
        if not budget.reserve(RESEARCH):
            return keep(WEB, insight.Result(stopped="the spending limit was reached"), h)
        try:
            facts, found = web.research(client, h, looking, folder / "pages")
        finally:
            budget.settle(RESEARCH, looking.spent)
        mine = h | {"web": facts}
        return keep(WEB, insight.write(client, mine, budget), mine, facts=facts, research=[x.__dict__ for x in found])

    with ThreadPoolExecutor(2) as pool:
        one, two = pool.submit(plain, "Haiku", settings.WRITER), pool.submit(searched)
        done = {"Haiku": one.result(), WEB: two.result()}
    return done | {"Sonnet": plain("Sonnet", settings.OTHER_WRITER)}


def card(s: dict) -> str:
    """One story. A refused one says why, first."""
    label = {"confirmed": "Confirmed cause", "likely": "Likely cause", "possible": "Possible cause"}[s["label"]]
    p = lambda said, kind="": f"<p{f' class={kind}' if kind else ''}>{escape(said)}</p>"
    figures = "".join(f"<tr><td>{escape(f['about'])}</td><td>{escape(f['what'])}</td><td>{escape(f['where'])}</td><td>{escape(f['when'] or '')}</td><td>{escape(f['text'])}</td></tr>" for f in s["figures"])
    sources = "".join(f"<li>[{i}] <a href=\"{escape(w['url'])}\" rel=\"noreferrer\">{escape(w['title'])}</a>, {escape(w['site'])}: “{escape(w['quote'])}”</li>" for i, w in enumerate(s["web"], 1))
    why_not = "<p class='quiet'><strong>Refused by code</strong>, so a report page would leave it out.</p>" if s.get("problems") else ""
    rules = f"<details><summary>Why code refused it</summary><ul>{''.join(f'<li>{escape(x)}</li>' for x in s['problems'])}</ul></details>" if s.get("problems") else ""
    return (f"<article class='card story'><h3>{escape(s['title'])}</h3>{why_not}{p(s['what_changed'])}<div class='cause {s['label']}'><h4>{label}</h4>{p(s['why'])}</div>"
            f"<h4>Other states</h4>{p(s['comparison'])}<h4>Next</h4>{p(s['next_step'])}"
            + (f"<h4>From the web</h4><ul>{sources}</ul>" if sources else "")
            + f"<details><summary>Figures</summary><div class='scroll'><table><tbody>{figures}</tbody></table></div></details>{rules}</article>")


def page(h: dict, lettered: dict[str, dict]) -> str:
    css = (ROOT / "report" / "page.css").read_text()
    parts = "".join(f"<section><h2>Version {x}</h2><div class='stories'>{''.join(map(card, v['stories'] + v['refused'])) or '<p>No story passed the checks.</p>'}</div></section>" for x, v in lettered.items())
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'"><title>Which stories are best?</title><style>{css}</style></head><body><main>
<h1>Which stories are best?</h1><p class="lead">Three versions about the same numbers, {name(h['quarter'])} in Illinois, in random order. Code filled in every figure. Code also refuses a story that breaks one of its rules, such as leaving a period out of a sentence. Those are marked, because they still show what a version found. Read them, then answer:</p>
<ol>{''.join(f'<li>{q}</li>' for q in ASK)}</ol>{parts}</main></body></html>"""


def run(data_dir: Path, limit: float, folder: Path) -> int:
    h = handoff.build(data_dir / "audit.duckdb")
    budget = Budget(limit)
    done = versions(anthropic.Anthropic(max_retries=4), h, budget, folder)
    order = random.SystemRandom().sample(list(done), len(done))
    lettered = {x: done[k] for x, k in zip("ABC", order)}
    (folder / "key.json").write_text(json.dumps({x: {"version": k, **{f: done[k][f] for f in ("cost", "calls", "stopped")}, "dropped": len(done[k]["dropped"])} for x, k in zip("ABC", order)}, indent=1))
    (folder / "handoff.txt").write_text(handoff.text(h))
    for x, v in lettered.items():
        (folder / f"{x}.json").write_text(json.dumps({k: v[k] for k in ("stories", "refused")}, indent=1))
    (folder / "read.html").write_text(page(h, lettered))
    for x, v in lettered.items():
        print(f"Version {x}: {len(v['stories'])} stories, {len(v['refused'])} refused")
    print(f"${budget.spent:.4f} in all\nRead {folder / 'read.html'}")
    return 0


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--data-dir", type=Path, default=ROOT / "data")
    p.add_argument("--limit", type=float, default=1.0, help="most to spend, in dollars")
    p.add_argument("--reveal", action="store_true", help="say which version of the last comparison is which, and what each cost. Free")
    a = p.parse_args()
    if a.reveal:
        last = max(x for x in FOLDER.iterdir() if (x / "key.json").exists())
        for x, k in json.loads((last / "key.json").read_text()).items():
            print(f"Version {x}: {k['version']}, ${k['cost']:.3f} in {k['calls']} calls, {k['dropped']} stories dropped" + (f". Stopped: {k['stopped']}" if k["stopped"] else ""))
        return 0
    try:
        return run(a.data_dir, a.limit, FOLDER / f"{datetime.now():%Y-%m-%d_%H%M%S}")
    except handoff.NotReady as e:
        print(f"NOT READY: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
