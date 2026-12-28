from __future__ import annotations

import atexit
import contextlib
import logging
import os

os.environ.setdefault("OTEL_SPAN_ATTRIBUTE_COUNT_LIMIT", "1024")

import threading
import time
import urllib.error
import urllib.request
from collections import deque
from contextvars import ContextVar
from typing import Any, Iterator

from opentelemetry import trace as trace_api
from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan, SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor, SpanExporter, SpanExportResult

from .models import TraceSpanSummary


_REVIEW_OWNER: ContextVar[str | None] = ContextVar("veripr_review_owner", default=None)


class _ReviewOwnerProcessor(SpanProcessor):
    """Tag native OTLP spans, including instrumented SDK calls nested in a review."""

    def on_start(self, span, parent_context=None) -> None:
        owner = _REVIEW_OWNER.get()
        if owner:
            span.set_attribute("owner_id", owner)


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
_TRAJECTDB_EXPORTER: "_TrajectDBOTLPSpanExporter | None" = None


def _trajectdb_base_url() -> str:
    explicit_otlp = (os.getenv("TRAJECTDB_OTLP_ENDPOINT") or "").strip()
    if explicit_otlp:
        if explicit_otlp.endswith("/v1/traces"):
            return explicit_otlp[: -len("/v1/traces")].rstrip("/")
        return explicit_otlp.rstrip("/")
    return (os.getenv("TRAJECTDB_URL") or "http://127.0.0.1:4318").strip().rstrip("/")


