"""Langfuse for the retry: two generations under choose, and the number of attempts on the choose span."""

from app.llm import FakeLlm
from test_tracing_graph import GOOD_ANSWER, output_of, run_job
from tracing_helpers import traced  # noqa: F401  (fixture)


def test_both_calls_are_generations_and_choose_records_two_attempts(settings, traced):  # noqa: F811
    run_job(settings, traced.tracer, FakeLlm(["not json", GOOD_ANSWER]))

    choose = traced.named("choose")
    generations = [s for s in traced.spans() if s.name == "allocation-model"]
    assert len(generations) == 2
    assert all(s.parent.span_id == choose.context.span_id for s in generations)
    assert output_of(choose)["attempts"] == 2
    assert output_of(choose)["source"] == "model"
