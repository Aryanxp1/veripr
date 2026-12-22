from __future__ import annotations

import atexit
import contextlib
import logging
import os

os.environ.setdefault("OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT", "1024")

import threading
from collections import deque
from typing import Any, Iterator

from opentelemetry import trace as trace_api
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from .models import TraceSpanSummary


class InMemorySpanRecorder(SpanExporter):
    """Captures finished OpenTelemetry spans in memory for UI waterfalls and run artifacts."""

    def __init__(self, max_spans: int = 2000) -> None:
        self._lock = threading.Lock()
        self._spans: deque[TraceSpanSummary] = deque(maxlen=max_spans)

    def export(self, spans: Any) -> SpanExportResult:
        with self._lock:
            for sp in spans:
                self._spans.append(self._to_summary(sp))
        return SpanExportResult.SUCCESS

    def shutdown(self) -> None:
        return None

    @staticmethod
    def _to_summary(span: ReadableSpan) -> TraceSpanSummary:
        ctx = span.get_span_context()
        parent_id = f"{span.parent.span_id:016x}" if span.parent else None
        start_ns = int(span.start_time or 0)
        end_ns = int(span.end_time or start_ns)
        attrs: dict[str, Any] = {}
        if span.attributes:
            for k, v in span.attributes.items():
                attrs[str(k)] = v if isinstance(v, (str, int, float, bool)) else str(v)
        status_name = span.status.status_code.name if span.status else "UNSET"
        return TraceSpanSummary(
            trace_id=f"{ctx.trace_id:032x}",
            span_id=f"{ctx.span_id:016x}",
            parent_span_id=parent_id,
            name=span.name,
            start_ns=start_ns,
            end_ns=end_ns,
            duration_ms=round(max(0, end_ns - start_ns) / 1_000_000.0, 3),
            status=status_name,
            attributes=attrs,
        )

    def spans_for_trace(self, trace_id: str) -> list[TraceSpanSummary]:
        if not trace_id:
            return []
        with self._lock:
            return [s for s in self._spans if s.trace_id == trace_id]


_INIT_LOCK = threading.Lock()
_RECORDER = InMemorySpanRecorder()
_TRACER_PROVIDER: TracerProvider | None = None
_FI_REGISTERED = False
_INSTRUMENTED_OPENAI = False
_ATEXIT_REGISTERED = False


def flush_telemetry(timeout_millis: int = 5000) -> None:
    """Force-flush buffered OpenTelemetry spans (critical before short-lived CLI commands exit)."""
    provider = _TRACER_PROVIDER
    if provider is not None and hasattr(provider, "force_flush"):
        try:
            provider.force_flush(timeout_millis=timeout_millis)
        except Exception:
            pass


def shutdown_telemetry() -> None:
    """Flush and shut down the active TracerProvider on process exit."""
    provider = _TRACER_PROVIDER
    if provider is not None and hasattr(provider, "shutdown"):
        try:
            provider.shutdown()
        except Exception:
            pass


def init_telemetry(project_name: str | None = None) -> dict[str, Any]:
    """Initialize Future AGI OpenTelemetry tracing + traceai-openai + local span recorder."""
    global _TRACER_PROVIDER, _FI_REGISTERED, _INSTRUMENTED_OPENAI, _ATEXIT_REGISTERED
    logging.getLogger("opentelemetry.attributes").setLevel(logging.ERROR)
    with _INIT_LOCK:
        proj = project_name or os.getenv("FI_PROJECT_NAME") or "veripr-hackathon"
        has_fi_keys = bool(os.getenv("FI_API_KEY") and os.getenv("FI_SECRET_KEY"))

        if _TRACER_PROVIDER is None:
            if has_fi_keys:
                from fi_instrumentation import register
                from fi_instrumentation.fi_types import ProjectType

                provider = register(
                    project_name=proj,
                    project_type=ProjectType.OBSERVE,
                    set_global_tracer_provider=True,
                    verbose=False,
                )
                _FI_REGISTERED = True
            else:
                provider = TracerProvider(resource=Resource.create({"service.name": proj}))
                trace_api.set_tracer_provider(provider)
            provider.add_span_processor(SimpleSpanProcessor(_RECORDER))
            _TRACER_PROVIDER = provider
            if not _ATEXIT_REGISTERED:
                atexit.register(shutdown_telemetry)
                _ATEXIT_REGISTERED = True

        if not _INSTRUMENTED_OPENAI:
            try:
                from traceai_openai import OpenAIInstrumentor

                OpenAIInstrumentor().instrument(tracer_provider=_TRACER_PROVIDER)
                _INSTRUMENTED_OPENAI = True
            except Exception:
                _INSTRUMENTED_OPENAI = False

        return {
            "project_name": proj,
            "future_agi_remote_export": _FI_REGISTERED,
            "openai_instrumented": _INSTRUMENTED_OPENAI,
        }


def get_tracer(name: str = "veripr"):
    init_telemetry()
    return trace_api.get_tracer(name)


def get_recorder() -> InMemorySpanRecorder:
    return _RECORDER


@contextlib.contextmanager
def trace_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    tracer = get_tracer("veripr")
    with tracer.start_as_current_span(name) as span:
        if attributes:
            for k, v in attributes.items():
                if v is not None:
                    span.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else str(v))
        yield span


def current_trace_id() -> str:
    ctx = trace_api.get_current_span().get_span_context()
    if not ctx or not ctx.is_valid:
        return ""
    return f"{ctx.trace_id:032x}"
