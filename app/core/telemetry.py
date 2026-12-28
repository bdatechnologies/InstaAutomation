"""Traces, metrics, errors and warnings for OpenObserve. Off unless OTEL_EXPORTER_OTLP_ENDPOINT
is set; the other settings are the standard OTEL_* ones. Chats, tokens and searches never leave."""

import functools
import logging
import os
import re
import traceback
from collections.abc import Awaitable, Callable
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit

from arq import func
from fastapi import FastAPI
from opentelemetry import context, trace
from opentelemetry.context import Context
from opentelemetry.logs import SeverityNumber, get_logger

ENABLED = bool(os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"))
# Longer log values are an outside service's whole answer, which can quote a chat.
MAX_LOG_VALUE = 80

# Uvicorn logs a crashed request after its span has closed.
_request: ContextVar[Context | None] = ContextVar("request", default=None)
_providers: list[Any] = []


def _safe(value: object) -> object:
    if isinstance(value, BaseException):
        return type(value).__name__
    if isinstance(value, str):
        return re.sub(r"\?\S*", "", value) if len(value) <= MAX_LOG_VALUE else "[left out]"
    return value


class _LogHandler(logging.Handler):
    """Sends a log line without exception messages: those can hold a chat or a query's values."""

    def emit(self, record: logging.LogRecord) -> None:
        from opentelemetry.instrumentation.log_utils import std_to_otel

        if record.name.startswith("opentelemetry"):
            return
        try:
            self._send(record, std_to_otel(record.levelno))
        except Exception:  # noqa: BLE001 - monitoring must never break the caller
            self.handleError(record)

    def _send(self, record: logging.LogRecord, severity: SeverityNumber) -> None:
        body = str(record.msg)
        if isinstance(record.args, tuple) and record.args:
            body %= tuple(_safe(arg) for arg in record.args)
        attributes: dict[str, str] = {}
        if record.exc_info and record.exc_info[0]:
            attributes["exception.type"] = record.exc_info[0].__name__
            attributes["exception.stacktrace"] = "".join(traceback.format_tb(record.exc_info[2]))
        in_span = trace.get_current_span().get_span_context().is_valid
        get_logger(record.name).emit(
            context=None if in_span else _request.get(),
            severity_number=severity,
            severity_text=record.levelname,
            body=body.split("\n")[0],  # asyncio puts the exception's message on the next line
            attributes=attributes,
        )


def start_telemetry(app: FastAPI | None = None) -> None:
    """Start sending from this process: the api passes its app, the worker nothing."""
    if not ENABLED:
        return
    from opentelemetry import logs, metrics
    from opentelemetry.exporter.otlp.proto.http.log_exporter import OTLPLogExporter
    from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
    from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor
    from opentelemetry.sdk.logs import LoggerProvider
    from opentelemetry.sdk.logs.export import BatchLogRecordProcessor
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
    from opentelemetry.sdk.trace import Span, SpanLimits, SpanProcessor, TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    from app.core.database import engine

    class PrivateUrls(SpanProcessor):
        """Links, searches and outside calls carry tokens: keep the route or the host only."""

        def _on_ending(self, span: Span) -> None:
            attributes = span.attributes or {}
            route = str(attributes.get("http.route", ""))
            for key in ("http.url", "url.full"):
                if key in attributes:
                    url = urlsplit(str(attributes[key]))
                    span.set_attribute(key, f"{url.scheme}://{url.netloc}{route}")
            for key in ("http.target", "url.path", "url.query"):
                if key in attributes:
                    span.set_attribute(key, "" if key == "url.query" else route)
            if span.status.status_code is trace.StatusCode.ERROR:
                # set_status() would keep the exception's message.
                span._status = trace.Status(trace.StatusCode.ERROR)

    # No span events: they hold exception messages. The log line has the error's type and place.
    tracer_provider = TracerProvider(span_limits=SpanLimits(max_events=0))
    tracer_provider.add_span_processor(PrivateUrls())
    tracer_provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
    trace.set_tracer_provider(tracer_provider)
    meter_provider = MeterProvider([PeriodicExportingMetricReader(OTLPMetricExporter())])
    metrics.set_meter_provider(meter_provider)
    logger_provider = LoggerProvider()
    logger_provider.add_log_record_processor(BatchLogRecordProcessor(OTLPLogExporter()))
    logs.set_logger_provider(logger_provider)
    _providers.extend((tracer_provider, meter_provider, logger_provider))
    handler = _LogHandler(logging.WARNING)
    logging.getLogger().addHandler(handler)
    logging.getLogger("uvicorn").addHandler(handler)  # it doesn't pass its lines on to the root

    def remember(span: trace.Span, scope: dict[str, Any]) -> None:
        _request.set(trace.set_span_in_context(span))

    HTTPXClientInstrumentor().instrument()  # type: ignore[no-untyped-call]
    SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)  # type: ignore[no-untyped-call]
    if app is not None:
        FastAPIInstrumentor.instrument_app(
            app,
            excluded_urls="^https?://[^/]+/health$",
            exclude_spans=["receive", "send"],
            server_request_hook=remember,
        )


def stop_telemetry() -> None:
    """Send what is still waiting: uvicorn stops its workers without running exit hooks."""
    for provider in _providers:
        provider.shutdown()


def trace_jobs(settings: Any) -> None:
    """Give every job of the ARQ worker a span, open until ARQ has logged how the job went."""
    if not ENABLED:
        return

    def named(job: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        @functools.wraps(job)
        async def run(*args: Any, **kwargs: Any) -> Any:
            span = trace.get_current_span()
            span.update_name(job.__name__)
            try:
                return await job(*args, **kwargs)
            except Exception:
                span.set_status(trace.StatusCode.ERROR)
                raise

        return run

    async def on_startup(ctx: dict[str, Any]) -> None:
        start_telemetry()

    async def on_job_start(ctx: dict[str, Any]) -> None:
        ctx["span"] = trace.get_tracer(__name__).start_span("job", Context())
        ctx["span_token"] = context.attach(trace.set_span_in_context(ctx["span"]))

    async def on_job_end(ctx: dict[str, Any]) -> None:
        context.detach(ctx["span_token"])
        ctx["span"].end()

    settings.functions = [func(job) for job in settings.functions]
    for job in (*settings.functions, *settings.cron_jobs):
        job.coroutine = named(job.coroutine)
    settings.on_startup = on_startup
    settings.on_job_start = on_job_start
    settings.on_job_end = on_job_end
