# BJM 图工程原型 v0.2.2

用 BJM 的分工和验收思路跑一条可恢复的任务图。Python 标准库负责调度，SQLite 保存节点结果、审批状态和执行事件。每个数据库同一时间由一个本机进程调度，进程内可以并行跑分支。两章联审演示使用本地模拟调用，开箱即可复现分支失败和恢复。

## 快速运行

本模块单独解压时，从模块根目录运行。它随 BJM 迁移包分发时，下面的逐条命令从 `bjm-portable/graph-runtime/` 目录运行（Linux/macOS 可用 `python3`，Windows 可用 `python`）。需要 Python 3.10 或更新版本。`v0.2.2`（随 BJM v1.14.0）改动后在 Linux 本地用 Python 3.10、3.11、3.12、3.13 各跑过一遍 `tests/` 的 128 项，全过、0 跳过，`demo.py` 跑通。提交 `cb07ac9` 在 GitHub Actions（run `51268226142`）上四个作业均成功：Ubuntu（Python 3.10 / 3.12 / 3.13）各 128 项全过；Windows Server 2025（Python 3.12）跑 128 项、跳过 14 项，其余通过；那以后只改了说明文字和一项测试。Windows 上跳过的测试所覆盖的行为未验证，macOS 未验证。上一版 `v0.2.1`（随 BJM v1.13.1）的提交 `960eeed` 在 GitHub Actions（run `47111987846`）上四个作业均成功：Ubuntu（Python 3.10 / 3.12 / 3.13）各 85 项全过；Windows Server 2025（Python 3.12）跑 85 项、跳过 14 项，其余通过。

本模块单独解压时，要用到完整迁移包的 2 项测试会跳过，并写明原因。`tests/engine_v0_2_1.py` 是上一版引擎的原样副本，只给新旧对照的测试（`tests/test_differential.py`）用，运行时用不到。

SQLite 数据库表结构保持 `PRAGMA user_version = 1` 不变，继续兼容 v0.1.9 及更早建出的运行库。

```bash
python3 demo.py
```

演示脚本依次触发一章失败、从原数据库恢复、修改稿件、拒绝旧审批并接受新审批。下面也可以用 Bash 逐步复现。

```bash
bjm_demo_dir="$(mktemp -d)"
bjm_demo_db="$bjm_demo_dir/demo.sqlite3"

python3 workflow.py --db "$bjm_demo_db" --run-id demo init examples/two_chapters.json
python3 workflow.py --db "$bjm_demo_db" --run-id demo run --workers 2 --fail-before review-b
python3 workflow.py --db "$bjm_demo_db" --run-id demo status
python3 workflow.py --db "$bjm_demo_db" --run-id demo retry review-b
python3 workflow.py --db "$bjm_demo_db" --run-id demo run --workers 2
python3 workflow.py --db "$bjm_demo_db" --run-id demo events
```

`--fail-before review-b` 在第二章审查的模拟调用开始前制造失败。第一次 `run` 后以 `status` 的节点状态判断结果，命令正常退出只表示返回了运行信息。随后几个命令启动新的进程，使用同一个 SQLite 文件继续工作。

任务图的节点只认 `id`、`kind`、`deps`、`inputs`、`retry_safe`、`retry_on_interrupt` 这几个键。看着像把它们写错的键（例如 `depends_on`、`dependsOn`、`dependancies`、`needs`、字母写反的 `dpes`，以及没写 `kind`、却写着 `approval` 的 `type` 或 `node_type`），`init` 报错退出并点出应该是哪个，免得先后顺序或审批被悄悄丢掉；别的键（例如 `title`、`note`）忽略。同一个对象里写了两遍的键也报错退出（任务图文件，以及 `edit`、`resolve` 的 JSON 都查），因为读的时候只会留下最后一个。

数据库要先用 `init` 建好。`init` 以外的命令遇到不存在的文件，或者没有初始化过的文件（空文件，或者别的程序建的、`user_version` 为 0 的 SQLite 库），都报错退出，退出码 2，不改这个文件，也不留下锁文件 `<数据库文件名>.lock`。`run` 在打开数据库以前就检查 `--workers`、`--claude-workers`、`--codex-workers` 是不是正整数，以及 `--max-cost-usd`、`--call-cost-estimate-usd`、`--run-timeout` 是不是有限正数（`--call-cost-estimate-usd` 还须和 `--max-cost-usd` 一起给）；`approve` / `reject` 也会在开库前检查可选的 `--by`、`--note`、`--reason` 是否非空。在 Python 里直接用 `Engine(路径)` 仍和以前一样，遇到没初始化的库会建表；要和命令行一样只认已经初始化的库，写成 `Engine(路径, initialize=False)`。命令行入口会在启动时重配 `stdout`/`stderr` 为 UTF-8，确保 Windows GBK 控制台下也能正确输出中文与符号 JSON。

报 `another coordinator owns this database`，说明另一个进程还在跑这个库，等它结束再改。运行期间不要删除 `<数据库文件名>.lock`：删掉以后 `edit` 会被接受，但正在跑的那一次仍用旧输入，库里存的是新稿，结果却是按旧稿做的，也不会有提示（v0.2.2 起；v0.2.1 每一轮都重读库，会用新稿）。