class _TrajectDBOTLPSpanExporter(SpanExporter):
    """Non-blocking OTLP HTTP/protobuf exporter targeting TrajectDB /v1/traces when online."""

    def __init__(self, *, cooldown_secs: float = 15.0) -> None:
        self._lock = threading.Lock()
        self._cooldown_secs = cooldown_secs
        self._cached_ok: bool | None = None
        self._checked_at: float = 0.0
        self._cached_endpoint: str = ""
        self._inner: OTLPSpanExporter | None = None
        self.exported_batches: int = 0
        self.last_error: str = ""

    def invalidate(self) -> None:
        with self._lock:
            self._cached_ok = None
            self._checked_at = 0.0
            self._cached_endpoint = ""
            self._inner = None

    @staticmethod
    def _probe_health(base_url: str, timeout: float = 0.25) -> tuple[bool, str]:
        req = urllib.request.Request(f"{base_url}/health", method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if 200 <= int(resp.status) < 300:
                    return True, ""
                return False, f"HTTP {resp.status}"
        except Exception as exc:
            return False, f"{type(exc).__name__}: {exc}"

    def is_active(self, *, force_probe: bool = False) -> tuple[bool, str, str]:
        if (os.getenv("TRAJECTDB_OTLP_ENABLED") or "1").strip().lower() in {"0", "false", "no", "off"}:
            return False, "", "TRAJECTDB_OTLP_ENABLED disabled"
        base_url = _trajectdb_base_url()
        endpoint = (os.getenv("TRAJECTDB_OTLP_ENDPOINT") or f"{base_url}/v1/traces").strip()
        now = time.monotonic()
        with self._lock:
            if (
                not force_probe
                and self._cached_ok is not None
                and self._cached_endpoint == endpoint
                and (now - self._checked_at) < self._cooldown_secs
            ):
                return self._cached_ok, endpoint, self.last_error

        ok, err = self._probe_health(base_url)
        with self._lock:
            self._cached_ok = ok
            self._checked_at = now
            self._cached_endpoint = endpoint
            self.last_error = err
            if ok and (self._inner is None or getattr(self._inner, "_endpoint", "") != endpoint):
                headers: dict[str, str] = {}
                api_key = (os.getenv("TRAJECTDB_API_KEY") or "").strip()
                if api_key:
                    headers["Authorization"] = f"Bearer {api_key}"
                self._inner = OTLPSpanExporter(endpoint=endpoint, headers=headers or None, timeout=2.0)
            return ok, endpoint, err

    def export(self, spans: Any) -> SpanExportResult:
        ok, _, _ = self.is_active()
        if not ok:
            return SpanExportResult.SUCCESS
        with self._lock:
            inner = self._inner
        if inner is None:
            return SpanExportResult.SUCCESS
        try:
            res = inner.export(spans)
            if res == SpanExportResult.SUCCESS:
                with self._lock:
                    self.exported_batches += 1
                    self.last_error = ""
            else:
                with self._lock:
                    self._cached_ok = False
                    self._checked_at = time.monotonic()
                    self.last_error = f"OTLP export returned {res}"
            return res
        except Exception as exc:
            with self._lock:
                self._cached_ok = False
                self._checked_at = time.monotonic()
                self.last_error = f"{type(exc).__name__}: {exc}"
            return SpanExportResult.FAILURE

    def shutdown(self) -> None:
        with self._lock:
            inner = self._inner
            self._inner = None
        if inner is not None:
            try:
                inner.shutdown()
            except Exception:
                pass


def refresh_trajectdb_exporter() -> dict[str, Any]:
    """Re-probe TrajectDB OTLP endpoint immediately (e.g., after starting trajectdb serve)."""
    if _TRAJECTDB_EXPORTER is None:
        return init_telemetry()
    _TRAJECTDB_EXPORTER.invalidate()
    ok, endpoint, err = _TRAJECTDB_EXPORTER.is_active(force_probe=True)
    return {
        "trajectdb_otlp_enabled": ok,
        "trajectdb_otlp_endpoint": endpoint,
        "trajectdb_otlp_error": err,
    }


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
    """Initialize Future AGI OpenTelemetry tracing + TrajectDB OTLP + traceai-openai + local recorder."""
    global _TRACER_PROVIDER, _FI_REGISTERED, _INSTRUMENTED_OPENAI, _ATEXIT_REGISTERED, _TRAJECTDB_EXPORTER
    logging.getLogger("opentelemetry.attributes").setLevel(logging.ERROR)
    logging.getLogger("opentelemetry.exporter.otlp").setLevel(logging.ERROR)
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
            provider.add_span_processor(_ReviewOwnerProcessor())
            provider.add_span_processor(SimpleSpanProcessor(_RECORDER))
            _TRAJECTDB_EXPORTER = _TrajectDBOTLPSpanExporter()
            provider.add_span_processor(SimpleSpanProcessor(_TRAJECTDB_EXPORTER))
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

        tdb_ok, tdb_endpoint, tdb_err = (
            _TRAJECTDB_EXPORTER.is_active() if _TRAJECTDB_EXPORTER is not None else (False, "", "not initialized")
        )
        return {
            "project_name": proj,
            "future_agi_remote_export": _FI_REGISTERED,
            "openai_instrumented": _INSTRUMENTED_OPENAI,
            "trajectdb_otlp_enabled": tdb_ok,
            "trajectdb_otlp_endpoint": tdb_endpoint,
            "trajectdb_otlp_exported_batches": _TRAJECTDB_EXPORTER.exported_batches if _TRAJECTDB_EXPORTER else 0,
            "trajectdb_otlp_error": tdb_err,
            "recorded_span_count": len(_RECORDER._spans),
        }


def get_tracer(name: str = "veripr"):
    init_telemetry()
    return trace_api.get_tracer(name)


def get_recorder() -> InMemorySpanRecorder:
    return _RECORDER


@contextlib.contextmanager
def trace_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[Any]:
    tracer = get_tracer("veripr")
    owner = (attributes or {}).get("veripr.owner_id")
    token = _REVIEW_OWNER.set(owner) if owner else None
    try:
        with tracer.start_as_current_span(name) as span:
            for k, v in (attributes or {}).items():
                if v is not None:
                    span.set_attribute(k, v if isinstance(v, (str, int, float, bool)) else str(v))
            yield span
    finally:
        if token is not None:
            _REVIEW_OWNER.reset(token)


def current_trace_id() -> str:
    ctx = trace_api.get_current_span().get_span_context()
    if not ctx or not ctx.is_valid:
        return ""
    return f"{ctx.trace_id:032x}"
