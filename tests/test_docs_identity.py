"""仓库身份与文档链接的防漂移测试。

2027-01-01 四仓合一（`matchallcode/swu-checkin` → `campus-tools-swu/campus-tools`）之后，
活文档必须指向新仓，并把新增的「仓库布局 / 状态契约」两节留在导航里。
历史归档（`docs/releases/`、`docs/superpowers/`）与三个导入项目（`rust/`、`py/`）
保留当时的仓名，不参与断言。
"""

from __future__ import annotations

import datetime as dt
import pathlib
import re

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]

# 旧仓名的 **URL 形态** 才是运维风险（badge、下载、workflow 引用、AI Agent 照抄）；
# 正文里以反引号交代的「由 matchallcode/swu-checkin transfer 改名」是必要历史，允许保留。
OLD_REPO_URLS = tuple(f"github.com/{owner}/swu-checkin" for owner in ("matchallcode", "Maximora-byte"))
NEW_REPO = "campus-tools-swu/campus-tools"

# 历史记录与被并入项目的自有文档：不参与本仓库的身份断言。
HISTORICAL_PREFIXES = ("docs/releases/", "docs/superpowers/", "docs/archive/", "deploy/xgdt/")
IMPORTED_PREFIXES = ("rust/", "py/")
SKIP_DIRS = {".git", "node_modules", ".venv", "target", "__pycache__", ".mypy_cache", ".pytest_cache"}
IDENTITY_SUFFIXES = {".md", ".txt", ".yml", ".yaml", ".service", ".rs", ".py", ".toml", ".sh"}

_LINK_RE = re.compile(r"\[[^\]]*\]\(([^)\s]+)")


def _rel(path: pathlib.Path) -> str:
    return path.relative_to(REPO).as_posix()


def _living_files(suffixes: set[str] | None = None) -> list[pathlib.Path]:
    allowed = IDENTITY_SUFFIXES if suffixes is None else suffixes
    found: list[pathlib.Path] = []
    for path in sorted(REPO.rglob("*")):
        if not path.is_file() or path.suffix not in allowed:
            continue
        if any(part in SKIP_DIRS for part in path.relative_to(REPO).parts):
            continue
        rel = _rel(path)
        if rel.startswith(HISTORICAL_PREFIXES) or rel.startswith(IMPORTED_PREFIXES):
            continue
        found.append(path)
    return found


def test_living_files_do_not_mention_the_old_repo_name() -> None:
    offenders = [
        _rel(path)
        for path in _living_files()
        if any(old in path.read_text(encoding="utf-8", errors="ignore") for old in OLD_REPO_URLS)
    ]
    assert offenders == [], f"活文档仍链接旧仓：{offenders}"


def test_transfer_provenance_is_recorded_once_each() -> None:
    """改名这件事必须在 README 与 MAINTAINERS 里留下出处，但不再出现旧链接。"""
    for name in ("README.md", "MAINTAINERS.md"):
        text = (REPO / name).read_text(encoding="utf-8")
        assert "matchallcode/swu-checkin" in text, f"{name} 应记录 transfer 来源"
        assert text.count("matchallcode/swu-checkin") == 1, f"{name} 里旧仓名只应作为出处出现一次"


def test_readme_announces_the_suite_and_links_the_new_sections() -> None:
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert NEW_REPO in readme
    assert "校园工具集" in readme, "README 标题应说明这是一个工具集单仓，而不只是查寝脚本"
    for target in ("docs/repository-layout.md", "contracts/README.md"):
        assert f"({target})" in readme, f"README 文档导航缺少 {target}"
        assert (REPO / target).is_file()


def test_docs_center_links_layout_and_contracts() -> None:
    center = (REPO / "docs" / "README.md").read_text(encoding="utf-8")
    assert "(repository-layout.md)" in center
    assert "(../contracts/README.md)" in center