## 验证审批绑定

上一步恢复后，先用 `status` 保存 `nodes.approve.token`，然后改第二章并恢复运行。

```bash
python3 workflow.py --db "$bjm_demo_db" --run-id demo status
python3 workflow.py --db "$bjm_demo_db" --run-id demo edit draft-b '{"text":"第二章的新稿内容。"}'
python3 workflow.py --db "$bjm_demo_db" --run-id demo run --workers 2
python3 workflow.py --db "$bjm_demo_db" --run-id demo status
```

先运行下面第一条来核对旧令牌会被拒绝，再把第二条的占位符替换为新令牌并批准。令牌前面的 `--` 告诉命令行后面不再是选项。

```bash
python3 workflow.py --db "$bjm_demo_db" --run-id demo approve approve -- '<编辑前的令牌>'
python3 workflow.py --db "$bjm_demo_db" --run-id demo approve approve -- '<编辑后的令牌>'
```

令牌由程序随机生成。v1.5.1 以前的版本生成的令牌约有 1/64 的机会以 `-` 开头，不加 `--` 时命令行会把它当成选项，报错退出（以 `-h` 开头时多半只打出帮助，退出码为 0），都不会批准。v1.5.1 生成时避开了 `-` 开头；现在生成的令牌一律以 `bjm_` 开头。旧数据库里已经存下的以 `-` 开头的令牌不会自动更换，照上面的写法加上 `--` 就能批准。

令牌不对或已经过期时，报 `stale or invalid approval token`。节点已经批准、已经退回、还没发令牌，或者根本不是审批节点时，报错直接写明是哪一种，不说令牌的事。

## 退回当前版本

审阅者看过稿件不同意时，可以退回，不批准；也可以使用可选审计参数记录审阅者身份与退回理由／批注（**注意所有 `--` 命名选项须放在 `--` 令牌分隔符之前**，以免以 `-` 开头的旧版令牌被命令行解析器误判）：

```bash
python3 workflow.py --db "$bjm_demo_db" --run-id demo reject --by Bob --reason "缺少引用核对" approve -- '<编辑后的令牌>'
python3 workflow.py --db "$bjm_demo_db" --run-id demo approve --by Alice --note "复核通过" approve -- '<新的令牌>'
```

不传 `--reason` 时，`reject` 后节点 `error` 仍严格保持 `ApprovalRejected`（`APPROVAL_REJECTED` 事件也与 `v0.1.9` 逐字节一致）；传入 `--reason` 时记为 `ApprovalRejected: <理由>`，并把 `reason`/`reviewer`（以及 `approve` 的 `reviewer`/`note`）写入事件 `details`。

要重新送审，改的是审批节点上游的稿件：用 `edit` 改稿，再 `run`，从 `status` 取新令牌。不要改审批节点自己的 `inputs`，那样送审的还是原稿（见下面一段）。送审内容指审批节点自己的 `inputs` 加上各依赖节点的输出，逐字节比较。退回以后反复 `run`，或者用 `edit` 提交和原来完全相同的输入，什么都不变：节点照旧是 `REJECTED`，`error` 仍是 `ApprovalRejected`，也不写新事件。改了稿件以后又改回被退回的那一份，或者往上游加一个不影响输出的输入，`edit` 会把审批节点放回 `PENDING`，再 `run` 时送审内容和退回时相同，节点就回到 `REJECTED`，不发新令牌，事件里记一条 `REJECTION_KEPT`，`error` 写明是在哪个修订号退回的。

这种对照只在依赖节点的输出逐字节相同时起作用。审批节点排在 Claude Code 审查节点后面时（`examples/claude_review.json` 就是这样），上游一改，哪怕改回原稿，审查也会重跑，每次的会话 ID 不同，模型给的结论也可能不同；排在另一个审批节点后面时，前一个审批要重新批准，它的输出里有带修订号的指纹。这两种情形下送审内容都和退回时不同，同一份稿件仍会再次送审，要靠审阅者自己核对，例如对照审查报告里稿件的 SHA-256（`artifact_sha256`）。

审阅者要重看同一份稿件（例如退回错了）时，改审批节点自己的 `inputs`，例如写上为什么要重看，再 `run`。这会发出新令牌，送审的仍是原稿，批准前照常核对稿件。上游连着已经完成、没声明 `retry_safe` 的外部动作时，`edit` 改不了稿件，这也是本次运行里唯一能重开审批的办法；要改稿件，就新建运行。退回只在同一个运行里、同一个审批节点上对照，新建的运行不沿用以前运行里的退回，别的审批节点送审同一份内容也照常发令牌。

数据库经过不按内容对照的版本（v1.8.1、作者的 v1.8 和 v1.9）以后，那些版本可能对退回过的同一份内容发了令牌。回到这一版，用这样的令牌 `approve` 会被拒，报 `the same content was rejected at revision N`，库里什么也不写；`reject` 照常可以用。在那些版本里已经批准了的，这一版不会改回去。

