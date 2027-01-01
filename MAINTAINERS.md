# 维护与项目归属

## 维护者

`campus-tools-swu/campus-tools` 由 [MatchAll（@matchallcode）](https://github.com/matchallcode) 独立维护。

- 权威仓库：<https://github.com/campus-tools-swu/campus-tools>
- Issue：<https://github.com/campus-tools-swu/campus-tools/issues>
- Pull Request：<https://github.com/campus-tools-swu/campus-tools/pulls>

本仓库源自 [Sorynthia/swu-checkin](https://github.com/Sorynthia/swu-checkin)。原项目及其作者继续按 MIT 许可证获得署名。独立维护表示本 fork 有自己的路线、审查、发布、部署说明和支持边界，并不表示 fork 维护者是上游代码的原始作者。

## 支持边界

维护者接受针对当前 `main` 以及本仓库明确发布 commit 的问题报告和贡献。上游更新可能在审阅后按需引入，但不承诺自动或即时同步。

本 fork 特有的问题应在当前仓库报告，不应转交上游作者。报告应包含 commit SHA、运行方式、稳定状态码和已脱敏的结构诊断。不得附上账号、密码、验证码、token、ticket、OAuth state/code、完整回调 URL、宿舍地址、坐标或原始 API 响应。

定位伪造、反检测、凭据收集、认证绕过或削弱可信主机/回调校验的改动不在项目范围内。

## 版本与交付渠道

- 当前源码面向 **v4.0.0** 发行系列（Rust 原生 CLI 与桌面），另含 v4 瑞数 WAF 适配（`deploy/ruishu/ruishu.py`，可选并行方案）；软件开发者和发行者统一为 MatchAll。仓库名、包名与原有签名身份保持连续；原始 MIT 版权与第三方署名保留。说明见 [v4.0.0](docs/releases/v4.0.0.md)。
- macOS 附件继续为 ad-hoc 签名、未公证预览。Windows 尚未获得 Authenticode 签名。Android 手动客户端与模拟器通路已于 2027-01-01 弃用；最后一个 APK（`SWUCheckin-2.0.3-android.apk`）在 v3.1.1 发布页保留，v4.0.0 起发行包已不含 Android 资产。
- 原生平台 Actions artifacts 保留 14 天；旧 tag 和 Release 资产不随 main 更新。各版本证据以对应来源与实际文件为准。

Release 工作流在 PR/手动运行时只读预检同一源码的 Python 和原生平台包，不读取发行密钥。仅 v* tag push 可创建发行：数字版本必须匹配，commit 必须已在 main，所有构建和暂存门禁成功，拒绝覆盖已有版本。[tool.swu-checkin.release] 明确渠道；prerelease 创建非 latest 预发布，stable 先创建草稿。维护者随后加入同源持久签名 Android APK、证书和验收报告，验证完整资产与哈希后才公开草稿并设为 latest。签名私钥和任何密码不属于发行资产，离机备份采用独立密码保护的 PKCS12，不依赖原电脑 DPAPI。

## 项目性质

这是非官方社区项目，与西南大学、钉钉或原上游作者不存在隶属、背书或运营关系。学校 API 和认证页面可能随时变化，每个部署实例仍由其运行者自行负责。

仓库现属于组织 **`campus-tools-swu`**：2027-01-01 由 `matchallcode/swu-checkin` transfer 并改名为 `campus-tools`，同时并入原 `swu-cli`、`swu-happyrun` 与同学的 `rebornnight/run-helper`，四仓合一、全部公开；旧地址与旧 release 链接 301 可用，目录职责见 [仓库布局](docs/repository-layout.md)。

## 许可证与署名

MatchAll 自有源码、原创应用标志和界面线条图标和新的原创代码贡献采用 MatchAll 非商业源码共享许可 1.0。上游代码保留 MIT 许可及原作者署名。两份许可全文均见 [LICENSE](LICENSE)。`py/runhelper/` 来自同学的 [rebornnight/run-helper](https://github.com/rebornnight/run-helper)（MIT，`Copyright (c) 2026`），归属、导入方式与移植计划见 [UPSTREAM.md](py/runhelper/UPSTREAM.md)；`deploy/xgdt/` vendored 的 [Sorynthia/swu-checkin](https://github.com/Sorynthia/swu-checkin) 同样保留 MIT 署名。`rust/cli/`（原 `swu-cli`）则是 **AGPL-3.0**（`rust/cli/LICENSE`）。因此本仓库同时存在 MatchAll 非商业许可、AGPL-3.0 与 MIT 三份许可文本，**根 `LICENSE` 不代表整个仓库**，再分发时按 [仓库布局](docs/repository-layout.md) 的许可表逐目录判定。
