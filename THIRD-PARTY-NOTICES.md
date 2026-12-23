# 第三方组件与许可范围

本仓库按 MIT 许可发布，全文见 [LICENSE](LICENSE)，版权人 Celeste。这份文件说明哪些东西是别人的，继续按它们自己的许可。

## 许可范围

- 根目录的 `LICENSE` 适用于本仓库里版权人自己的内容：`SKILL.md`、`README.md`、`CHANGELOG.md`、`references/`、`scripts/`、`tests/`、`examples/`、`graph-runtime/`、`.agents/`、`docs/`（展示页和 README 用的图标、题图），以及只在仓库里、不进发布 ZIP 的 `tools/`、`benchmarks/` 和 `.github/`。
- 下面列出的第三方组件不算进版权人的版权声明，各按自己的许可，版权归各自的权利人。

## 包里带的第三方组件

| 组件 | 版权行 | 包里的哪些文件 | 许可文件 |
|:-----|:-------|:---------------|:---------|
| [Agent Skills](https://github.com/addyosmani/agent-skills) 0.6.19 | Copyright (c) 2025 Addy Osmani | `vendor/agent-skills-0.6.19/`（展开目录）和 `vendor/agent-skills-0.6.19.zip`（官方标签源码 ZIP，原样保留） | `vendor/agent-skills-0.6.19/LICENSE`，ZIP 里也有同一份 |

- 标签源码 ZIP（`vendor/agent-skills-0.6.19.zip`，676,568 字节）的 SHA-256：`8a687867ba65310d04c9baab059d716c152df9662f31cad99dcc61ca3fd8c297`；ZIP 注释里记的提交是 `57d90c8b288b6d87787e6451f24af6e095ef4488`。这两个值在 v1.13.1 对着包里的 ZIP 重新算过、读过。v1.13.0 的这一行还留着 0.6.18 那份 ZIP 的 SHA-256（`d6bade14…`）和提交（`e997ac5b…`），和包里的文件对不上，已更正。
- 展开目录和 ZIP 的差别：原包里的符号链接 `.opencode/skills -> ../skills/` 只在 ZIP 里，展开目录没有 `.opencode/`。其余文件逐字节相同；`hooks/` 下 7 个、`skills/idea-refine/scripts/` 下 1 个和 `skills/accessibility-engineering/scripts/` 下 1 个 shell 脚本照 ZIP 保留可执行位。
- `references/bjm-v3.2.md` 参考 Agent Skills 改写，出处见那一页“改编依据”一节。那一节写的是当时依据的 `agent-skills-main.zip` 快照（0.6.15 前后的 main 分支）；本仓库现已升级并自带 `0.6.19` 标签的源码包（提交 `57d90c8b288b6d87787e6451f24af6e095ef4488`，ZIP 676,568 字节，SHA-256 `8a687867ba65310d04c9baab059d716c152df9662f31cad99dcc61ca3fd8c297`，这三项 v1.13.1 对着包里的文件核过；附注标签对象 `530af0b4c37fa5210bdb1176d4a5d32e7a65bd7c` 和它指向的这个提交，v1.13.1 用 `git ls-remote` 对着公开的上游仓库查过，`refs/tags/0.6.19` 和 `refs/tags/0.6.19^{}` 正是这两个值；“与 GitHub 官方源码归档逐字节相同”照 v1.13.0 的记录，v1.13.1 没有下载官方归档来比对，未复核；展开目录含 289 个文件，已按沿用规则跳过 `.opencode/`，26 个模块、`15` 个模块带共 `20` 份 `references/shared/` 副本、9 个 `.sh` 保留 `100755` 可执行位）。
- 再分发 `vendor/` 下的文件时，请把 Agent Skills 的版权行和许可声明一起带上。

Agent Skills 的许可声明原文如下，配上表里的版权行：

```text
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## 只作参考、没有带进来的

- `graph-runtime/README.md`“设计参考”一节列的 Google ADK、LangGraph、Temporal、OpenAI 和论文只是链接，仓库里没有它们的代码。
- `references/bjm-v3.2.md` 开头的“方法来源”是一条公开讨论的链接。
- `.agents/skills/stabilize-agent-harness/SKILL.md` 末尾的“来源”是一条公开帖子的链接，仓库里没有它的副本。这次整理没有打开那条帖子对照过文字，所以这份技能的措辞和原帖有多接近，未核对。
- `references/blind-review.md` 末尾链接了达尔文（[alchaincyf/darwin-skill](https://github.com/alchaincyf/darwin-skill)）v3.0.0、v3.0.1 和 v3.0.2 的发布页。`scripts/blind_review.py` 参考了它成对盲评的做法和它发现的路径泄露问题；`scripts/check_review_votes.py`（v1.7 起）参考了 v3.0.2 一次列出缺票、只向没交有效票的评委补收的做法。两个脚本都是另外写的（收票脚本照 v1.7 的版本记录是 BJM 自己实现的，这次没有联网和达尔文的代码逐行对照），仓库里没有达尔文的代码或文本。
- `CHANGELOG.md` 的 v1.6 和 v1.7 两节链接了 [Temporal Google GenAI 1.0.0](https://github.com/temporalio/ai-integrations/releases/tag/python/google_genai/v1.0.0) 和 [OpenAI Agents SDK v0.25.0](https://github.com/openai/openai-agents-python/releases/tag/v0.25.0) 的发布页。图执行器参考了前者把必须改输入的错误和可以重试的故障分开、后者减少重复计算输入指纹的思路。照这两节的记录，代码是按 BJM 自己的调度器另外写的；相关改动只有几行（`engine.py` 的 `InputRejected` 和派发前才算指纹），这次没有联网和上游逐行对照，仓库里没有它们的代码。
- `CHANGELOG.md` 的 v1.9 一节和 `graph-runtime/README.md` 链接了 [OpenAI Agents SDK v0.25.0](https://github.com/openai/openai-agents-python/releases/tag/v0.25.0) 的发布页和 [Temporal 的 OSCAR 案例](https://temporal.io/blog/building-a-reliable-ai-agent-with-oscar)。图执行器的 `reject` 参考了把人工决定和待审版本一起保存的思路：批准和退回共用 `engine.py` 里的 `_decide_approval`，几十行，按 BJM 自己的审批节点写，仓库里没有这两个项目的代码；这次没有联网和上游逐行对照，两个链接和它们的日期也没有核对。退回按送审内容对照（`_approval_content`、`_rejected_revision`，以及 `run` 和 `_decide_approval` 里用到它们的几行）是本仓库 v1.9.1 复核时另加的，不是从这两个项目参考来的。
- `CHANGELOG.md` 的 v1.10 和 v1.10.1 两节、`graph-runtime/README.md` 链接了 Google ADK 的[提交 5e4f0e1](https://github.com/google/adk-python/commit/5e4f0e18cfe869a183901192f92c86d7574881b0)，v1.10 一节还链接了它 v2.15.0 的发布页。照 v1.10 的版本记录，图执行器的 `--claude-workers` 参考了它给并行工作节点另设上限的思路；`engine.py` 里按操作计数的几行（`run()` 的 `worker_limits` 和 `in_flight`）是按 BJM 自己的调度器写的，仓库里没有 ADK 的代码。这次用 git 取下 v2.15.0 标签和这个提交核过，读了提交的说明和改动：它给 `LlmAgent` 加一个带校验的字段，转交给 ADK 原有的并行工作节点，和 BJM 的写法不同；ADK 原有的那部分限流代码不在这个提交里，没有对照。发布页和提交的网页这次都打不开，没有看到。v1.10 一节还链接了 LangGraph 1.2.24、Temporal 的合作生态文章、OpenAI Agents SDK v0.25.0、Agent Skills 0.6.17 和达尔文 v3.0.2，照那一节的说法只是同期看过或核对过，这一版没有据此改动。
- `CHANGELOG.md` 的 v1.11 和 v1.12 两节链接了 [Temporal Python SDK 1.37.0](https://github.com/temporalio/sdk-python/releases/tag/1.37.0)、Google ADK v2.15.1、OpenAI Agents SDK v0.26.0、LangGraph 1.2.24、LangGraph CLI 0.4.44 和达尔文 v3.0.2 的发布页，以及 arXiv 上的预印本《fork() for Agents: Agent Kernel for Non-blocking LLM Orchestration》。v1.11 一节说 `events --after` 参考了 Temporal Python SDK 1.37.0“在分页执行回执中保留运行标识的做法”。复核时读了 1.37.0 的上游版本记录，对得上的只有一条：工作者分页提交工作流任务完成消息时，每一页都带上 `resource_id`（`workflow:<工作流 ID>`），好让代理不解码任务令牌就认出是哪个工作流。这说的是工作者交给服务端的消息，不是读执行记录，和 BJM 的做法不同。`engine.py` 的 `events()` 里按 `after`、`limit` 拼查询的十几行是按 BJM 自己的事件表写的，仓库里没有 Temporal 的代码。其余几项照那两节的说法只是同期看过或核对过，这一版没有据此改动。这些项目的标签、提交和日期用 git 核过，发布页这次都打不开，没有看到；论文的摘要页取到了。
- `graph-runtime/README.md` 和 `CHANGELOG.md` 链接了 Claude Code 与 Codex CLI 的文档（子代理、命令行参数、非交互 `exec --sandbox read-only` 运行）。Claude Code 与 Codex CLI 均是使用者在本机另外安装的程序，包里不带；`graph-runtime/claude_review.py` 和 `graph-runtime/reviewers.py` 只在使用者显式运行 `run --claude` 或 `run --codex` 时作为外部命令启动，没有拷贝它们的源代码或文档。
- 2026-12-03 随 v1.13.0（`BJM-AIC-1.3` / `graph-runtime v0.2.0`）记下的上游参考发布状态（标签、日期照 v1.13.0 的记录，v1.13.1 没有重核）：OpenAI Agents SDK [v0.26.2](https://github.com/openai/openai-agents-python/releases/tag/v0.26.2)（2026-12-01）及预发布 [v1.0.0-alpha.3](https://github.com/openai/openai-agents-python/releases/tag/v1.0.0-alpha.3)（2026-12-02）、LangGraph `1.2.25` 与 [CLI `0.4.45`](https://github.com/langchain-ai/langgraph/releases/tag/cli%3D%3D0.4.45)（2026-12-01）、Claude Code [v2.1.335](https://github.com/anthropics/claude-code/releases/tag/v2.1.335)（2026-12-03）、Google ADK [v2.15.1](https://github.com/google/adk-python/releases/tag/v2.15.1)、Temporal Python SDK [1.37.0](https://github.com/temporalio/sdk-python/releases/tag/1.37.0)、Darwin Skill [v3.0.2](https://github.com/alchaincyf/darwin-skill/releases/tag/v3.0.2)，以及同系列独立规则仓 [rule-conflict-constitution v1.1](https://github.com/rumpelpalmour757-lgtm/rule-conflict-constitution)。上述参考仅作设计机制对照或引用说明，仓库未拷贝第三方运行时代码。
