"""What the Langfuse trace of two scenarios carries (18.8a): a fallback reason (A12) and a guardrail code (E9).

The traces are made by the real Langfuse client on an in-memory exporter, as in test_evals_langfuse_scores.py.
"""

from app.evals.langfuse_scores import GUARD_CODES, REASONS, send_results
from app.evals.runner import run_scenario
from app.evals.scenarios import scenario_by_name
from app.explain_guardrail import RULES
from tests.test_evals_langfuse_scores import RUN, client, roots  # noqa: F401  (client is a fixture)
from tests.tracing_helpers import output_of


def sent_output(client, name: str) -> dict:
    send_results(client, [run_scenario(scenario_by_name(name))], "offline", run_id=RUN)
    (root,) = roots(client)
    return output_of(root)


def test_the_trace_of_a12_carries_the_reason_llm_error_timeout(client):
    output = sent_output(client, "A12")
    assert output == {"source": "fallback", "reason": "llm_error:timeout", "attempts": 1}
    assert output["reason"] in REASONS


def test_the_trace_of_e9_carries_a_guardrail_code_of_the_allowed_vocabulary(client):
    output = sent_output(client, "E9")
    assert output == {"from_model": 1, "first_try": 0, "first_code": "digit", "problems": 0}
    assert output["first_code"] in GUARD_CODES
    assert output["first_code"] in {code for code, _ in RULES}  # a code of the real guardrail, not an invented word


def test_the_trace_of_e10_carries_the_first_guardrail_code_and_the_template(client):
    output = sent_output(client, "E10")
    assert output == {"from_model": 0, "first_try": 0, "first_code": "commitment_word", "problems": 0}
    assert output["first_code"] in GUARD_CODES
