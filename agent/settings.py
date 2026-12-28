"""Models and limits. Change them here; nothing else names a model."""

MODEL = "claude-haiku-5-5"
EFFORT = "medium"        # how much the model thinks: low, medium or high
MAX_TOKENS = 8000        # per reply, thinking included
MAX_CALLS = 8            # API calls per case
MAX_RESULT = 8000        # characters of one query result or notice
MAX_PROMPT = 90_000      # tokens; above 100,000 Haiku costs five times more
CASE_LIMIT = 0.05        # dollars per case
RUN_LIMIT = 1.00         # dollars per run, unless the command says otherwise
PARALLEL = 4             # cases at the same time

MIN_APPROVED = 0.90      # share of the quarter's spend that must be approved before the insight agent starts
TOP_CHANGES = 5          # largest yearly rises, and as many falls, that the insight agent gets the background of

HUMAN_OVER = 5_000_000   # a person approves any number above this, whatever the agent says

# Dollars per million tokens: new input, input written to the cache, input read from it, output.
# Checked 2026-12-28. Haiku has a higher price for prompts over 100,000 tokens; MAX_PROMPT avoids it.
PRICES = {"claude-haiku-5-5": (0.10, 0.125, 0.01, 0.50)}
