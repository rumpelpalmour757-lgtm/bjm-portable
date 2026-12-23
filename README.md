<p align="center">
  <img src="docs/images/logo.svg" alt="" width="76" height="76">
</p>

<h1 align="center">BJM 通用迁移包</h1>

<p align="center">
  <b>交给 AI 照着做的通用流程：Builder 做，Judge 核对，Manager 决定下一步，采纳由你定。</b>
</p>

<p align="center">
  <a href="#这是什么"><b>这是什么</b></a>
  &nbsp;·&nbsp;
  <a href="#交互展示台"><b>交互展示台</b></a>
  &nbsp;·&nbsp;
  <a href="#开始一个任务"><b>开始一个任务</b></a>
  &nbsp;·&nbsp;
  <a href="#按任务找入口"><b>按任务找入口</b></a>
  &nbsp;·&nbsp;
  <a href="#可选的本地核验"><b>本地核验</b></a>
  &nbsp;·&nbsp;
  <a href="references/bjm-v3.2.md"><b>完整协议</b></a>
  &nbsp;·&nbsp;
  <a href="#相关项目与许可"><b>相关项目</b></a>
</p>

<p align="center">
  <a href="CHANGELOG.md"><img alt="版本 v1.14.0" src="docs/images/home/badge-version.svg" width="93" height="26"></a>
  <a href="references/bjm-v3.2.md"><img alt="协议 BJM v3.2" src="docs/images/home/badge-protocol.svg" width="111" height="26"></a>
  <a href="references/methods.md"><img alt="工程模块 26 个" src="docs/images/home/badge-modules.svg" width="113" height="26"></a>
  <a href="#可选的本地核验"><img alt="测试 BJM 69 项、图执行器 128 项" src="docs/images/home/badge-tests.svg" width="115" height="26"></a>
  <a href="graph-runtime/README.md"><img alt="图执行器需要 Python 3.10+" src="docs/images/home/badge-python.svg" width="106" height="26"></a>
  <a href="LICENSE"><img alt="许可 MIT" src="docs/images/home/badge-license.svg" width="79" height="26"></a>
</p>

<p align="center">
  <a href="https://rumpelpalmour757-lgtm.github.io/bjm-portable/"><img alt="打开交互展示台（GitHub Pages）" src="docs/images/home/cta-showcase.svg" width="151" height="38"></a>
  <a href="https://github.com/rumpelpalmour757-lgtm/bjm-portable/releases"><img alt="前往 GitHub Releases（v1.14.0）" src="docs/images/home/cta-download.svg" width="196" height="38"></a>
  <a href="SKILL.md"><img alt="从入口文件 SKILL.md 开始" src="docs/images/home/cta-skill.svg" width="167" height="38"></a>
</p>

![BJM 的主流程：明确交付和依据，Builder 产出，Judge 用原始要求、实际证据和当前成果核对，Manager 放行、重查、返修（初稿后默认最多三次）或停下，用户决定采不采纳；复杂任务保存检查点，断了能接着做](docs/images/bjm-loop.svg)

## 这是什么

BJM 是一套能随项目迁移的 AI 智能体工作流。你提供任务和材料，AI 按原始要求核对结果。排版文档时可以逐项核对内容，做研究时可以记录哪些结论还缺证据。

## 交互展示台

