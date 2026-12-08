# week1/python/observability.py
"""Tracing with OpenTelemetry, exported to Langfuse (Week 3, Build 6).

One trace per triage: agent span -> LLM call spans -> tool spans, all sharing one trace_id,
using the OpenTelemetry GenAI semantic conventions (gen_ai.* attributes).

Off by default. Turn it on with environment variables:
  LANGFUSE_PUBLIC_KEY / LANGFUSE_SECRET_KEY   -> export to Langfuse Cloud (LANGFUSE_HOST, default EU)
  OTEL_CONSOLE=1                              -> print spans to the terminal (no account needed)
  TRACE_CONTENT=1                             -> also record tool arguments/results and prompts
                                                 (off by default: privacy, don't log customer data blindly)
If the opentelemetry packages are not installed, every function here quietly does nothing.
"""
import atexit
import base64
import json
import os
from contextlib import contextmanager

try:
    from opentelemetry import context as otel_context
    from opentelemetry import trace
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter, SimpleSpanProcessor
    _OTEL_INSTALLED = True
except ImportError:  # Week 1 venv without tracing packages: tracing is simply off
    _OTEL_INSTALLED = False

_tracer = None
_enabled = False


def init_tracing(service_name: str = "shipment-triage") -> bool:
    """Set up the exporter once. Returns True if traces will be sent somewhere."""
    global _tracer, _enabled
    if _tracer is not None or not _OTEL_INSTALLED:
        return _enabled

    provider = TracerProvider(resource=Resource.create({"service.name": service_name}))
    public_key, secret_key = os.getenv("LANGFUSE_PUBLIC_KEY"), os.getenv("LANGFUSE_SECRET_KEY")

    if public_key and secret_key:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
        host = os.getenv("LANGFUSE_HOST", "https://cloud.langfuse.com").rstrip("/")
        auth = base64.b64encode(f"{public_key}:{secret_key}".encode()).decode()
        exporter = OTLPSpanExporter(
            endpoint=f"{host}/api/public/otel/v1/traces",
            headers={"Authorization": f"Basic {auth}", "x-langfuse-ingestion-version": "4"},
        )
        provider.add_span_processor(BatchSpanProcessor(exporter))
        _enabled = True
    if os.getenv("OTEL_CONSOLE") == "1":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
        _enabled = True

    if _enabled:
        trace.set_tracer_provider(provider)
        atexit.register(provider.shutdown)          # flush spans before a CLI script exits
    _tracer = trace.get_tracer("shipment-triage")
    return _enabled


def capture_content() -> bool:
    return os.getenv("TRACE_CONTENT") == "1"


def _clean(value):
    """Span attributes must be str/int/float/bool."""
    if isinstance(value, (str, int, float, bool)):
        return value
    return json.dumps(value, default=str)[:4000]


@contextmanager
def span(name: str, **attributes):
    """`with span("execute_tool get_shipment_history", **{"gen_ai.tool.name": ...}) as s:`"""
    init_tracing()
    if not _enabled:
        yield None
        return
    with _tracer.start_as_current_span(name) as s:
        for key, value in attributes.items():
            if value is not None:
                s.set_attribute(key, _clean(value))
        yield s


def set_attributes(s, **attributes):
    if s is None:
        return
    for key, value in attributes.items():
        if value is not None:
            s.set_attribute(key, _clean(value))


def current_trace_id() -> str | None:
    if not (_OTEL_INSTALLED and _enabled):
        return None
    ctx = trace.get_current_span().get_span_context()
    return format(ctx.trace_id, "032x") if ctx.is_valid else None


def attach_context():
    """Capture the current trace context so worker threads (parallel tools) join the same trace."""
    if not (_OTEL_INSTALLED and _enabled):
        return None
    return otel_context.get_current()


@contextmanager
def use_context(ctx):
    if ctx is None:
        yield
        return
    token = otel_context.attach(ctx)
    try:
        yield
    finally:
        otel_context.detach(token)
