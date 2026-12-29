"""Models and limits. Change them here; nothing else names a model."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Model:
    id: str
    effort: str        # how much it thinks: low, medium or high
    max_calls: int     # replies per case
    case_limit: float  # dollars per case
    prices: tuple      # dollars per million tokens: new input, input written to the cache, input read from it, output
    max_tokens: int = 8000  # per reply, thinking included


# Prices checked 2026-12-28. Haiku costs five times more for prompts over 100,000 tokens; MAX_PROMPT avoids that.
FIRST = Model("claude-haiku-5-5", "medium", 8, 0.05, (0.10, 0.125, 0.01, 0.50))    # reads every case
SECOND = Model("claude-sonnet-5-6", "medium", 4, 0.25, (2.00, 2.50, 0.10, 10.00))  # a second look at a few
# Writes the stories: one call and at most two corrections. It weighs every table at once: a first reply is about 15,000 tokens
WRITER = Model("claude-haiku-5-5", "medium", 3, 0.05, (0.10, 0.125, 0.01, 0.50), 32_000)

# Looks up one drug on the web, before the stories are written
RESEARCHER = Model("claude-haiku-5-5", "medium", 8, 0.06, (0.10, 0.125, 0.01, 0.50), 6_000)
RESEARCH_LIMIT = 0.30    # dollars for all the drugs together. One takes about 2.6 cents, most of it for its two searches
STORIES_LIMIT = 0.40     # dollars for one set of stories with its research
# For the comparison in evaluation/compare.py only: writes the stories in Haiku's place
OTHER_WRITER = Model("claude-sonnet-5-6", "medium", 3, 0.72, (2.00, 2.50, 0.10, 10.00), 24_000)

MAX_SECOND = 5           # cases per run that get a second look. The other disputed ones go to a person
RUN_LIMIT = 1.00         # dollars per run for both models, unless the command says otherwise
MAX_RESULT = 8000        # characters of one query result or notice
MAX_PROMPT = 90_000      # tokens
PARALLEL = 4             # cases at the same time

MIN_APPROVED = 0.90      # share of the quarter's spend that must be approved before the insight agent starts
TOP_CHANGES = 5          # largest yearly rises, and as many falls, that the insight agent gets the background of

HUMAN_OVER = 5_000_000   # a person approves any number above this, whatever the agent says
