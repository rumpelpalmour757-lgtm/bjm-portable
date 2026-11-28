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
  <a href="#能给人带来什么"><b>能带来什么</b></a>
  &nbsp;·&nbsp;
  <a href="#它属于哪一类工程"><b>属于哪类工程</b></a>
  &nbsp;·&nbsp;
  <a href="#开始一个任务"><b>开始一个任务</b></a>
  &nbsp;·&nbsp;
  <a href="#获取和许可"><b>下载</b></a>
  &nbsp;·&nbsp;
  <a href="references/bjm-v3.2.md"><b>完整协议</b></a>
</p>

<p align="center">
  <a href="https://github.com/rumpelpalmour757-lgtm/bjm-portable/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/rumpelpalmour757-lgtm/bjm-portable?style=flat-square&color=23766A&logo=github&logoColor=white&label=Stars"></a>
  <a href="CHANGELOG.md"><img alt="版本 v1.12.1" src="https://img.shields.io/badge/%E7%89%88%E6%9C%AC-v1.12.1-1F2A44?style=flat-square"></a>
  <a href="references/bjm-v3.2.md"><img alt="协议 BJM v3.2" src="https://img.shields.io/badge/%E5%8D%8F%E8%AE%AE-BJM%20v3.2-1F2A44?style=flat-square"></a>
  <a href="references/methods.md"><img alt="工程模块 26 个" src="https://img.shields.io/badge/%E5%B7%A5%E7%A8%8B%E6%A8%A1%E5%9D%97-26%20%E4%B8%AA-1F2A44?style=flat-square"></a>
  <a href="#可选的本地核验"><img alt="测试 BJM 36 项、匿名对照材料 12 项、收票 5 项、图执行器 41 项" src="https://img.shields.io/badge/%E6%B5%8B%E8%AF%95-36%20%2B%2012%20%2B%205%20%2B%2041%20%E9%A1%B9-1F2A44?style=flat-square"></a>
  <a href="graph-runtime/README.md"><img alt="图执行器需要 Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-1F2A44?style=flat-square"></a>
  <a href="LICENSE"><img alt="许可 MIT" src="https://img.shields.io/badge/%E8%AE%B8%E5%8F%AF-MIT-1F2A44?style=flat-square"></a>
</p>

<p align="center">
  <a href="https://github.com/rumpelpalmour757-lgtm/bjm-portable/releases/download/v1.12.1/bjm-portable-v1.12.1.zip"><img alt="下载完整包（v1.12.1）" src="https://img.shields.io/badge/%E4%B8%8B%E8%BD%BD%E5%AE%8C%E6%95%B4%E5%8C%85-23766A?style=for-the-badge"></a>
  <a href="SKILL.md"><img alt="从入口文件 SKILL.md 开始" src="https://img.shields.io/badge/%E4%BB%8E%E5%85%A5%E5%8F%A3%E6%96%87%E4%BB%B6%E5%BC%80%E5%A7%8B-1F2A44?style=for-the-badge"></a>
</p>

![BJM 的主流程：明确交付和依据，Builder 产出，Judge 用原始要求、实际证据和当前成果核对，Manager 放行、重查、返修（初稿后默认最多三次）或停下，用户决定采不采纳；复杂任务保存检查点，断了能接着做](docs/images/bjm-loop.svg)

## 这是什么

BJM 是一套能随项目迁移的 AI 智能体工作流。你提供任务和材料，AI 按原始要求核对结果。排版文档时可以逐项核对内容，做研究时可以记录哪些结论还缺证据。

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

想看中断后如何恢复，可用 Python 3.10 或更新版本运行 `python3 -B graph-runtime/demo.py`。本地演示模拟两章联审，可以看到其中一支失败后如何补跑，以及稿件变化后旧审批如何失效。实际使用 Claude Code 审稿需要另行安装并显式启用 `run --claude`。[图执行器用法](graph-runtime/README.md)

v1.12.1 的发布测试在 Linux 上用 Python 3.11、3.12、3.13 跑过，涵盖 53 项工作流、匿名对照及收票测试，以及 41 项图执行器测试。Claude Code 接入使用模拟程序测试。真实模型调用、Windows、macOS，以及采用 BJM 前后的交付质量差异尚未验证。[版本与验证记录](CHANGELOG.md)

<a name="和另外两个仓库的关系"></a>
<a name="获取和许可"></a>

## 相关项目与许可

各版本的完整 ZIP 和发布说明见 [Releases](https://github.com/rumpelpalmour757-lgtm/bjm-portable/releases)。

- [小说写作工坊](https://github.com/rumpelpalmour757-lgtm/novel-workshop)用于中文小说的开书、续写、改稿和审稿。工坊把早期 BJM 的起草、审查与有限修订改编成了小说工作流，可独立使用。
- [AI 协作宪法](https://github.com/rumpelpalmour757-lgtm/rule-conflict-constitution)提供独立的规则冲突裁决方法和登记模板。BJM 内部的授权和冲突按本包协议 §11 处理。

作者为 Celeste，历次由 Claude 协助整理与合并的改动见[版本记录](CHANGELOG.md)。本项目使用 [MIT 许可](LICENSE)。随包提供的工程模块来自 Addy Osmani 的 Agent Skills，使用其自身的 MIT 许可。[第三方来源与许可](THIRD-PARTY-NOTICES.md)
