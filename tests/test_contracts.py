"""契约文件防漂移测试：contracts/*.json 必须与实现和文档一致。

契约是本仓库真正的防漂移闸门——目录合不合并不重要，但「同一个业务码在 Rust、
Python 两条通路与通知器里含义不同」会直接导致重复提交或误报。
"""

from __future__ import annotations

import importlib.util
import json
import re
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[1]
CONTRACTS = REPO / "contracts"
CHECKIN_CONTRACT = CONTRACTS / "checkin-status-v1.json"
RUN_CONTRACT = CONTRACTS / "run-record-status-v1.json"
ADAPTER = REPO / "deploy" / "ruishu" / "ruishu.py"
CLI_REFERENCE = REPO / "docs" / "cli-reference.md"


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _adapter() -> ModuleType:
    spec = importlib.util.spec_from_file_location("swu_checkin_ruishu_for_contract", ADAPTER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _doc_table() -> dict[int, tuple[str, str, int | None, int | None]]:
    """解析 docs/cli-reference.md 的「状态码与进程退出码」表。"""
    text = CLI_REFERENCE.read_text(encoding="utf-8")
    section = text.split("## 状态码与进程退出码", 1)[1]
    rows: dict[int, tuple[str, str, int | None, int | None]] = {}
    for line in section.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 5 or not re.fullmatch(r"[0-6]", cells[0]):
            continue

        def exit_or_none(raw: str) -> int | None:
            return None if "不产生" in raw else int(raw)

        rows[int(cells[0])] = (
            cells[1].strip("`"),
            cells[2],
            exit_or_none(cells[3]),
            exit_or_none(cells[4]),
        )
    return rows


def test_contract_files_are_named_with_a_major_version() -> None:
    names = sorted(path.name for path in CONTRACTS.glob("*.json"))
    assert names == ["checkin-status-v1.json", "run-record-status-v1.json"]
    for name in names:
        assert re.fullmatch(r"[a-z-]+-v[0-9]+\.json", name), name


def test_checkin_contract_matches_adapter_constants() -> None:
    contract = _load(CHECKIN_CONTRACT)
    module = _adapter()
    expected = {
        module.NO_TASK: "no_task",
        module.SUCCESS: "success",
        module.ALREADY_CHECKED_IN: "already_checked_in",
        module.LOGIN_FAILED: "login_failed",
        module.DATA_ERROR: "data_error",
        module.ON_LEAVE: "on_leave",
        module.PROBE_PENDING: "probe_pending",
    }
    got = {entry["code"]: entry["status"] for entry in contract["codes"]}
    assert got == expected


def test_checkin_contract_matches_documented_exit_codes() -> None:
    contract = _load(CHECKIN_CONTRACT)
    table = _doc_table()
    assert set(table) == {entry["code"] for entry in contract["codes"]}
    for entry in contract["codes"]:
        documented_status, documented_message, run_exit, probe_exit = table[entry["code"]]
        assert entry["status"] == documented_status, entry["code"]
        assert entry["message"] == documented_message, entry["code"]
        assert entry["exit_code"]["run"] == run_exit, entry["code"]
        assert entry["exit_code"]["probe"] == probe_exit, entry["code"]


def test_checkin_normal_sets_are_consistent() -> None:
    contract = _load(CHECKIN_CONTRACT)
    by_code = {entry["code"]: entry for entry in contract["codes"]}
    assert contract["normal_sets"]["run"] == sorted(code for code, entry in by_code.items() if entry["terminal_normal"])
    # 两套正常集的差集就是语义边界：共有的正常终态只有「已签到」与「请假」；
    # 「提交成功」只属于正式 run，「无任务」与「待签到」只属于只读 probe。
    run_set = set(contract["normal_sets"]["run"])
    probe_set = set(contract["normal_sets"]["probe"])
    assert run_set & probe_set == {2, 5}
    assert run_set - probe_set == {1}
    assert probe_set - run_set == {0, 6}
    assert by_code[1]["exit_code"]["run"] == 0
    assert by_code[3]["exit_code"]["run"] == 1


def test_accepted_unconfirmed_is_not_resubmittable() -> None:
    """学校已受理但回查未确认时必须「交后续时点重查」，否则撞不可重复打卡。"""
    contract = _load(CHECKIN_CONTRACT)
    special = contract["special_cases"]["accepted_unconfirmed"]
    assert special["resubmit_allowed"] is False
    assert special["action"] == "recheck_next_slot"
    assert special["code"] == 4
    assert special["message"] in ADAPTER.read_text(encoding="utf-8")


def test_lock_contention_is_documented_as_local_short_circuit() -> None:
    contract = _load(CHECKIN_CONTRACT)
    special = contract["special_cases"]["lock_contention"]
    assert special["exit_code"] == 0 and special["business_code"] is None
    assert special["stderr"] in CLI_REFERENCE.read_text(encoding="utf-8")


def test_run_contract_has_exactly_one_readback_success() -> None:
    contract = _load(RUN_CONTRACT)
    by_code = {entry["code"]: entry for entry in contract["codes"]}
    assert len(by_code) == len(contract["codes"])
    assert by_code[0]["status"] == "school_recorded" and by_code[0]["terminal_success"] is True
    # 「重复」也是无害终态，但除此之外不得有任何非 0 码自称成功。
    assert {code for code, entry in by_code.items() if entry["terminal_success"]} == {0, 3}
    assert contract["principle"].startswith("上传请求成功")


def test_run_contract_upload_unconfirmed_forbids_resubmit() -> None:
    contract = _load(RUN_CONTRACT)
    by_status = {entry["status"]: entry for entry in contract["codes"]}
    unconfirmed = by_status["upload_unconfirmed"]
    assert unconfirmed["resubmit_allowed"] is False and unconfirmed["action"] == "recheck_only"
    expired = by_status["not_logged_in"]
    assert expired["never_silent"] is True and "扫码" in expired["action"]
    assert "completed" in " ".join(contract["acceptance"])


@pytest.mark.parametrize("path", sorted(CONTRACTS.glob("*.json")), ids=lambda p: p.name)
def test_contract_is_self_describing(path: Path) -> None:
    contract = _load(path)
    assert contract["name"] and contract["updated"].startswith("202")
    assert contract["version"] == 1
    assert isinstance(contract["codes"], list) and contract["codes"]