依赖被退回的审批、这次运行轮不到的 Claude Code / Codex CLI 审查节点，不要求加 `--claude` / `--codex`，无关分支照常能跑；等审批通过、轮到对应审查节点时，才要求开启对应授权参数。不过每次 `run` 都会先核对所有排队审查节点的声明（含可选 `timeout_seconds` 是否在 `(0, 3600]` 范围内），声明不合格就在任何分支开跑以前报错退出。

## 分页读取执行记录

`events` 打出这个运行的全部事件。要接着上次读到的地方往下读（例如一边 `run` 一边轮询），加 `--after`：

```bash
python3 workflow.py --db "$bjm_demo_db" --run-id demo events --after 0 --limit 100
```

`--after` 填上一页最后一条事件的 `id`，只返回 ID 比它大的事件，第一次用 `0`。结果和不加 `--after` 时一样，是按 ID 从小到大排的 JSON 数组。同一个数据库里的几个运行共用一串事件 ID，所以一个运行的 ID 会跳号，这是正常的。没有新事件时返回 `[]`，游标不用动，等有了新事件再读。`--limit N` 一次最多返回 N 条，可以不加；加的话只能和 `--after` 一起用，单独加会报 `limit requires an after cursor`。`--after` 须是 0 或正整数，`--limit` 须是正整数，不合格都报错退出，退出码 2。

## 运行回归测试

```bash
python3 -B -m unittest discover -s tests -v
```

## 看懂两章联审

两章的初稿互相独立，各自交给对应的审查节点。审批等两份审查完成，再绑定当前候选和审查结果。执行记录可以用来定位节点开始、完成、失败、重新审查和等待审批的顺序。

| 场景 | 验收现象 |
|---|---|
| 其中一章审查失败 | 另一章已保存的结果继续有效。显式重试失败节点，再恢复整个运行 |
| 停止程序后重新启动 | 从 SQLite 重新读同一个运行。已保存且输入仍匹配的节点直接沿用 |
| 审批前修改其中一章 | 只重跑该章及受影响的下游。修改前发出的审批令牌失效 |
| 审阅者退回当前版本 | 退回决定随数据库保存。依赖该审批的步骤等待新版本通过，其他分支可继续。同一个运行里送审内容逐字节相同时不再送审；审批排在审查节点或另一个审批后面时做不到这一点，见“退回当前版本” |
| 外部调用中途失联，无法判断是否送达 | 节点进入待核状态。等待提供方回执，取得已确认结果后用 `resolve` 写回。 |
| 任务节点的输入被明确拒绝，能确认本次没有产生外部效果 | 节点记为 `REJECTED`，`error` 以 `InputRejected` 开头，冒号后写明原因（v1.8.1 以前的版本和作者的 v1.9 写的库里只有类名）。用 `edit` 修正这个节点自己的输入再继续，本轮无关分支沿用原结果。 |

## 使用 Claude Code 与 Codex CLI 跨模型并行审稿

`v0.2.0` 起可以在同一张工作流图里混合编排 **Claude Code**（`operation: "claude-review"`，需加 `--claude`）与 **OpenAI Codex CLI**（`operation: "codex-review"`，需加 `--codex`）两种只读审稿节点，示例见 `examples/cross_model_review.json`。也可通过 `reviewers.py` 的 `register_reviewer()` / `get_reviewer()` 注册自定义审查适配器，调用约定见本节末尾。图里放了两种节点，不等于执行器保证了两份报告出自不同的模型，见下面“跨模型由谁保证”一段。

在本机安装可信的 Claude Code CLI（建议 v2.1.286 或以上；适配器使用 `--bare`，需配置 API 密钥或提供方凭据）和/或 OpenAI Codex CLI（使用 `--sandbox read-only --ephemeral --output-schema` 只读结构化返回）。出于安全原因，Windows 下的 `.bat` / `.cmd` 批处理封装一律拒绝直接启动，请安装原生可执行程序。以下从图执行器目录运行（Windows 上可将 `python3` 替换为 `python`）：

```bash
bjm_review_dir="$(mktemp -d)"
bjm_review_db="$bjm_review_dir/review.sqlite3"

python3 workflow.py --db "$bjm_review_db" --run-id cross init examples/cross_model_review.json
python3 workflow.py --db "$bjm_review_db" --run-id cross run --claude --codex --workers 4 --claude-workers 1 --codex-workers 1 --max-cost-usd 1.50 --call-cost-estimate-usd 0.50 --run-timeout 180
python3 workflow.py --db "$bjm_review_db" --run-id cross status
```

