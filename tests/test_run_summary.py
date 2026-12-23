"""공통 실행 요약 v1 스키마 검사 (네 저장소 공통)."""

import json

import pytest

from app import run_summary as rs

OK = {"model_requested": "gemini-3.8-flash", "model_actual": "gemini-3.8-flash", "fallback_used": False, "status": "PASS"}


@pytest.fixture(autouse=True)
def _no_workflow_env(monkeypatch):
    monkeypatch.delenv("GITHUB_WORKFLOW", raising=False)


def _build(**kw):
    return rs.build("repo", "PASS", workflow="daily", **kw)


def test_all_fields_present_and_valid():
    s = _build(model=OK, analytics_status="ok")
    assert tuple(s) == rs.FIELDS and rs.problems(s) == []
    assert s["run_at_kst"].endswith("+09:00")


@pytest.mark.parametrize("field", rs.FIELDS)
def test_missing_field_is_rejected(field, tmp_path):
    s = _build()
    del s[field]
    assert rs.problems(s) and rs.write(tmp_path / "s.json", s) is False
    assert not (tmp_path / "s.json").exists()


@pytest.mark.parametrize("change", [
    {"prompt": "본문"}, {"schema_version": 2}, {"status": "OK"}, {"analytics_status": "quota"}, {"fallback_used": "no"},
    {"run_at_kst": "2026-12-23T07:00:00+00:00"}, {"run_at_kst": None}, {"error_code": "HTTP 401 token=abc"},
    {"model_actual": "AIzaSyA1234567890"}, {"repo": "a/b?key=1"},
])
def test_bad_or_sensitive_values_are_rejected(change):
    assert rs.problems({**_build(), **change})


def test_builder_drops_sensitive_text():
    s = _build(model={"model_requested": "프롬프트 원문", "model_actual": "AIzaSyA1234567890", "extra": "x"},
               error_code="Bearer ya29.abc123")
    assert s["model_requested"] is None and s["model_actual"] is None and s["error_code"] == "unknown"
    assert rs.problems(s) == []


def test_fallback_and_silent_model_change_are_told_apart():
    fallback = _build(model={**OK, "model_actual": "gemini-3.5-flash-lite", "fallback_used": True})
    silent = _build(model={**OK, "model_actual": "gemini-3.5-flash-lite"})
    assert fallback["fallback_used"] is True and not rs.model_replaced(fallback)
    assert silent["fallback_used"] is False and rs.model_replaced(silent)
    assert rs.model_replaced(_build(model={**OK, "model_actual": "gemini-3.8-flash-lite"}))
    assert not rs.model_replaced(_build(model={**OK, "model_actual": "gemini-3.8-flash-001"}))
    assert not rs.model_replaced(_build(model={**OK, "model_actual": "gemini-3.8-flash-preview-09-2026"}))
    assert not rs.model_replaced(_build())


def test_recording_writes_one_file_and_one_log_line(tmp_path, capsys):
    path = tmp_path / "run-summary.json"
    with rs.recording(path, "repo", "daily") as facts:
        facts.update(status="PASS", model=OK)
    lines = [x for x in capsys.readouterr().out.splitlines() if x.startswith(rs.MARKER)]
    assert len(lines) == 1 and json.loads(lines[0][len(rs.MARKER):]) == json.loads(path.read_text(encoding="utf-8"))


def test_recording_marks_exception_as_fail_and_reraises(tmp_path):
    path = tmp_path / "run-summary.json"
    with pytest.raises(ValueError), rs.recording(path, "repo", "daily"):
        raise ValueError("비밀이 섞인 문구 sk-123")
    text = path.read_text(encoding="utf-8")
    assert json.loads(text)["status"] == "FAIL" and json.loads(text)["error_code"] == "ValueError" and "sk-123" not in text


def test_unfinished_run_is_not_pass_and_write_failure_is_harmless(tmp_path):
    with rs.recording(tmp_path / "s.json", "repo", "daily"):
        pass
    assert json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))["status"] == "FAIL"
    (tmp_path / "file").write_text("x")
    with rs.recording(tmp_path / "file" / "s.json", "repo", "daily") as facts:   # 폴더를 만들 수 없는 자리
        facts["status"] = "PASS"


