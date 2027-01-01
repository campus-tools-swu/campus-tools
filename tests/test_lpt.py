"""`swu lpt`（`deploy/lpt/lpt.py`）的离线测试。

重点是三条契约不变式，而不是 HTTP 细节：

1. 业务码位与 `contracts/run-record-status-v1.json` 逐项一致；
2. **上传成功不算成功**，必须回查；回查未见的 `upload_unconfirmed` 禁止再次上传；
3. 手动流程不许静默失败：`not_logged_in` 必须给出「扫码」提示与非零退出。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
from datetime import date
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

REPO = Path(__file__).resolve().parents[1]
MODULE = REPO / "deploy" / "lpt" / "lpt.py"
TRACES = REPO / "deploy" / "lpt" / "traces"
CONTRACT = REPO / "contracts" / "run-record-status-v1.json"


def _lpt() -> ModuleType:
    spec = importlib.util.spec_from_file_location("swu_lpt_for_tests", MODULE)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeTransport:
    """记录调用序列的假传输；`records` 的可见性可以按次序编排。"""

    def __init__(self, *, upload: dict[str, Any] | None = None, seen: list[bool] | None = None) -> None:
        self.upload_response = upload if upload is not None else {"code": "0", "id": "p-1"}
        self.seen = seen if seen is not None else [True]
        self.calls: list[tuple[str, str]] = []
        self.uploaded = 0

    def __call__(self, method: str, url: str, payload: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((method, url))
        if url.endswith("/login"):
            return {"token": payload.get("token", "t")}
        if url.endswith("/upload"):
            self.uploaded += 1
            return self.upload_response
        if url.endswith("/records"):
            index = len([call for call in self.calls if call[1].endswith("/records")]) - 1
            return {"has_record": self.seen[min(index, len(self.seen) - 1)]}
        raise AssertionError(f"未预期的请求：{method} {url}")


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Path]:
    monkeypatch.delenv("SWU_LPT_TOKEN", raising=False)
    monkeypatch.delenv("SWU_LPT_STATE_DIR", raising=False)
    monkeypatch.delenv("SWU_LPT_TRACE_DIR", raising=False)
    state = tmp_path / "state"
    args = ["--state-dir", str(state), "--trace-dir", str(TRACES)]
    return args, state


def _row(state: Path) -> sqlite3.Row:
    conn = sqlite3.connect(state / "ledger.sqlite3")
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    conn.close()
    assert row is not None
    return row


def test_business_codes_match_the_contract() -> None:
    module = _lpt()
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    by_code = {item["code"]: item["status"] for item in contract["codes"]}
    implemented = {
        module.SCHOOL_RECORDED: "school_recorded",
        module.NOT_LOGGED_IN: "not_logged_in",
        module.UPLOAD_UNCONFIRMED: "upload_unconfirmed",
        module.DUPLICATE: "duplicate",
        module.REJECTED: "rejected",
        module.NOT_GENERATED: "not_generated",
        module.DATA_ERROR: "data_error",
    }
    assert implemented == by_code, "deploy/lpt 的码位与契约不一致（改契约必须同步改这里）"
    assert set(module.MESSAGES) == set(by_code)


def test_only_read_back_success_exits_zero() -> None:
    module = _lpt()
    codes = module.EXIT_CODES
    assert set(codes) == {
        module.SCHOOL_RECORDED,
        module.DUPLICATE,
        module.NOT_LOGGED_IN,
        module.UPLOAD_UNCONFIRMED,
        module.REJECTED,
        module.NOT_GENERATED,
        module.DATA_ERROR,
    }
    assert codes[module.SCHOOL_RECORDED] == 0
    assert codes[module.DUPLICATE] == 0  # 平台已存在是无害终态
    nonzero = [
        module.NOT_LOGGED_IN,
        module.UPLOAD_UNCONFIRMED,
        module.REJECTED,
        module.NOT_GENERATED,
        module.DATA_ERROR,
    ]
    assert all(codes[code] != 0 for code in nonzero), "失败态必须非零退出"
    assert len({codes[code] for code in nonzero}) == len(nonzero), "失败态之间退出码要可区分"


def test_doctor_is_offline_and_reports_paths(env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]) -> None:
    module = _lpt()
    assert module.run([*env[0], "--json", "doctor"]) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["message"] == "自检通过"
    assert payload["checks"]["traces_ok"] is True
    assert payload["problems"] == []


def test_mode_string_is_six_digits_without_prefix(tmp_path: Path) -> None:
    """`_mode()` 必须自己格式化权限，不能直接用 `oct()`。

    `oct(0o600)` 得到 `"0o600"`，与 `"0600"` 永远不相等——`doctor` 因此把
    权限完全正确的 token 也报成 `token_mode` 问题（真实 runbook 第一步就跑不通）。
    """
    module = _lpt()
    token = tmp_path / "token"
    token.write_text("t", encoding="utf-8")
    token.chmod(0o600)
    assert module._mode(token) == "0600"
    token.chmod(0o644)
    assert module._mode(token) == "0644"


def test_doctor_still_passes_after_login(env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]) -> None:
    """回归：`login` 写入 token 之后，`doctor` 仍必须自检通过。"""
    module = _lpt()
    assert module.run([*env[0], "login", "--token", "fake-token"], transport=FakeTransport()) == 0
    assert module.run([*env[0], "--json", "doctor"]) == 0
    payload = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert payload["problems"] == []
    if os.name == "posix":  # Windows 的 chmod 只映射只读位，权限值本身不可比
        assert payload["checks"]["token_mode"] == "0600"


def test_gen_defaults_to_today(env: tuple[list[str], Path]) -> None:
    """`gen` 不写 `--date` 就是今天：这是手动流程里最大的敲命令摩擦点。"""
    module = _lpt()
    assert module.run([*env[0], "gen"]) == 0
    assert _row(env[1])["run_date"] == date.today().isoformat()


def test_gen_rejects_loose_date_formats(env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]) -> None:
    """`2027-1-1` 必须报错：账本按字符串存日期，松写法会多出一份互不相认的记录。"""
    module = _lpt()
    assert module.run([*env[0], "gen", "--date", "2027-1-1"]) == module.EXIT_CODES[module.DATA_ERROR]
    assert "YYYY-MM-DD" in capsys.readouterr().err


def test_doctor_flags_a_missing_trace_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    module = _lpt()
    monkeypatch.delenv("SWU_LPT_TOKEN", raising=False)
    code = module.run(["--state-dir", str(tmp_path / "state"), "--trace-dir", str(tmp_path / "nope"), "doctor"])
    assert code == module.EXIT_CODES[module.DATA_ERROR]
    assert "自检未通过" in capsys.readouterr().err


def test_login_requires_a_token_and_stores_it_private(
    env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    module = _lpt()
    assert module.run([*env[0], "login"], transport=FakeTransport()) == module.EXIT_CODES[module.NOT_LOGGED_IN]
    assert "扫码" in capsys.readouterr().err

    assert module.run([*env[0], "login", "--token", "abc123"], transport=FakeTransport()) == 0
    token_file = env[1] / "token"
    assert token_file.read_text(encoding="utf-8") == "abc123"
    assert token_file.stat().st_mode & 0o077 == 0, "token 文件必须只有本人可读"
    assert "abc123" not in capsys.readouterr().out, "token 不允许出现在 stdout"


def test_gen_reads_the_real_trace_and_writes_a_ledger_row(env: tuple[list[str], Path]) -> None:
    module = _lpt()
    assert module.run([*env[0], "gen", "--date", "2027-01-01", "--trace", "first"]) == 0
    row = _row(env[1])
    assert row["status"] == module.ST_GENERATED
    assert row["distance_m"] > 1000, "第一条真实轨迹应有两公里左右的里程"


def test_push_must_read_the_record_back(env: tuple[list[str], Path]) -> None:
    module = _lpt()
    state = env[1]
    module.save_token(state, "t")
    assert module.run([*env[0], "gen", "--date", "2027-01-02"]) == 0

    transport = FakeTransport(seen=[True])
    assert module.run([*env[0], "push"], transport=transport) == 0
    assert transport.uploaded == 1
    assert [url.rsplit("/", 1)[-1] for _, url in transport.calls] == ["upload", "records"], "上传后必须回查"
    assert _row(state)["status"] == "school_recorded"


def test_unconfirmed_upload_is_never_uploaded_twice(
    env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]
) -> None:
    module = _lpt()
    state = env[1]
    module.save_token(state, "t")
    module.run([*env[0], "gen", "--date", "2027-01-03"])

    # 第 1 次回查（push 内）未见记录；第 2 次回查（--recheck-only）看到记录
    transport = FakeTransport(seen=[False, True])
    code = module.run([*env[0], "push"], transport=transport)
    assert code == module.EXIT_CODES[module.UPLOAD_UNCONFIRMED]
    assert "不要重复上传" in capsys.readouterr().err
    assert _row(state)["status"] == module.ST_PENDING_RECHECK

    # 再 push 一次：契约禁止重传，只准重查
    code = module.run([*env[0], "push"], transport=transport)
    assert code == module.EXIT_CODES[module.UPLOAD_UNCONFIRMED]
    assert transport.uploaded == 1, "upload_unconfirmed 状态下不得再次上传"

    assert module.run([*env[0], "push", "--recheck-only"], transport=transport) == 0
    assert transport.uploaded == 1
    assert _row(state)["status"] == "school_recorded"


def test_duplicate_is_a_harmless_success(env: tuple[list[str], Path]) -> None:
    module = _lpt()
    module.save_token(env[1], "t")
    module.run([*env[0], "gen", "--date", "2027-01-04"])
    transport = FakeTransport(upload={"code": "1", "duplicate": True, "msg": "已存在"})
    assert module.run([*env[0], "push"], transport=transport) == 0


def test_rejected_records_explain_themselves(env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]) -> None:
    module = _lpt()
    module.save_token(env[1], "t")
    module.run([*env[0], "gen", "--date", "2027-01-05"])
    transport = FakeTransport(upload={"code": "E40012", "msg": "配速过快"})
    assert module.run([*env[0], "push"], transport=transport) == module.EXIT_CODES[module.REJECTED]
    assert "配速过快" in capsys.readouterr().err


def test_push_without_login_asks_for_a_scan(env: tuple[list[str], Path], capsys: pytest.CaptureFixture[str]) -> None:
    module = _lpt()
    module.run([*env[0], "gen", "--date", "2027-01-06"])
    assert module.run([*env[0], "push"], transport=FakeTransport()) == module.EXIT_CODES[module.NOT_LOGGED_IN]
    assert "扫码" in capsys.readouterr().err


def test_verify_only_reads(env: tuple[list[str], Path]) -> None:
    module = _lpt()
    module.save_token(env[1], "t")
    module.run([*env[0], "gen", "--date", "2027-01-07"])
    transport = FakeTransport(seen=[False])
    assert module.run([*env[0], "verify"], transport=transport) == module.EXIT_CODES[module.UPLOAD_UNCONFIRMED]
    assert transport.uploaded == 0
    assert all(not url.endswith("/upload") for _, url in transport.calls)