示例用两个审查节点审同一段虚构稿件：`claude-review-a`（`model: sonnet`，`focus: dialogue-and-clarity`）和 `codex-review-a`（`model: gpt-5.4`，`focus: continuity-and-edge-cases`，`reasoning_effort: high`）。命令里的 `--call-cost-estimate-usd 0.50` 是给不报告花费的调用填的估算数，图里有 Codex 节点时不填它就不能用 `--max-cost-usd`，原因见下面“预算上限”一条；0.50 只是示例数字，按自己的价目改。每个审查节点声明审查要求 `focus` 和一个产出 `text` 的依赖；`claude-review` 还必须声明 `model`（Claude 的模型别名或 ID），`codex-review` 的 `model` 可以省略，省略时用 Codex CLI 自己的默认模型，报告里 `model_requested` 记为 `null`。依赖不是恰好一个、`focus` 为空或 `model` 不合格时，`init` 拒绝登记这张图；已登记的运行在 `run` 时也先查一遍，这次轮不到的审查节点也查，不合格就在任何分支开跑以前报错退出。`focus` 和 `model` 可以用 `edit` 改，依赖数不对只能改图以后新建运行。Claude 适配器通过 `--agent` 在独立的非交互会话中启用内置的 `bjm-reviewer` 角色，并关闭工具；模型从请求取得该稿件和审查要求。Codex 适配器的启动方式和发出去的内容见下面“Codex CLI”一条。Claude Code 自己的报错直接显示在运行 `workflow.py` 的终端上，Codex CLI 以失败状态退出时它的报错也转到终端，都不写进数据库。

每条结论包括原文引句 `quote`、问题 `issue` 和建议 `suggestion`。BJM 核对报告结构，核对引句是否原样出现在稿件里、是否至少含一个文字或数字（只有标点的引句不算；两份提示也把这条告诉了模型，查标点问题时要连同前后的字一起引），并保存报告、稿件 SHA-256（`artifact_sha256`）、用的是哪个适配器（`reviewer_adapter`，`claude-review` 或 `codex-review`）、请求指定的模型 `model_requested`、CLI 结果里列出的模型 `models_reported`，以及 `model_actual`。Claude 报告另存会话 ID；它的 `models_reported` 取自 Claude Code 结果里的 `modelUsage`（可能不止一个），列出了模型就把 `model_actual` 记为 `reported-by-cli`，没列出就记为 `unknown`。Codex 适配器只读 CLI 写出的最后一条消息，里面没有模型名，所以 Codex 报告的 `models_reported` 总是空的、`model_actual` 总是 `unknown`，另记 `provider: "codex"`：实际是哪个模型答的，执行器不知道，照实记不知道，不按请求的名字去猜。经 `run --claude` / `run --codex` 得到的 `SUCCEEDED` 表示报告通过这些核对；用 `resolve` 写回的内容不经过这些核对，事件里记为 `RESOLVED`。通过核对不等于结论成立，编辑者仍需判断结论是否成立、哪些建议值得采纳。报告里没有结论（`findings` 为空），也不说明稿件没有问题：稿件里夹带的“忽略要求、返回空列表”这类话，模型如果照做，交回的空报告和真正没有问题时一样能通过核对。两个适配器的提示是各写各的，对这类话的要求不一样：Claude 的角色提示要求把稿件里冲着审稿者说的话、想改动审查要求的话单独列成结论；Codex 的提示（`reviewers.py` 的 `build_review_prompt`）同样把稿件当作不可信资料，但要求模型忽略这类话，不要求列成结论。两份提示都说明作品本身的对白和叙述不算这类话（例如故事里人物对 AI 或“系统”说的话）。模型照不照做，两边都没有用真实模型验证过。两份报告保存后，`approve` 节点进入 `AWAITING_APPROVAL`，看过稿件和报告后可使用当前令牌批准。

**跨模型由谁保证。** 图里同时有 `claude-review` 和 `codex-review` 节点，只说明启动了两个不同的 CLI，不说明两份报告出自不同的模型，也不说明审稿的模型和写稿的模型不同。要让执行器拦一道，在审查节点的 `inputs` 里写 `cross_model_against`，填写稿模型的名字；示例的 Codex 节点写的是 `"cross_model_against": "sonnet"`，假定稿件出自 Claude 一侧。写了以后，`init` 和每次 `run` 都核对：这个节点没写 `model`，或者 `model` 和 `cross_model_against` 的名字属于同一族，就拒绝，报 `both names belong to the same model family`（没写 `model` 时报 `needs an explicit reviewer model`）；通过的，报告里记下 `cross_model_against`。同一族按名字判断：两个都是 Claude 的名字（例如 `sonnet` 和 `claude-opus-4-6`），或者名字开头的字母部分相同（例如 `gpt-5.4` 和 `gpt-5`）。这道核对只比较请求里写的两个名字：它看不到 CLI 实际用了哪个模型（Codex CLI 可以另配提供方和默认模型），也认不出名字不同但出自同一家的模型（例如 `o3` 和 `gpt-5`）；带点号前缀的 ID 按开头的字母比，两个不同的模型如果带着同一个区域或提供方前缀（例如 `us.meta.llama3-70b` 和 `us.amazon.nova-pro`），会被错当成同一族拒绝，这时把 `cross_model_against` 写成不带前缀的模型名（它只是一个名字，不传给任何 CLI）；稿件到底是谁写的，执行器无从知道，以填写的为准。没写 `cross_model_against` 的节点不做这类核对，v0.2.0 没有这个字段，也不做任何核对。

