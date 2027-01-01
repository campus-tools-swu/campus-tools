# 已删除源仓的存档

四仓合一后，源仓里的**非代码资产**（issue 讨论、未合并分支）不会随 `git merge` 进本仓，
而 GitHub 删除仓库**不留重定向**，所以在删除前把它们导出到这里。

| 文件 | 来源 | 内容 |
| --- | --- | --- |
| `swu-cli-issues.md` | `matchallcode/swu-cli`（AGPL-3.0，代码 → `rust/cli/`） | 1 个 issue（全文 + 评论）、8 个 PR 索引 |
| `swu-happyrun-issues.md` | `matchallcode/swu-happyrun`（代码 → `py/happyrun/`） | 29 个 issue（全文 + 评论）、96 个 PR 索引 |
| `swu-happyrun-prs/*.patch` | 同上 | 删除时仍处于 open 的 6 个 PR 的完整 diff |

## 说明

- **已合并 PR 的代码在本仓历史里**（`git log -- py/happyrun`、`git log -- rust/cli`），所以它们的正文不重复导出，只留索引表。
- **未合并的 6 个 PR 不在本仓历史里**：导入用的是 `git filter-repo --to-subdirectory-filter` + 只合并 `main`，其它分支没有并入。因此它们的 diff 以 patch 保存，路径是**旧仓路径**（如 `src/swu_happyrun/...`），要复用需按 `py/happyrun/` 前缀重放（`git apply -p2 --directory=py/happyrun`）。
- 这些 PR 多数属已弃用的 MuMu / Android 路线（决策见 [仓库布局](../repository-layout.md)），保留是为了「需要时能翻出来」，不代表待办。
- 导出时间 2027-01-01，导出者为组织 `campus-tools-swu`。
