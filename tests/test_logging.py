import logging

import structlog

from app.config import Settings


def test_every_response_has_a_request_id(client):
    first = client.get("/").headers["x-request-id"]
    second = client.get("/").headers["x-request-id"]
    assert len(first) == 32 and first != second


def test_safe_incoming_request_id_is_kept_unsafe_one_replaced(client):
    kept = client.get("/", headers={"X-Request-ID": "abc-12345.test"})
    assert kept.headers["x-request-id"] == "abc-12345.test"
    for bad in ("short", "has spaces in it!!", "x" * 200, "evil\\nINJECTED"):
        replaced = client.get("/", headers={"X-Request-ID": bad})
        assert replaced.headers["x-request-id"] != bad
        assert len(replaced.headers["x-request-id"]) == 32


def test_one_summary_line_per_request_without_query_string(client):
    with structlog.testing.capture_logs() as logs:
        client.get("/?q=secret-search-term", headers={"X-Request-ID": "trace-0001"})
    lines = [entry for entry in logs if entry["event"] == "request_completed"]
    assert len(lines) == 1
    line = lines[0]
    assert line["method"] == "GET" and line["path"] == "/" and line["status_code"] == 200
    assert line["log_level"] == "info"
    assert "duration_ms" in line
    assert "secret-search-term" not in str(logs)


def test_client_errors_are_warnings_and_health_checks_are_debug(client):
    with structlog.testing.capture_logs() as logs:
        client.get("/missing-page")
        client.get("/health/live")
    levels = {entry["path"]: entry["log_level"] for entry in logs if entry["event"] == "request_completed"}
    assert levels == {"/missing-page": "warning", "/health/live": "debug"}


def test_json_logging_is_default_only_in_production():
    assert Settings(environment="production").json_logs is True
    assert Settings(environment="development").json_logs is False
    assert Settings(environment="development", log_json=True).json_logs is True


def test_request_id_appears_on_the_formatted_log_line(client, caplog):
    with caplog.at_level(logging.INFO, logger="blog.request"):
        client.get("/", headers={"X-Request-ID": "trace-0002"})
    formatter = next(
        h.formatter
        for h in logging.getLogger().handlers
        if isinstance(h.formatter, structlog.stdlib.ProcessorFormatter)
    )
    record = next(r for r in caplog.records if "request_completed" in str(r.msg))
    assert "trace-0002" in formatter.format(record)