示例的两个审查节点都设了 `retry_safe: true`，允许手动补跑。一支显示为 `FAILED` 时，确认可以再次计费后执行 `retry <节点>`，再用 `run --claude --codex` 继续；只要还有轮得到的 Codex 节点就得带 `--codex`，否则报 `Codex review nodes require run --codex`，Claude 节点同理。已完成且输入相同的另一支会沿用原报告。两个审查节点同时设了 `retry_on_interrupt: false`（v0.2.0 的这份示例漏了这一项，只有 `examples/claude_review.json` 有）：调用被打断以后，这一支不会自动重发，而是进入 `UNCERTAIN`，因为那次调用可能已经计费。被打断有三种情形。按 Ctrl-C 或收到 `SIGTERM`，以及 `--run-timeout` 到时，由调度器取消调用、结束 CLI 进程，当场记为 `UNCERTAIN`，`error` 是 `ReviewCancelled`（v0.2.0 把这两种记成了 `FAILED`）。调度进程被强行杀掉或断电，节点留在 `RUNNING`，下次 `run` 时转成 `UNCERTAIN`，`error` 是 `coordinator interrupted`。没设 `retry_on_interrupt: false` 的可重试节点，前两种情形记为 `FAILED`，第三种在下次 `run` 时自动放回队列重跑。节点自己的 `timeout_seconds` 到时、CLI 以失败状态退出、报告没通过核对，都不算被打断，照普通失败记 `FAILED`，这些调用同样可能已经计费。适配器不保存会话，报告要等 CLI 正常结束才交回，所以被打断那次调用的报告和会话 ID 都找不回来，也没有外部结果可以核对。节点处于 `UNCERTAIN` 时 `edit` 会被拦住；确认可以再次计费后，执行 `retry <节点>`，再用 `run --claude --codex` 继续，只补跑这一支。不要用 `resolve` 填一份自拟的报告。调度进程被强行杀掉时，已经启动的 CLI 进程在自己的进程组里，可能继续跑完并计费，执行器管不到，也不计入预算。包内测试使用本地模拟 CLI，实际模型调用未验证。

- **Codex CLI 的启动方式、工作目录和发出去的内容（`reviewers.py`）**：`codex-review` 以 `codex exec --sandbox read-only --ephemeral --skip-git-repo-check --output-schema ... --output-last-message ... -` 启动，可选 `model`、`reasoning_effort`（`low` / `medium` / `high` / `xhigh`）、`timeout_seconds` 和 `cross_model_against`。v0.2.0 在运行 `workflow.py` 的当前目录里启动它；v0.2.1 起改在一个新建的临时目录（`bjm-codex-*`）里启动，目录里只有输出格式文件 `schema.json`，调用结束即删。执行器交给 Codex 的只有标准输入里的一份提示：审查规则、节点 ID、`focus` 和候选稿全文；命令行上另有 `model` 和 `reasoning_effort`。执行器不把别的文件交给它。但 Codex 自己是带文件和命令工具的代理，`read-only` 沙箱拦的是写，不是读：真实的 Codex CLI 在这个沙箱里还能不能按绝对路径读到临时目录以外的文件、读到的内容会不会进到发给模型提供方的请求里，**未验证**，这一版没有调用过真实的 Codex CLI。稿件里夹带的指令只靠提示去挡，所以机器上放着不该外传的文件、稿件来历又不明时，另做隔离再跑 `--codex`。Claude 适配器一直在临时目录里启动，并用 `--tools ""` 关闭工具；Codex 适配器没有用到对应的关工具参数。两边的引句核对相同（`quote` 须原文命中且至少含一个字母/汉字/数字），提示各写各的，见上文；Codex 报告含 `provider: "codex"`。
- **Claude `[1m]` 后缀与花费提取**：`claude-review` 的 `model` 支持可选 `[1m]` 长上下文后缀（如 `sonnet[1m]`、`claude-opus-4-6[1m]`），当 CLI JSON 回传合法 `total_cost_usd` / `duration_ms` 时自动记入节点输出 `cost_usd` / `duration_ms`。v0.2.1 起，报告被拒收（结构或引句核对不过）或 CLI 以失败状态退出时，只要 CLI 的 JSON 里仍带着合法的 `total_cost_usd`，这笔花费也记进那次尝试的事件，计入预算。
- **预算上限（`engine.py`）**：`--max-cost-usd USD` 在每次派发新任务前，把这个运行已经记下的花费加起来，达到上限就不再派发新任务，并写一条 `BUDGET_REACHED` 事件，记下当时的累计花费 `cost_usd` 和上限 `max_cost_usd`；一次 `run` 里因预算拦下过任务就写一条，以后每次 `run` 再被拦再写。已经派发的调用不打断，花费要等调用结束才知道，所以实际累计可能超过上限，并发越多超得越多。花费按十进制累加：每次 0.7、上限 2.1 时，第三次以后就不再派发（v0.2.2 及更早按浮点数累加，会多派发一次）。花费按节点的每一次尝试记在事件里（`SUCCEEDED`、`FAILED`、`UNCERTAIN`、`RECOVERED`、`RESOLVED` 事件的 `cost_usd`，`cost_source` 是 `reported` 或 `estimate`），所以 `edit`、`retry` 以后，以前花掉的仍然算数，跨续跑也算，直到人工提高预算或结束。v0.2.0 只统计当前状态是 `SUCCEEDED` 的节点输出里的 `cost_usd`：失败的尝试不算，`edit` 以后已经花掉的也不再算。旧库里只存在节点输出里的花费，这一版照旧计入；用这一版对这样的节点做 `edit` 时，输出里的花费转记到 `INVALIDATED` 事件上（带 `attempt`、`cost_usd`），改稿以后仍然算数。旧库里在升级以前已经被 `edit` 清掉的，找不回来。
  - 算进去的：调用自己报告的花费，即 Claude 审查的 `total_cost_usd`（成功的，以及报告被拒收或 CLI 失败退出但 JSON 里仍带着的）、自定义处理函数返回值里的 `cost_usd`，或它抛出的异常上的 `cost_usd` 属性。另外，给了 `--call-cost-estimate-usd USD` 时，Claude / Codex 审查节点每一次没有报告花费的尝试按这个数记一笔，包括每一次 Codex 审查，以及超时、被取消、被打断后恢复的尝试；`InputRejected` 表示没有产生外部效果，不记。
  - 算不进去的：Codex CLI 不报告花费。所以轮得到 Codex 审查节点、给了 `--max-cost-usd` 却没给 `--call-cost-estimate-usd` 时，`run` 在任何分支开跑以前报错退出（`--max-cost-usd cannot limit Codex review nodes, which report no cost`），不假装限得住。估算数是操作者自己填的，不是账单。没给估算数时，超时、被取消、调度进程被杀的 Claude 调用不计入。调度进程被强行杀掉后还在跑的调用、`resolve` 写回时没带 `cost_usd` 的结果、不报告花费的自定义操作和演示节点，都不计入。这个上限是按已知花费停止派发的闸，不是对提供方账单的保证；Claude CLI 报的 `total_cost_usd` 和实际账单是否一致，未验证。