def test_add_analytics_keeps_run_result_of_same_day_only(tmp_path):
    path = tmp_path / "s.json"
    rs.write(path, _build(model=OK))
    rs.add_analytics(path, "repo", "daily", status="BLOCKED", analytics_status="no_scope", error_code="PERMISSION")
    s = json.loads(path.read_text(encoding="utf-8"))
    assert (s["status"], s["model_actual"], s["analytics_status"], s["error_code"]) == ("PASS", "gemini-3.8-flash", "no_scope", "PERMISSION")
    path.write_text(json.dumps({**s, "run_at_kst": "2026-01-01T07:00:00+09:00"}), encoding="utf-8")
    rs.add_analytics(path, "repo", "daily", status="BLOCKED", analytics_status="no_scope", error_code="PERMISSION")
    s = json.loads(path.read_text(encoding="utf-8"))
    assert s["status"] == "BLOCKED" and s["model_requested"] is None


# ---------------------------------------------------------------- IssueFlow 연결
def _read(settings):
    s = json.loads((settings.output_dir / "run-summary.json").read_text(encoding="utf-8"))
    assert rs.problems(s) == [] and s["repo"] == "IssueFlow-"
    return s


def test_today_dry_run_writes_summary(settings):
    from app.main import main

    code = main(["today", "--offline"])
    s = _read(settings)
    assert (s["status"] == "PASS") is (code == 0)
    assert s["model_requested"] is None and s["analytics_status"] == "none" and s["workflow"] == "daily"


@pytest.mark.parametrize("status,expected", [("PUBLISHED", "PASS"), ("SKIPPED", "PASS"), ("WAITING", "PASS"), ("READY", "PASS"),
                                             ("REVIEW_REQUIRED", "BLOCKED"), ("BLOCKED", "BLOCKED"), ("FAILED", "FAIL"),
                                             ("UNCERTAIN", "PARTIAL"), ("PROCESSING", "PARTIAL")])
def test_today_status_and_model_are_recorded(settings, monkeypatch, status, expected):
    from types import SimpleNamespace

    import app.main as m
    import app.pipeline.daily as daily

    monkeypatch.setattr(m, "_gemini", lambda db: SimpleNamespace(last={**OK, "model_actual": "gemini-3.5-flash-lite", "fallback_used": True}))
    monkeypatch.setattr(daily, "run_today", lambda *a, **k: daily.RunSummary(run_date="2026-12-23", status=status, exit_code=2))
    assert m.main(["today"]) == 2                       # 종료 코드는 그대로
    s = _read(settings)
    assert s["status"] == expected and s["fallback_used"] is True and s["model_actual"] == "gemini-3.5-flash-lite"


def test_today_crash_is_fail_and_still_raises(settings, monkeypatch):
    import app.main as m
    import app.pipeline.daily as daily

    def boom(*a, **k):
        raise RuntimeError("원문")

    monkeypatch.setattr(daily, "run_today", boom)
    with pytest.raises(RuntimeError):
        m.main(["today"])
    assert (_read(settings)["status"], _read(settings)["error_code"]) == ("FAIL", "RuntimeError")


@pytest.mark.parametrize("res,expected", [
    ({"posts": 2, "account": None, "errors": []}, ("PASS", "ok", None)),
    ({"posts": 0, "account": {"views": None}, "errors": []}, ("PASS", "none", None)),
    ({"posts": 0, "account": None, "errors": ["3: AUTH"]}, ("BLOCKED", "no_scope", "AUTH")),
    ({"posts": 2, "account": {"views": 1}, "errors": ["account: PERMISSION"]}, ("BLOCKED", "no_scope", "PERMISSION")),
    ({"posts": 1, "account": None, "errors": ["poll 3: TRANSIENT"]}, ("PARTIAL", "ok", "TRANSIENT")),
    ({"posts": 0, "account": None, "errors": ["3: TRANSIENT"]}, ("FAIL", "none", "TRANSIENT")),
])
def test_analytics_outcome(res, expected):
    from app.main import _analytics_outcome

    o = _analytics_outcome(res)
    assert (o["status"], o["analytics_status"], o["error_code"]) == expected


def test_analytics_sync_without_token(settings):
    from app.main import main

    assert main(["analytics", "sync"]) == 1
    s = _read(settings)
    assert (s["workflow"], s["status"], s["analytics_status"], s["error_code"]) == ("insights", "BLOCKED", "no_scope", "token_missing")


def test_sync_after_today_fills_same_summary(settings, monkeypatch):
    from app.main import main

    monkeypatch.setenv("GITHUB_WORKFLOW", "daily")
    main(["today", "--offline"])
    before = _read(settings)
    main(["analytics", "sync"])
    after = _read(settings)
    assert after["status"] == before["status"] and after["analytics_status"] == "no_scope"
