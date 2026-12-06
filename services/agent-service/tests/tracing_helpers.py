"""Helpers for the tracing tests (step 6.5). No network: spans go to an in-memory exporter.

Isolation between tests (nothing may leak from one test to the next):
  - every client gets its OWN TracerProvider, so nothing depends on or changes the global OpenTelemetry provider;
  - every client gets a NEW public key (Langfuse keeps one instance per key and never forgets it after
    shutdown, so a reused key would give back a dead client);
  - the `traced` fixture shuts the client down after the test.
"""

import json
import uuid
from dataclasses import dataclass

import pytest
from langfuse import Langfuse
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.tracing import LangfuseTracer

SECRET_KEY = "sk-lf-test-secret-key-never-sent-0123456789"


@dataclass
class Traced:
    client: Langfuse
    tracer: LangfuseTracer
    exporter: InMemorySpanExporter
    public_key: str

    def spans(self):
        # The processor exports in batches: flush first, then read what reached the exporter.
        self.client.flush()
        return list(self.exporter.get_finished_spans())

    def named(self, name):
        found = [s for s in self.spans() if s.name == name]
        assert len(found) == 1, f"expected one span named {name}, found {len(found)}"
        return found[0]


def make_traced(environment="test", exporter=None) -> Traced:
    exporter = exporter or InMemorySpanExporter()
    public_key = f"pk-lf-test-{uuid.uuid4().hex}"
    client = Langfuse(
        public_key=public_key,
        secret_key=SECRET_KEY,
        base_url="http://127.0.0.1:9",  # nothing is sent: the exporter is in memory (and port 9 is closed)
        environment=environment,
        tracer_provider=TracerProvider(),
        span_exporter=exporter,
    )
    return Traced(client=client, tracer=LangfuseTracer(client), exporter=exporter, public_key=public_key)


@pytest.fixture
def traced():
    value = make_traced()
    yield value
    value.client.shutdown()


def attr(span, key):
    """One span attribute, with JSON text decoded (input, output and metadata are stored as JSON text)."""
    value = span.attributes.get(key)
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def input_of(span):
    return attr(span, "langfuse.observation.input")


def output_of(span):
    return attr(span, "langfuse.observation.output")


def everything_exported(spans) -> str:
    """Every exported text of the spans in one string: names, attributes, events, status and resource."""
    parts = []
    for span in spans:
        parts.append(span.name)
        parts.append(json.dumps(dict(span.attributes), default=str))
        parts.append(str(span.status.status_code) + " " + str(span.status.description))
        for event in span.events:
            parts.append(event.name + " " + json.dumps(dict(event.attributes or {}), default=str))
        parts.append(json.dumps(dict(span.resource.attributes), default=str))
        parts.append(json.dumps(dict(span.instrumentation_scope.attributes or {}), default=str))
    return "\n".join(parts)