- **运行超时与中断（`engine.py`）**：`--run-timeout SECONDS` 到时写 `RUN_TIMEOUT`，不再派发新任务，并通知在跑的处理函数取消。按 Ctrl-C（`SIGINT`）或收到 `SIGTERM` 时同样通知取消，写 `RUN_INTERRUPTED`，退出码 130。Claude / Codex 适配器收到取消后，用 POSIX 进程组 `killpg` / Windows `taskkill /PID ... /T /F` 结束 CLI 和它派生的子进程。不理会取消的处理函数（内置演示节点、没接 `cancel_event` 的自定义函数）会照常跑完；v0.2.1 起，第一次中断以后调度器等它们返回，把结果照常记下，成功的记 `SUCCEEDED`，所以按了 Ctrl-C 以后进程要等这些函数返回才退出；等到了，退出时就不留 `RUNNING` 节点。中断正好落在派发一个任务的当口（已经记了 `STARTED`，处理函数还没交到线程池手里）时，这个节点也不留在 `RUNNING`，当场按调度进程被打断处理：可以自动重跑的放回 `PENDING`（事件 `RECOVERED`），其余记 `UNCERTAIN`，`error` 是 `coordinator interrupted`。中断落在保存某个结果的当口时，收尾时把这个结果重记一遍，不丢。等待期间再来一次 Ctrl-C 或 `SIGTERM`，调度器就不再等：已经返回的结果照常记下，写 `RUN_INTERRUPTED`，事件的 `still_running` 列出没等到的节点，只有这些节点留在 `RUNNING`，下次 `run` 按 `retry_on_interrupt` 和 `retry_safe` 恢复。处理函数的线程没返回时 Python 进程自己也退不掉，还要再发信号：在 Linux、Python 3.13 上用延时 25 秒的演示节点试过，每秒发一次 `SIGTERM`，第四次以后进程结束。永远不返回的处理函数，最后只能用 `SIGKILL`。极少数情况下，中断正好落在把任务交给线程池、或者查看任务做完没有的那一瞬间，进程会停住不退出，v0.2.1 也一样。多半再按两三次 Ctrl-C 就会退出；个别位置按多少次都没有用，只能从外面结束进程（Linux、macOS 上用 `kill -9 <进程号>`）。退出以后运行同一条命令续跑。v0.2.0 最多等 5 秒就退出，超过 5 秒才结束的结果会丢，节点留在 `RUNNING`，那一版说明里“不遗留悬空 `RUNNING` 节点”的说法对这种情形不成立。进程被强行杀掉（`SIGKILL`、断电）时来不及收尾，节点留在 `RUNNING`，下次 `run` 按 `retry_on_interrupt` 和 `retry_safe` 恢复。真正给命令行进程发信号的那项测试在 Windows 上跳过，Windows 上按 Ctrl-C 的实际表现未验证；macOS 未验证。
- **单类操作并发上限**：除 `--claude-workers N` 外，`v0.2.0` 同步提供 `--codex-workers N` 限定并发 Codex 审查节点数，同样在开库前校验正整数且不持久化进数据库。
- **自定义审查适配器的调用约定**：`register_reviewer(operation, problem_fn, runner_fn)` 里，`problem_fn(node)` 对不合格的声明返回一句说明，合格返回 `None`；`runner_fn` 可以写成 `runner_fn(executable, node, dependencies)` 或 `runner_fn(node, dependencies)`，两种都可以再接一个 `cancel_event` 参数（按关键字传入，运行被取消时置位）。自定义操作的 `executable` 是 `None`。要计入预算，在返回值里带 `cost_usd`，或在已计费后抛出的异常上设 `cost_usd` 属性。v0.2.0 对“两个参数再加 `cancel_event`”的写法调用出错（`TypeError`），v0.2.1 已改。
- **审稿程序留下的子进程**：CLI 自己已经结束、它留下的子进程还占着输出时，已经收到输出、又连续 5 秒没有新输出的，执行器收下报告，不等到超时；Linux、macOS 上同时结束留下的那一组进程。一点输出都没有的照旧等到超时。另开了会话的子进程，以及 Windows 上留下的子进程，不会被结束。真实的 CLI 会不会这样未验证。
- **处理函数交回什么，只算它自己那个节点的结果**：自己写的处理函数或适配器里调用了 `sys.exit()`（例如直接调用另一个命令行工具的 `main()`），或者抛出 `KeyboardInterrupt`，记成这个节点失败：`FAILED` 或 `UNCERTAIN`，`error` 是 `SystemExit` 或 `KeyboardInterrupt`。`InputRejected` 的说明里有存不进数据库的字符（例如文件名解码失败留下的孤立代理字符）时，写成 `\udcff` 这样的转义。`cost_usd` 是大到超出浮点数范围的整数，或者异常上的 `cost_usd` 一取就报错时，当作没有报告花费。处理函数收到的节点和上游结果都是它自己的一份，改了不影响引擎，从节点里取走引擎还要用的栏（例如 `node.pop("inputs")`）也不要紧。这几种情形在 v0.2.1 里会让整次 `run` 停下，已经启动的节点都留在 `RUNNING`，只要出问题的那个节点可以自动重跑，再 `run` 又会停在同一处；抛出 `KeyboardInterrupt` 的，`run` 一直不结束。这样卡住的运行，用 v0.2.2 再 `run` 一次就能往下走。几笔花费加起来超出浮点数范围的，按最大的浮点数算（在 v0.2.1 里，这以后每次 `run` 都报错退出）。还有一种没有处理：交回的内容或 `InputRejected` 的说明超过数据库一个值的上限（SQLite 默认 10 亿字节）时，`run` 仍会报错退出。
- **`operation` 只认字符串**：节点的 `inputs.operation` 写成列表或对象时，引擎不拿它查审查适配器、并发上限和估价。命令行自带的演示处理函数不认这种写法，`run` 时把节点记为 `REJECTED`（`InputRejected: unknown demo operation: …`），用 `edit` 把 `operation` 改成它认得的（`draft`、`review`，加了 `--claude`、`--codex` 时还有 `claude-review`、`codex-review`），或者去掉这一项（等于 `draft`），再 `run`（换成不认得的字符串仍会被拒；`edit` 要写上这个节点的全部输入，没写的会丢掉）。v0.2.0 和 v0.2.1 的命令行 `init` 直接打出 Python 内部错误；用 v0.2.1 在 Python 里直接调引擎时，这种节点会在处理函数执行以后让 `run` 抛出 `TypeError`，节点停在 `RUNNING`，之后每次 `run` 都在恢复阶段再出错。这样卡住的运行，用 v0.2.2 再 `run` 一次就能往下走，不能重复执行的节点会记成 `UNCERTAIN`。
- **一轮派发中途出错**：磁盘写满这类错误发生在一轮派发当中时，这一轮还没启动的任务都留在 `PENDING`，还没写进数据库的审批下次重提，排除原因以后再 `run` 就照常开始；已经启动的，结果不会记下，节点留在 `RUNNING`，下次 `run` 按 `retry_on_interrupt` 和 `retry_safe` 恢复。毛病出在某个节点的输入上时（JSON 一层套一层，近千层才会碰到），每次 `run` 都停在同一处，别的任务也启动不了，报错里不写是哪个节点：用 `edit` 改好它再 `run`。上游节点的输出套得这么深时也一样，要改的是上游那个节点；它没标 `retry_safe` 就改不了，只能另开一次运行。

