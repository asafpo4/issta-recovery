"""python -m app.evals: runs the eval scenarios offline (see runner.py)."""

import logging
import sys

from app.evals.runner import main

# The service logs a warning each time the guardrail falls back. The scenarios make it happen on purpose, and the
# table already says it, so the command line shows no log lines. Only this process: tests are not affected.
logging.getLogger("app").setLevel(logging.ERROR)
sys.exit(main())