def test_docs_review_date_is_after_the_merge() -> None:
    center = (REPO / "docs" / "README.md").read_text(encoding="utf-8")
    match = re.search(r"文档核对日期[：:]\s*(\d{4})-(\d{2})-(\d{2})", center)
    assert match is not None, "docs/README.md 缺少「文档核对日期」"
    reviewed = dt.date(*(int(part) for part in match.groups()))
    assert reviewed >= dt.date(2027, 1, 1), f"文档核对日期过旧：{reviewed}"


def test_imported_directories_exist_as_documented() -> None:
    for directory in ("rust/cli", "py/happyrun", "py/runhelper", "contracts", "crates"):
        assert (REPO / directory).is_dir(), f"文档声明的目录缺失：{directory}/"
    assert (REPO / "py" / "runhelper" / "UPSTREAM.md").is_file()
    assert (REPO / "py" / "runhelper" / "LICENSE").is_file(), "MIT 上游必须随目录保留 LICENSE"


def test_living_markdown_has_no_broken_relative_links() -> None:
    broken: list[str] = []
    for path in _living_files({".md"}):
        for match in _LINK_RE.finditer(path.read_text(encoding="utf-8")):
            target = match.group(1).split("#", 1)[0]
            if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                continue
            if not (path.parent / target).resolve().exists():
                broken.append(f"{_rel(path)} -> {match.group(1)}")
    assert broken == [], f"相对链接断链：{broken}"


def test_deleted_repos_have_archives() -> None:
    """删除源仓的前提：非代码资产已导出，且未合并 PR 的 patch 非空。"""
    archive = REPO / "docs" / "archive"
    for name in ("README.md", "swu-cli-issues.md", "swu-happyrun-issues.md"):
        assert (archive / name).is_file() and (archive / name).stat().st_size > 500
    patches = sorted((archive / "swu-happyrun-prs").glob("*.patch"))
    assert len(patches) == 6, [p.name for p in patches]
    assert all(p.stat().st_size > 1000 for p in patches)
    # 存档里必须还能查出那条「swu-cli 仍打退役 of 网关」的记录
    assert "of 网关" in (archive / "swu-cli-issues.md").read_text(encoding="utf-8")
    # 存档自己要说清当前状态与重放方式：-p1（不是 -p2，会多剥一层目录）+ --3way（main 已漂移）
    readme = (archive / "README.md").read_text(encoding="utf-8")
    assert "归档" in readme and "delete_repo" in readme, "存档必须写明源仓当前是归档还是已删除"
    assert "-p1 --directory=py/happyrun" in readme


def test_per_directory_licenses_are_declared() -> None:
    """单仓并存多种许可：文档必须逐目录交代，且许可文本要随目录存在。"""
    doc = (REPO / "docs" / "repository-layout.md").read_text(encoding="utf-8")
    assert "AGPL-3.0" in doc and "不代表整个仓库" in doc

    cli_license = (REPO / "rust" / "cli" / "LICENSE").read_text(encoding="utf-8", errors="ignore")
    assert "AFFERO" in cli_license[:4000].upper()
    helper_license = (REPO / "py" / "runhelper" / "LICENSE").read_text(encoding="utf-8", errors="ignore")
    assert "MIT License" in helper_license[:200]
    # happyrun 没有独立 LICENSE，必须由文档显式说明它随根许可
    assert not (REPO / "py" / "happyrun" / "LICENSE").exists()
    assert "无独立 LICENSE" in doc


def test_org_inventory_is_documented() -> None:
    doc = (REPO / "docs" / "repository-layout.md").read_text(encoding="utf-8")
    for repo in ("swu-notice", "swu-busmini", "swu-computerscience"):
        assert f"campus-tools-swu/{repo}" in doc, f"组织清单缺少 {repo}"


@pytest.mark.parametrize("name", ["checkin-status-v1.json", "run-record-status-v1.json"])
def test_contract_files_exist_and_layout_doc_flags_ci_gap(name: str) -> None:
    doc = (REPO / "docs" / "repository-layout.md").read_text(encoding="utf-8")
    assert (REPO / "contracts" / name).is_file()
    assert "## CI 覆盖" in doc, "仓库布局必须写明导入项目的 CI 覆盖方式"


