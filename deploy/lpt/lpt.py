#!/usr/bin/env python3
"""`swu lpt` —— 步道乐跑（api2.lptiyu.com）手动上传 CLI。

设计约束（与 `contracts/run-record-status-v1.json` 一一对应）：

* **上传成功 ≠ 学校有效记录**。`push` 在上传后必须回查，只有回查看到记录才是
  `school_recorded`；回查未见是 `upload_unconfirmed`，此后**只准重查、不准重传**
  （重复上传会被平台判重复）。
* 乐跑是手动流程，所以任何失败都要给出中文结论，**不允许静默失败**。
* 只用标准库：根项目没有运行期依赖，`cryptography` 不在其中，所以 token 以
  `0600` 权限的本地文件保存，`doctor` 会报告权限并在未达 0600 时告警。

协议常量与「按真实轨迹生成记录」的思路移植自同学的
`py/runhelper/{protocol,crypto_util,run_replica,storage}.py`（MIT），
那份代码保持上游原样，这里是本仓库风格的主链实现。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]

# 业务码位来自契约，不可在此自行增删（tests/test_lpt.py 会逐项对齐契约文件）。
SCHOOL_RECORDED = 0
NOT_LOGGED_IN = 1
UPLOAD_UNCONFIRMED = 2
DUPLICATE = 3
REJECTED = 4
NOT_GENERATED = 5
DATA_ERROR = 6

MESSAGES = {
    SCHOOL_RECORDED: "学校已存在该条有效记录",
    NOT_LOGGED_IN: "未登录或登录态已过期，需要扫码（swu lpt login）",
    UPLOAD_UNCONFIRMED: "上传已受理，但学校侧尚未记录：只能重查，不要重复上传",
    DUPLICATE: "平台已存在该记录，未重复提交",
    REJECTED: "平台拒绝该记录（配速、距离、时长或时间窗规则）",
    NOT_GENERATED: "没有待上传记录，先执行 swu lpt gen",
    DATA_ERROR: "配置或数据错误",
}

# shell 侧判定用的退出码：只有回读型成功与无害的 duplicate 算 0。
EXIT_CODES = {
    SCHOOL_RECORDED: 0,
    DUPLICATE: 0,
    NOT_LOGGED_IN: 1,
    UPLOAD_UNCONFIRMED: 2,
    REJECTED: 3,
    NOT_GENERATED: 4,
    DATA_ERROR: 5,
}

# 账本状态（与上面的业务码分开：这是本地一行的生命周期）
ST_GENERATED = "generated"
ST_PENDING_RECHECK = "pending_recheck"
ST_SETTLED = {ST_PENDING_RECHECK: UPLOAD_UNCONFIRMED}

DEFAULT_BASE_URL = "https://api2.lptiyu.com/v3/api.php"
TRACES = ("first", "second", "third")


class Result(Exception):
    """命令结论：携带契约业务码，由 `main` 统一渲染成一行中文与退出码。"""

    def __init__(
        self,
        code: int,
        *,
        detail: dict[str, Any] | None = None,
        message: str | None = None,
        exit: int | None = None,
    ) -> None:
        super().__init__(message or MESSAGES[code])
        self.code = code
        self.message = message or MESSAGES[code]
        self.detail = detail or {}
        # 少数命令的「命令是否成功」与「记录的业务状态」不是一回事（例如 gen：
        # 记录已生成但学校侧仍是 not_generated），用 exit 单独指定退出码。
        self.exit = EXIT_CODES[code] if exit is None else exit


# ---------------------------------------------------------------- 配置与存储

TRACE_DIR_ENV = "SWU_LPT_TRACE_DIR"
STATE_DIR_ENV = "SWU_LPT_STATE_DIR"
BASE_URL_ENV = "SWU_LPT_BASE_URL"
TOKEN_ENV = "SWU_LPT_TOKEN"


def trace_dir(override: str | None = None) -> Path:
    return Path(override or os.environ.get(TRACE_DIR_ENV) or REPO / "deploy" / "lpt" / "traces")


def state_dir(override: str | None = None) -> Path:
    return Path(override or os.environ.get(STATE_DIR_ENV) or Path.home() / ".local" / "state" / "swu-lpt")


def base_url() -> str:
    return os.environ.get(BASE_URL_ENV, DEFAULT_BASE_URL)


def open_db(directory: Path) -> sqlite3.Connection:
    directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(directory / "ledger.sqlite3")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """CREATE TABLE IF NOT EXISTS runs (
               id INTEGER PRIMARY KEY,
               run_date TEXT NOT NULL,
               trace TEXT NOT NULL,
               distance_m INTEGER NOT NULL,
               duration_s INTEGER NOT NULL,
               status TEXT NOT NULL,
               code INTEGER,
               platform_id TEXT,
               updated_at TEXT NOT NULL,
               UNIQUE (run_date, trace)
           )"""
    )
    conn.commit()
    return conn


def token_path(directory: Path) -> Path:
    return directory / "token"


def load_token(directory: Path) -> str | None:
    path = token_path(directory)
    if not path.is_file():
        return None
    value = path.read_text(encoding="utf-8").strip()
    return value or None


def save_token(directory: Path, token: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    path = token_path(directory)
    path.write_text(token, encoding="utf-8")
    path.chmod(0o600)


# ------------------------------------------------------------------ 轨迹读取


def read_trace(directory: Path, name: str) -> list[dict[str, Any]]:
    """读取真实轨迹：一份 `{"a": 纬度, "o": 经度, "s": 速度}` 的点列表。"""
    if name not in TRACES:
        raise Result(DATA_ERROR, message=f"未知轨迹 {name}，可选：{', '.join(TRACES)}")
    path = directory / f"_{name}_field_route.json"
    if not path.is_file():
        raise Result(DATA_ERROR, message=f"轨迹文件缺失：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise Result(DATA_ERROR, message=f"轨迹文件不是合法 JSON：{path}（{exc.msg}）") from exc
    if not isinstance(payload, list) or len(payload) < 2:
        raise Result(DATA_ERROR, message=f"轨迹至少要两个点：{path}")
    for point in payload:
        if not isinstance(point, dict) or not all(_number(point.get(key)) is not None for key in ("a", "o")):
            raise Result(DATA_ERROR, message=f"轨迹点位缺少数值经纬度（字段 a/o）：{path}")
    return payload


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def trace_distance(trace: list[dict[str, Any]]) -> int:
    """按相邻点的大圆距离累加成里程（米），与上游「用真实轨迹」的思路一致。"""
    total = 0.0
    for first, second in zip(trace, trace[1:], strict=False):
        total += _haversine(float(first["a"]), float(first["o"]), float(second["a"]), float(second["o"]))
    return int(round(total))


def _haversine(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    radius = 6_371_000.0
    d_lat = math.radians(lat2 - lat1)
    d_lon = math.radians(lon2 - lon1)
    hit = (
        math.sin(d_lat / 2) ** 2
        + math.cos(math.radians(lat1)) * math.cos(math.radians(lat2)) * math.sin(d_lon / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(hit))


# ------------------------------------------------------------------ HTTP 层

Transport = Callable[[str, str, dict[str, Any]], dict[str, Any]]


def http_transport(method: str, url: str, payload: dict[str, Any]) -> dict[str, Any]:
    """真实传输：`method` 为 GET/POST；平台按表单字段 `data=<json>` 收请求。"""
    if method == "GET":
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
    else:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(
            url,
            data=body,
            headers={"Content-Type": "application/json; charset=utf-8", "Accept": "application/json"},
            method="POST",
        )
    try:
        with urllib.request.urlopen(request, timeout=20) as response:  # noqa: S310 - 主机由环境变量受控
            return json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise Result(DATA_ERROR, message=f"网络或响应错误：{exc}") from exc


def classify_upload(response: dict[str, Any]) -> tuple[str, str | None, str | None]:
    """把平台响应分成 uploaded / duplicate / rejected 三类。"""
    if not isinstance(response, dict):
        raise Result(DATA_ERROR, message="平台响应不是对象")
    if response.get("duplicate"):
        return "duplicate", None, str(response.get("msg", "平台已存在该记录"))
    if str(response.get("code", "")) in {"0", "00", "success"}:
        platform_id = response.get("id") or response.get("record_id")
        return "uploaded", (str(platform_id) if platform_id is not None else None), None
    reason = str(response.get("msg") or response.get("reason") or "未给出原因")
    return "rejected", None, reason


# -------------------------------------------------------------------- 命令


def cmd_doctor(args: argparse.Namespace) -> Result:
    directory = state_dir(args.state_dir)
    traces = trace_dir(args.trace_dir)
    checks: dict[str, Any] = {
        "base_url": base_url(),
        "state_dir": str(directory),
        "state_dir_writable": _writable(directory),
        "token_present": load_token(directory) is not None,
        "token_mode": _mode(token_path(directory)),
        "trace_dir": str(traces),
        "traces_ok": all(_trace_readable(traces, name) for name in TRACES),
    }
    problems = [
        name
        for name, ok in (
            ("state_dir_writable", checks["state_dir_writable"]),
            ("traces_ok", checks["traces_ok"]),
        )
        if not ok
    ]
    # Windows 的 ACL 与 POSIX 位不是一回事（chmod 只映射只读位），因此只在 POSIX 上判权限。
    if os.name == "posix" and checks["token_mode"] not in (None, "0600"):
        problems.append("token_mode")
    detail = {"checks": checks, "problems": problems}
    if problems:
        raise Result(DATA_ERROR, detail=detail, message="自检未通过：" + ", ".join(problems))
    return Result(SCHOOL_RECORDED, detail=detail, message="自检通过")


def _trace_readable(directory: Path, name: str) -> bool:
    try:
        read_trace(directory, name)
        return True
    except Result:
        return False


def _writable(directory: Path) -> bool:
    try:
        directory.mkdir(parents=True, exist_ok=True)
        probe = directory / ".write-probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _mode(path: Path) -> str | None:
    """权限字符串（如 `0600`）；文件不存在返回 None。

    必须自己格式化，不能用 `oct()`：`oct(0o600)` 是 `"0o600"`，
    与 `"0600"` 比较会永远不相等，`doctor` 于是把权限正确的 token 也报成问题。
    """
    if not path.exists():
        return None
    return f"{path.stat().st_mode & 0o777:04o}"


def cmd_login(args: argparse.Namespace, transport: Transport) -> Result:
    directory = state_dir(args.state_dir)
    token = args.token or os.environ.get(TOKEN_ENV)
    if not token:
        raise Result(NOT_LOGGED_IN, message="需要扫码登录：请设置 " + TOKEN_ENV + " 或传 --token")
    response = transport("POST", f"{base_url()}/login", {"token": token})
    new_token = str(response.get("token") or token)
    save_token(directory, new_token)
    return Result(SCHOOL_RECORDED, detail={"token_mode": _mode(token_path(directory))}, message="登录态已更新")


def cmd_gen(args: argparse.Namespace) -> Result:
    try:
        parsed = date.fromisoformat(args.date)
    except ValueError as exc:
        raise Result(DATA_ERROR, message=f"日期格式必须是 YYYY-MM-DD（收到 {args.date!r}）") from exc
    if parsed.isoformat() != args.date:  # 挡住 2027-1-1 这种 ISO 解析得过、账本却会多出一份的写法
        raise Result(DATA_ERROR, message=f"日期格式必须是 YYYY-MM-DD（收到 {args.date!r}）")
    traces = trace_dir(args.trace_dir)
    directory = state_dir(args.state_dir)
    trace = read_trace(traces, args.trace)
    distance = args.distance_m if args.distance_m is not None else trace_distance(trace)
    if distance <= 0:
        raise Result(DATA_ERROR, message="距离必须为正数（米）")
    if args.duration_s <= 0:
        raise Result(DATA_ERROR, message="时长必须为正数（秒）")
    conn = open_db(directory)
    try:
        conn.execute(
            "INSERT OR REPLACE INTO runs (run_date, trace, distance_m, duration_s, status, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (args.date, args.trace, distance, args.duration_s, ST_GENERATED, _now()),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM runs WHERE run_date = ? AND trace = ?", (args.date, args.trace)).fetchone()
    finally:
        conn.close()
    return Result(
        NOT_GENERATED,
        detail={"id": row["id"], "run_date": args.date, "trace": args.trace, "distance_m": distance},
        message=f"已生成待上传记录 #{row['id']}（{args.date} {args.trace} {distance}m），等待 push",
        exit=0,
    )


def cmd_push(args: argparse.Namespace, transport: Transport) -> Result:
    directory = state_dir(args.state_dir)
    token = load_token(directory)
    if not token:
        raise Result(NOT_LOGGED_IN)
    conn = open_db(directory)
    try:
        row = _pick(conn, args.id, statuses=(ST_GENERATED,))
        if row is None:
            if _pick(conn, args.id, statuses=(ST_PENDING_RECHECK,)) is not None:
                # 契约：已受理待确认时禁止重传，只能 verify / push --recheck-only。
                if not args.recheck_only:
                    raise Result(
                        UPLOAD_UNCONFIRMED,
                        detail={"id": _pick(conn, args.id, statuses=(ST_PENDING_RECHECK,))["id"]},
                        message="该记录处于「上传已受理，待学校确认」，禁止重复上传；用 verify 或 push --recheck-only 重查",
                    )
            else:
                raise Result(NOT_GENERATED)
        row = _pick(conn, args.id, statuses=(ST_PENDING_RECHECK,)) if args.recheck_only else row
        assert row is not None
        if not args.recheck_only:
            response = transport(
                "POST",
                f"{base_url()}/upload",
                {
                    "date": row["run_date"],
                    "distance_m": row["distance_m"],
                    "duration_s": row["duration_s"],
                    "trace": row["trace"],
                },
            )
            kind, platform_id, reason = classify_upload(response)
            if kind == "duplicate":
                _settle(conn, row["id"], ST_GENERATED, DUPLICATE, None)
                raise Result(DUPLICATE, detail={"id": row["id"]})
            if kind == "rejected":
                _settle(conn, row["id"], ST_GENERATED, REJECTED, reason)
                raise Result(REJECTED, detail={"id": row["id"], "reason": reason}, message=f"平台拒绝该记录：{reason}")
            _settle(conn, row["id"], ST_PENDING_RECHECK, None, platform_id)

        # 关键一步：上传成功不算成功，必须回查学校侧记录。
        seen = bool(transport("GET", f"{base_url()}/records", {"date": row["run_date"]}).get("has_record"))
        if seen:
            _settle(conn, row["id"], "school_recorded", SCHOOL_RECORDED, None)
            return Result(SCHOOL_RECORDED, detail={"id": row["id"]})
        _settle(conn, row["id"], ST_PENDING_RECHECK, UPLOAD_UNCONFIRMED, None)
        raise Result(UPLOAD_UNCONFIRMED, detail={"id": row["id"]})
    finally:
        conn.close()


def cmd_verify(args: argparse.Namespace, transport: Transport) -> Result:
    directory = state_dir(args.state_dir)
    if load_token(directory) is None:
        raise Result(NOT_LOGGED_IN)
    conn = open_db(directory)
    try:
        row = _pick(conn, args.id, statuses=(ST_PENDING_RECHECK, "school_recorded", ST_GENERATED))
        if row is None:
            raise Result(NOT_GENERATED)
        seen = bool(transport("GET", f"{base_url()}/records", {"date": row["run_date"]}).get("has_record"))
        if seen:
            _settle(conn, row["id"], "school_recorded", SCHOOL_RECORDED, None)
            return Result(SCHOOL_RECORDED, detail={"id": row["id"]})
        return Result(UPLOAD_UNCONFIRMED, detail={"id": row["id"]})
    finally:
        conn.close()


def _pick(conn: sqlite3.Connection, row_id: int | None, statuses: tuple[str, ...]) -> sqlite3.Row | None:
    placeholders = ",".join("?" for _ in statuses)
    if row_id is not None:
        return conn.execute(
            f"SELECT * FROM runs WHERE id = ? AND status IN ({placeholders}) ORDER BY id DESC LIMIT 1",
            (row_id, *statuses),
        ).fetchone()
    return conn.execute(
        f"SELECT * FROM runs WHERE status IN ({placeholders}) ORDER BY id DESC LIMIT 1", statuses
    ).fetchone()


def _settle(conn: sqlite3.Connection, row_id: int, status: str, code: int | None, platform_id: str | None) -> None:
    conn.execute(
        "UPDATE runs SET status = ?, code = ?, platform_id = COALESCE(?, platform_id), updated_at = ? WHERE id = ?",
        (status, code, platform_id, _now(), row_id),
    )
    conn.commit()


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


# --------------------------------------------------------------------- CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="swu lpt", description="步道乐跑手动上传（契约见 contracts/run-record-status-v1.json）"
    )
    parser.add_argument("--json", action="store_true", dest="as_json", help="输出 JSON 信封")
    parser.add_argument("--state-dir", dest="state_dir", help="账本与 token 目录（默认 ~/.local/state/swu-lpt）")
    parser.add_argument("--trace-dir", dest="trace_dir", help="轨迹目录（默认 deploy/lpt/traces）")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("doctor", help="离线自检：配置、轨迹与本地权限")
    login = sub.add_parser("login", help="写入/刷新微信登录态（过期时人工扫码）")
    login.add_argument("--token", help="登录令牌；缺省时读 " + TOKEN_ENV)
    gen = sub.add_parser("gen", help="按轨迹生成一条待上传记录")
    gen.add_argument("--date", default=date.today().isoformat(), help="记录日期 YYYY-MM-DD（默认今天）")
    gen.add_argument("--trace", default="first", help=f"轨迹名：{', '.join(TRACES)}")
    gen.add_argument("--duration-s", type=int, default=1800, help="时长（秒），默认 1800")
    gen.add_argument("--distance-m", type=int, help="距离（米）；缺省取轨迹里程")
    push = sub.add_parser("push", help="上传一条记录并立即回查学校侧")
    push.add_argument("--id", type=int, help="指定账本行；缺省取最近的待上传项")
    push.add_argument("--recheck-only", action="store_true", help="只回查，不上传")
    verify = sub.add_parser("verify", help="只回查学校侧有效记录")
    verify.add_argument("--id", type=int, help="指定账本行；缺省取最近一条")
    return parser


def run(argv: list[str] | None = None, transport: Transport | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    active = transport or http_transport
    try:
        if args.command == "doctor":
            result = cmd_doctor(args)
        elif args.command == "login":
            result = cmd_login(args, active)
        elif args.command == "gen":
            result = cmd_gen(args)
        elif args.command == "push":
            result = cmd_push(args, active)
        else:
            result = cmd_verify(args, active)
    except Result as outcome:  # 结论型失败：一行中文 + 契约退出码
        _emit(parser, args, outcome)
        return outcome.exit
    _emit(parser, args, result)
    return result.exit


def _emit(parser: argparse.ArgumentParser, args: argparse.Namespace, outcome: Result) -> None:
    stream = sys.stdout if outcome.exit == 0 else sys.stderr
    if args.as_json:
        print(
            json.dumps(
                {"command": args.command, "code": outcome.code, "message": outcome.message, **outcome.detail},
                ensure_ascii=False,
            ),
            file=stream,
        )
    else:
        suffix = ""
        if outcome.detail.get("id") is not None:
            suffix = f"（#{outcome.detail['id']}）"
        print(f"{args.command}: {outcome.message}{suffix}", file=stream)
    stream.flush()


if __name__ == "__main__":
    raise SystemExit(run())