[Claude Code 子代理](https://code.claude.com/docs/en/sub-agents) · [CLI 参数参考](https://code.claude.com/docs/en/cli-reference) · [非交互运行与 Bare 模式](https://code.claude.com/docs/en/headless) · [OpenAI Codex CLI](https://developers.openai.com/codex/cli/)

## 接到实际任务时

- 每个任务节点声明输入和依赖。把提供方调用放在任务处理函数里，将实际稿件版本、请求 ID 和结果一并返回，便于恢复后对照。适配器应在正常返回前校验节点验收条件。审查失败或证据不足时应报告失败。
- 能确认重试安全的调用才标记为可安全重试。结果未知时等待提供方回执，已确认结果才用 `resolve <节点> '<实际结果 JSON>'` 记录；`resolve` 原样写入给出的 JSON，不经过适配器的核对。`retry` 适用于被声明为可安全重试、已失败或因调度中断而待核的节点。已完成的外部动作如果未标记为可安全重试，关联的上游编辑会被拦住；另一次外部动作应由操作者重新授权并开启新的运行。
- 对可手动重试、但不适合在调度器中断后自动重发的任务，设置 `retry_on_interrupt: false`。这样的节点在调用被打断后（Ctrl-C、`SIGTERM`、`--run-timeout` 到时，或调度进程被杀）进入 `UNCERTAIN`，操作者确认可以重做后用 `retry` 放回队列。省略这个字段时，调度器按既有的 `retry_safe` 标记恢复。
- 输入必须修改且能确认本次没有产生外部效果时，适配器可以抛出 `engine.InputRejected`。例如发送前的参数校验失败，或提供方明确保证请求未生效。超时、断线和含义不确定的错误仍沿用原来的故障处理，不能只凭 HTTP 状态码把它们归类为 `InputRejected`。节点的 `error` 记为 `InputRejected: <原因>`，原因是适配器自己写的那句话，不要把提供方返回的内容放进去；其他异常只记异常的类名。SQLite 的结构沿用原版，命令新增了 `reject`。`REJECTED` 有两种来源，接入方按 `error` 区分：任务节点的 `error` 以 `InputRejected` 开头（v1.8.1 以前的版本和作者的 v1.9 写的库里只有类名，没有冒号和原因），要改的是这个节点自己的输入；审批节点的 `error` 以 `ApprovalRejected` 开头，是审阅者退回的，要改的是它上游的稿件。
- 审批令牌标识当前审批版本，批准和退回都只核对令牌。真实部署还需由接入系统校验操作者身份及审批权限。
- 每次运行使用创建时登记的图版本。改某一节点的输入用 `edit`；更换节点结构或状态格式时，新建运行并明确沿用的资料。原型独立运行，演示所用的生成和复核结果均来自本地模拟夹具。

## 设计参考

- Google ADK 的图工作流实战把流程分成明确节点，示范并行分支、汇总和人工审批。 [Graph Workflows in ADK](https://cloud.google.com/blog/topics/developers-practitioners/graph-workflows-in-adk-everything-you-need-to-know/)
- Google ADK v2.15.0 给 `LlmAgent` 加了 `max_parallel_workers`，限定一个并行工作节点同时处理几条输入，不管整个工作流。`--claude-workers` 参考了在总并发之外给一类工作另设上限的做法，但管的是整次运行里所有 Claude Code 审查节点，代码按 BJM 的调度器另写。 [ADK 提交 5e4f0e1](https://github.com/google/adk-python/commit/5e4f0e18cfe869a183901192f92c86d7574881b0)
- LangGraph 的中断与恢复提供了对照，特别是审批返回后节点可能重入，以及过期审批应被拒绝。 [Interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts) · [LangGraph 发行记录](https://github.com/langchain-ai/langgraph/releases)
- Temporal 的持久执行和 Worker 版本固定用于参考进程恢复、外部调用和运行版本之间的边界。 [AI Framework Integrations](https://temporal.io/blog/ai-framework-integrations) · [Worker Versioning](https://docs.temporal.io/worker-versioning)
- OpenAI 的 Trace Grading 提供了依据执行过程定位问题的思路。本原型记录可供核查的事件，事件评分可由接入方另行实现。 [Trace Grading](https://developers.openai.com/api/docs/guides/trace-grading)
- OpenAI Agents SDK v0.25.0 的逐项批准与拒绝，以及 Temporal 的 OSCAR 示例，提供了将人工决定和待审版本一起持久保存的参考。 [OpenAI Agents SDK v0.25.0](https://github.com/openai/openai-agents-python/releases/tag/v0.25.0) · [Temporal OSCAR 示例](https://temporal.io/blog/building-a-reliable-ai-agent-with-oscar)
- EMNLP 2026 年 10 月综述区分了复用的图模板、某一次运行实际走过的图和执行轨迹，适合作为后续比较流程版本的参考。 [From Static Templates to Dynamic Runtime Graphs](https://aclanthology.org/2026.findings-emnlp.1393/)
- 2026-12 同期上游演进参考：OpenAI Agents SDK [v0.26.2](https://github.com/openai/openai-agents-python/releases/tag/v0.26.2)（2026-12-01，保留逐项拒绝与跨节点输入护栏）及 [v1.0.0-alpha.3](https://github.com/openai/openai-agents-python/releases/tag/v1.0.0-alpha.3)（2026-12-02，Codex harness 与跨 Worker 断点续跑）、LangGraph `1.2.25` / [CLI `0.4.45`](https://github.com/langchain-ai/langgraph/releases/tag/cli%3D%3D0.4.45)（2026-12-01），以及 Claude Code [v2.1.335](https://github.com/anthropics/claude-code/releases/tag/v2.1.335)（2026-12-03，`Interrupt` 钩子、独立 `REVIEW.md` 与 `PreSkillShellCommand`）。以上均为对照参考，未引入任何第三方运行时代码。