def test_v4_one_shot_installer_and_its_requirements_exist() -> None:
    """v4 线的一键安装脚本与它引用的依赖清单都必须在仓库里。

    2026-12-30 部署 v4 时，`requirements-v4.txt` 只写在服务器 `/opt/swu-checkin-v4/`，
    而脚本与 `DEPLOYMENT.md` 都在引用它——仓库与 `v4.0.0` tag 里都没有这个文件，
    「一键安装」当时其实是断的。这条测试钉住三者不再各说各话。
    """
    script = REPO / "deploy" / "ruishu" / "install-v4-server.sh"
    text = script.read_text(encoding="utf-8")
    assert text.startswith("#!/bin/bash")
    assert script.stat().st_mode & 0o111, "install-v4-server.sh 需要可执行位"
    assert "swu-checkin-v4.timer" in text and "systemd-analyze verify" in text

    requirements = REPO / "deploy" / "ruishu" / "requirements-v4.txt"
    assert f'"${{raw_url}}/deploy/ruishu/{requirements.name}"' in text, "脚本必须抓仓库里的那份依赖清单"

    pins = {ln.split("==")[0].strip() for ln in requirements.read_text(encoding="utf-8").splitlines() if "==" in ln}
    assert {"playwright", "opencv-python-headless", "numpy", "ddddocr", "onnxruntime"} <= pins

    deployment = (REPO / "DEPLOYMENT.md").read_text(encoding="utf-8")
    assert "deploy/ruishu/requirements-v4.txt" in deployment
    assert "install-v4-server.sh" in deployment


def test_readme_explains_how_both_jobs_are_used() -> None:
    """README 必须让新人知道两件事各自怎么干、看什么算成功。"""
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "## 这个仓库现在干两件事" in readme
    assert readme.count("**看什么算成功**") == 2, "打卡与乐跑各自都要写明成功判据"
    assert "py -3 deploy\\lpt\\lpt.py" in readme, "Windows 的乐跑写法必须出现"
    assert "install-v4-server.sh" in readme and "swu-checkin-v4.timer" in readme


def test_agent_prompts_cover_both_jobs_on_both_platforms() -> None:
    """Agent 提示词必须覆盖两件事：打卡（Linux / Windows / macOS）与乐跑（Unix 类 + Windows）。"""
    doc = (REPO / "docs" / "agent-deployment.md").read_text(encoding="utf-8")
    assert "## 场景七：步道乐跑首次上线验收（Linux / macOS）" in doc
    assert "## 场景八：步道乐跑在 Windows 10/11 上跑" in doc
    assert "py -3 deploy\\lpt\\lpt.py" in doc, "Windows 提示词必须给可用的解释器写法"
    assert "upload_unconfirmed" in doc and "禁止重传" in doc, "乐跑最容易做错的事必须写进提示词"
    assert "install-v4-server.sh" in doc, "场景六必须给出一键脚本入口"

    block = doc.split("## 场景六")[1].split("## 场景七")[0]
    numbers = [int(line.split(".", 1)[0]) for line in block.splitlines() if re.match(r"^\d+\. ", line)]
    assert numbers == sorted(set(numbers)), f"场景六的步骤编号必须递增且不重复，实际 {numbers}"


# 活文档只讲当前版本（v4.0.0）。旧版（末代 Python `v2.4.1`、`v3.x`）的叙述留在
# `docs/releases/` 与 `docs/archive/` 里；活文档最多留一条带存档标记的指针，
# 不再讲「从旧版升级」「无缝升级」这类迁移故事——那是 v3.0.0 时代的事。
LEGACY_NARRATIVE_BANNED = ("无缝升级", "从旧 Python", "Python → Rust", "已全面切换", "回滚至 Python")
LEGACY_NARRATIVE_EXEMPT = ("docs/android-client.md", "docs/android-feasibility.md")
ARCHIVE_MARKERS = ("releases", "archive", "归档", "历史")