无需安装 Python，可直接打开 [线上交互展示台（GitHub Pages）](https://rumpelpalmour757-lgtm.github.io/bjm-portable/)，或在下载完整包后离线双击 [docs/index.html](docs/index.html)（零外部依赖、支持明暗双主题）：

- **主循环拆解**：点击 01–05 步查看交付依据、Builder、Judge、Manager 四态裁决与用户采纳边界。
- **九种意图路由器**：按 9 种任务意图与 7 类领域实时生成起手提示词与 `scripts/workflow.py route` 命令，支持一键复制。
- **26 个工程模块与检查点演示**：按分类检索随包工程模块，并交互演示材料换版触发 `RECHECK` 的判断过程。

## 开始一个任务

把 [SKILL.md](SKILL.md) 的内容、要处理的材料和要求一起交给你用的 AI。单文件就能当提示词用，无需安装 Python。例如手头有两版报告，可以这样说：

```text
用 BJM 核对附件里的原稿和排版稿，检查标题顺序、表格数值和脚注是否一致。
交一张差异表，标明两边的位置，保留两份原文件。
```

这次交付的是差异表。读不到的脚注应列为待核项。普通任务可以由同一个 AI 自查，要求独立审查时，可另开会话，把原始要求、材料和待审成果交给审查者。

需要完整协议、工程模块或脚本时，克隆仓库或解压完整包，把整个 `bjm-portable/` 目录带到项目中。使用支持技能的工具时，按该工具的方式载入这个目录。

<a name="它属于哪一类工程"></a>
<a name="包内入口"></a>
<a name="包内组件"></a>

## 按任务找入口

BJM 的协议规定如何交付和验收。本地脚本用于核对证据，图执行器可以调度并行任务和恢复进度。

| 想做什么 | 从这里开始 |
| --- | --- |
| 确定交付和验收条件，例如只审查、修故障或保真排版 | [工作流入口与九种任务意图](SKILL.md) |
| 决定何时放行、返修或恢复上次的任务 | [BJM v3.2 完整协议](references/bjm-v3.2.md)，§5 讲验收，§9.7 讲恢复，§11 讲规则冲突和授权 |
| 为软件、研究、文档等任务选择核验方法 | [领域方法与 26 个工程模块](references/methods.md) |
| 输入检查点，判断哪些证据仍适用于当前版本 | [本地核验脚本](references/runtime.md) |
| 匿名比较两版成果，核对收回的选票 | [匿名对照与收票](references/blind-review.md) |
| 并行执行任务，用 SQLite 保存进度和审批记录 | [图执行器与本地演示](graph-runtime/README.md) |
| 排查 Agent 误报完成、重复重试或中断后无法续跑 | [Agent 执行流程加固](.agents/skills/stabilize-agent-harness/SKILL.md) |

<a name="能给人带来什么"></a>

初稿之后默认最多返修三次，也可由你指定上限。材料换版时，Judge 重新核对受影响的部分。审查记录、你的采纳决定和对外发布分别记录。

## 可选的本地核验

在解压后的包目录或仓库根目录运行以下命令。两条命令只读输入，使用 Python 标准库。系统命令为 `python3` 时可替换 `python`。

```bash
python scripts/workflow.py route --intent format --domain documents
python scripts/workflow.py evaluate examples/checkpoint.json
```

第一条列出文档保真排版的建议检查。第二条会返回 `RECHECK`，因为示例的来源换了版本，需要重做保真审查，已有的格式检查仍然有效。

<a name="可选的图执行器"></a>

想看中断后如何恢复，可用 Python 3.10 或更新版本运行 `python -B graph-runtime/demo.py`（Linux/macOS 可用 `python3`）。本地演示模拟两章联审，可以看到其中一支失败后如何补跑，以及稿件变化后旧审批如何失效。图执行器 `v0.2.0` 起除 Claude Code（`--claude`）外还支持 Codex CLI（`--codex`）只读审稿节点、预算（`--max-cost-usd`）与运行超时/信号清理护栏（`--run-timeout` / `SIGINT` / `SIGTERM`），以及 `approve`/`reject` 审核者与理由记录。`v0.2.1` 改了预算漏算、中断后丢结果、Codex 在当前目录启动等问题，并写明预算管不到什么、“跨模型”核对到哪一步、发给 Codex 的是什么。`v0.2.2` 让大图的调度更快，并修掉几种会让整次运行卡住的问题（`inputs.operation` 写成列表或对象，自己写的处理函数里调用 `sys.exit()` 等）。[图执行器 v0.2.2 用法](graph-runtime/README.md)

v1.14.0（协议宪法 `BJM-AIC-1.3` / 内置 Agent Skills `0.6.19` / 图执行器 `v0.2.2`）让图执行器调度大图更快，修掉几处会让运行卡住的毛病，匿名对照脚本能认出 JSON 里转义过的标记，并多了一份排查 Agent 执行流程的技能。改动后在 Linux 本地用 Python 3.10、3.11、3.12、3.13 各跑过一遍主套件 69 项和图执行器 128 项，全过、0 跳过，`demo.py` 跑通。提交 `cb07ac9` 在 [GitHub Actions](https://github.com/rumpelpalmour757-lgtm/bjm-portable/actions/runs/51268226142)上四个作业均成功：Ubuntu（Python 3.10 / 3.12 / 3.13）各通过主套件 69 项和图执行器 128 项，0 跳过；Windows Server 2025（Python 3.12）主套件 69 项跳过 1 项，图执行器 128 项跳过 14 项，其余通过。那以后只改了说明文字和一项测试。**Windows 上跳过的测试所覆盖的行为和 macOS 未验证**。上一版 v1.13.1 的提交 `960eeed` 在 [GitHub Actions](https://github.com/rumpelpalmour757-lgtm/bjm-portable/actions/runs/47111987846)上四个作业均成功：Ubuntu（Python 3.10 / 3.12 / 3.13）各通过主套件 53 项和图执行器 85 项；Windows Server 2025（Python 3.12）主套件 53 项跳过 1 项，图执行器 85 项跳过 14 项，其余通过。Claude Code 与 Codex CLI 接入均使用本地模拟 CLI 测试。这一版的测试和复核由 AI 模型的实例完成，复核用的是和改动作者同一个模型的新实例，不是独立第三方评审。**真实付费模型调用、真实 Codex 沙箱的读取范围、macOS，以及采用 BJM 前后的交付质量差异尚未验证。**[版本与验证记录](CHANGELOG.md)

<a name="和另外两个仓库的关系"></a>
<a name="获取和许可"></a>

## 相关项目与许可

各版本的完整 ZIP 和发布说明见 [Releases](https://github.com/rumpelpalmour757-lgtm/bjm-portable/releases)。

- [小说写作工坊](https://github.com/rumpelpalmour757-lgtm/novel-workshop)（[展示台](https://rumpelpalmour757-lgtm.github.io/novel-workshop/)）用于中文小说的开书、续写、改稿和审稿。工坊把早期 BJM 的起草、审查与有限修订改编成了小说工作流，可独立使用。
- [AI 协作宪法](https://github.com/rumpelpalmour757-lgtm/rule-conflict-constitution)（[展示台](https://rumpelpalmour757-lgtm.github.io/rule-conflict-constitution/)）提供独立的规则冲突裁决方法和登记模板。BJM 内部的授权和冲突按本包协议 §11 处理。
- [跨平台网络隐私与本机环境工具包](https://github.com/rumpelpalmour757-lgtm/cross-platform-privacy-environment-kit)（[展示台](https://rumpelpalmour757-lgtm.github.io/cross-platform-privacy-environment-kit/)）提供只读环境体检、跨端路由规则生成、Windows 防泄漏护盾与离线交互工作台。

作者为 Celeste。各版改动多由 AI 协助整理与合并，哪一版改了什么、验证到哪一步见[版本记录](CHANGELOG.md)。本项目使用 [MIT 许可](LICENSE)。随包提供的工程模块来自 Addy Osmani 的 Agent Skills，使用其自身的 MIT 许可。[第三方来源与许可](THIRD-PARTY-NOTICES.md)