def test_python_era_windows_guide_lives_in_the_archive() -> None:
    """末代 Python + `uv` 时代的 Windows 脚本指南已挪进 `docs/archive/`，`docs/` 顶层不留旧版入口。"""
    assert (REPO / "docs" / "archive" / "windows-python.md").is_file()
    assert not (REPO / "docs" / "windows.md").exists(), "旧版 Windows 脚本指南应在 docs/archive/ 里，而不是活文档"
    archive_readme = (REPO / "docs" / "archive" / "README.md").read_text(encoding="utf-8")
    assert "windows-python.md" in archive_readme, "存档索引要交代这份归档文档的来历"


def test_live_docs_stop_narrating_the_python_era() -> None:
    offenders = [
        f"{_rel(path)}: {phrase}"
        for path in _living_files({".md"})
        if _rel(path) not in LEGACY_NARRATIVE_EXEMPT
        for phrase in LEGACY_NARRATIVE_BANNED
        if phrase in path.read_text(encoding="utf-8", errors="ignore")
    ]
    assert offenders == [], f"活文档还在讲旧版故事：{offenders}"


def test_legacy_version_numbers_only_appear_next_to_an_archive_marker() -> None:
    """提到 `v2.4.1` 的那一行必须同时交代它是存档/归档，否则就是漏删的旧版表述。"""
    offenders = [
        f"{_rel(path)}:{lineno}"
        for path in _living_files({".md"})
        if _rel(path) not in LEGACY_NARRATIVE_EXEMPT
        for lineno, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), 1)
        if "v2.4.1" in line and not any(marker in line for marker in ARCHIVE_MARKERS)
    ]
    assert offenders == [], f"旧版号缺少存档标记：{offenders}"


def test_tac_failure_is_documented_as_the_adapter_records_it() -> None:
    """v4 适配器把「TAC 没过」记成 `4` + `滑块校验失败`，上限来自 `SWUDK_TAC_MAX_ATTEMPTS`。

    2027-01-01 首跑当晚核对：文档写的是「记 `3` / 12 轮」，而 `status.json` 里是
    `21:30:12 code 4 滑块校验失败`（15 次换图全被 `基础校验失败` 挡回）。测试直接把
    次数默认值与终态从适配器源码里读出来，文档再漂就对不上。
    """
    source = (REPO / "deploy" / "ruishu" / "ruishu.py").read_text(encoding="utf-8")
    match = re.search(r'SWUDK_TAC_MAX_ATTEMPTS",\s*"(\d+)"', source)
    assert match is not None, "读不到适配器里 TAC 次数上限的默认值"
    attempts = match.group(1)
    assert 'finish(DATA_ERROR, "滑块校验失败", DATA_ERROR)' in source, "TAC 未通过的终态变了，请同步文档"

    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert f"最多 {attempts} 次" in readme, f"README 要写清 TAC 换图上限（实际 {attempts} 次）"
    assert "滑块校验失败" in readme, "README 要写清 TAC 未通过时记录的消息"
    for rel in ("README.md", "DEPLOYMENT.md", "docs/agent-deployment.md"):
        assert "12 轮" not in (REPO / rel).read_text(encoding="utf-8"), f"{rel} 还写着 TAC 12 轮"


def test_docs_teach_the_canonical_message_rule() -> None:
    """文档要写清：`status.json` 记的是契约规范消息，细节只在 journal。

    2027-01-01 的教训是文档把 journal 里的细节串（`滑块校验失败`）当成状态文件里的
    消息来写，读者据此排查却发现文件里根本没有那串字。
    """
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    assert "网络错误或数据异常" in readme, "README 要用契约里的规范消息解释记 `4`"

    waf = (REPO / "docs" / "ruishu-waf.md").read_text(encoding="utf-8")
    assert "规范消息" in waf and "contracts/checkin-status-v1.json" in waf, "必须写明规范消息这条硬约束"
