# 验证说明：修过的 bug、隐式不变量和反例

这份说明列出图执行器和协议脚本靠着、但代码里没写明的规则（不变量），每条怎么验证，以及找到的反例。所有检查都只用 Python 标准库，随 CI 一起跑。

## 怎么跑、怎么复现

- 引擎属性测试：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_properties.py'`
- 引擎不变量：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_invariants.py'`
- 新旧引擎逐事件对照：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_differential.py'`。它从 git 读 `main` 上的旧引擎（`BJM_DIFF_BASE` 可换成别的提交），读不到就跳过。
- 脚本属性测试：`python3 -B -m unittest tests.test_properties`
- 每条属性测试会跑很多个随机种子。失败时报告会写出种子号，用 `BJM_PROPERTY_SEED=<种子>` 只重放那一个。`BJM_PROPERTY_SCALE=10` 把每条的用例数乘 10，用来在本地多找反例。`BJM_EXHAUSTIVE=1` 把穷举的规模各加一个节点。
- 把旧 bug 放回代码看测试能不能抓到：`python3 -B tools/mutation_replay.py`。它在临时目录里改代码，不动工作区。
- 性能：`python3 -B benchmarks/bench_engine.py`，加 `--engine 某个/engine.py` 可以测别的版本，加 `--chain N` 测 N 个节点的链。

## 修过的 bug 和对应的属性测试

每个 bug 都写成了对一整类输入成立的性质，而不是一个写死的例子。`tools/mutation_replay.py` 把每个 bug 放回当前代码，确认对应的测试会失败、改回来又通过。

| 修复版本 | bug | 测试 |
|---|---|---|
| 本次 | `inputs.operation` 是列表或对象时，节点永远停在 `RUNNING`，CLI 打出 Python 内部错误 | `NonStringOperationProperties` |
| v1.5.1 / v1.8.1 | 审批令牌可能以 `-` 开头，命令行把它当成选项 | `TokenProperties` |
| v1.9.1 | 退回过的内容改回原样后又被送审 | `ApprovalProperties` |
| v1.6 | 含孤立代理字符的输出被记为成功 | `OutputEncodingProperties` |
| v1.8.1 | `InputRejected` 丢了原因 | `InterruptProperties` |
| v1.13.1 | 取消后不看 `retry_on_interrupt` | `InterruptProperties` |
| v1.13.1 | 费用按节点而不是按每次尝试记 | `BudgetProperties` |
| v1.10 / v1.10.1 | 按操作的并发上限不生效，或非映射的上限被悄悄接受 | `WorkerLimitProperties` |
| v1.12.1 | 事件游标不查范围 | `EventPagingProperties` |
| v1.12.1 | 只初始化的命令建了库 | `InitOnlyProperties` |
| v1.8.1 | 审查运行器的签名判断错 | `ReviewerCallProperties` |
| v1.13.1 | 文本在子进程启动后才编码，编码失败时子进程卡住 | `SubprocessEncodingProperties` |
| v1.8.1 | 只有标点的引文算作有据 | `GroundingProperties` |
| v1.13.1 | 跨模型检查漏判 | `CrossModelProperties` |
| v1.5.1 | 全角、大小写、零宽字符、空白、反斜杠、重复或带 `./` 的斜杠、JSON 转义、网址编码让版本标记漏过 | `BlindReviewProperties` |
| v1.5.1 | 只有 BOM、零宽字符或空白的文件不算空 | `BlindReviewProperties` |
| v1.8.1 | 带 BOM 的选票被拒；嵌套极深的 JSON 抛出内部错误 | `ReviewVoteProperties` |

## 隐式不变量

“穷举”指在给定规模内把所有情况都跑一遍（小范围假设：多数错误在小例子里就会出现）。“随机”指用带种子的随机用例。

| 编号 | 不变量 | 方法 | 结果 |
|---|---|---|---|
| I1 | 任务只在所有依赖在当前修订号下成功以后才启动 | 随机 120 例，含失败、审批、多线程，按事件日志核对 | 成立 |
| I2 | 每次 `STARTED` 的尝试次数是上一次加 1，别的操作不改它 | 随机 80 例，含重试 | 成立 |
| I3 | 跑完的运行再跑一次，不写事件、状态不变 | 随机 80 例 | 成立 |
| I4 | `preflight` 预报能启动的任务，恰好就是所有任务都成功时 `run` 启动的任务 | 穷举 2 个节点以内的所有图、类型、起始状态和 `retry_safe`，3 个节点随机 300 例；`BJM_EXHAUSTIVE=1` 穷举 3 个节点 | 成立 |
| I5 | 最终状态符合模型：节点成功当且仅当它自己不失败且依赖都成功；依赖都成功但自己失败的，`retry_safe` 时为 `FAILED`，否则 `UNCERTAIN`；其余仍是 `PENDING` | 穷举 3 个节点以内的所有图、所有失败子集、`retry_safe` 两种；`BJM_EXHAUSTIVE=1` 到 4 个节点 | 成立 |
| I6 | 改了输入的 `edit` 恰好重置该节点及其全部下游，修订号各加 1；没改输入的 `edit` 什么也不写 | 随机 120 例 | 成立 |
| I7 | 上游改动以后，旧审批令牌一定被拒，指纹一定变；直接改库伪造的行，令牌也被拒 | 随机 60 例加一个固定例 | 成立 |
| I8 | 指纹和审批摘要用的 `_json` 与键的顺序无关、能原样解回；NaN 和无穷大被拒 | 随机 500 例 | 成立 |
| I9 | `_validated_graph` 接受每个合法的无环图，注入任一种缺陷（环、未知依赖、重复 ID、重复依赖、类型错、`retry_safe` 不是布尔、审批上的 `retry_on_interrupt`、`inputs` 不是对象、空 ID）后拒绝 | 随机 400 例 | 成立 |
| I10 | 令牌存在当且仅当节点在等审批；令牌以 `bjm_` 开头；没成功的节点没有输出；尝试次数不为负、修订号至少为 1；事件 ID 严格递增 | 每条引擎属性测试结束时都查 | 成立 |
| I11 | 并发数不超过线程数，也不超过每种操作的上限（按事件日志算，不靠计时） | 随机 80 例 | 成立 |
| I12 | 新引擎和旧引擎写出的事件逐条相同，状态和报错相同（令牌和时间戳除外） | 单线程随机 300 例（含审批、退回、改回原样、预算、上限、估价、重试）；多线程 150 例比最终状态 | 成立；唯一的差别见下面“有意的差别” |
| I13 | 盲评：干净材料逐字保留；A、B 是两份产出的某种排列；映射文件写明排列和材料摘要；两种顺序都会出现 | 随机 120 例 | 成立 |
| I14 | 收票：任何字节内容的选票都只会得到列出的几种结果之一，不会抛异常；重复键记为 `invalid_json` | 随机 300 例 | 成立 |
| I15 | `route` 接受的领域名，恰好是不超过 64 个字符的小写连字符名 | 随机 800 例，对照独立写的模型 | 成立 |
| I16 | `route` 每次返回新列表，调用方改了也不影响下次；`depth` 跟着 `complex`；检查项总以该意图自己的检查开头 | 随机 300 例 | 成立 |
| I17 | `evaluate` 给出 `READY` 时，没有失败、没有要重查的，必需检查的版本都在，必需检查都是 PASS 或允许的不适用 | 随机 1000 例 | 成立 |
| I18 | `evaluate` 的结论与检查的排列顺序无关 | 随机 600 例 | 成立 |
| I19 | 加一个非必需的检查，不论证据是什么，都不改变 `evaluate` 的结论 | 随机 600 例 | 成立 |
| I20 | 证据绑定的版本和当前版本不同时，结果是 `STALE`，不会是 PASS | 随机 300 例 | 成立 |
| I21 | `fingerprint` 按 64 KiB 分块读，结果等于整个文件的 SHA-256（含正好跨块边界的大小） | 随机 40 例 | 成立 |

## 反例

### 反例 1（已修）：非字符串的 `operation` 让节点永远停在 `RUNNING`

- 复现：图里任一任务节点的 `inputs.operation` 写成列表或对象，例如 `{"operation": ["a"]}`，然后 `run`。
- 旧行为：节点先被标成 `RUNNING`、处理函数已经执行，之后查估价表和并发上限时抛出 `TypeError: unhashable type`，节点留在 `RUNNING`。以后每次 `run` 都在恢复阶段再抛一次，这个运行再也跑不动。命令行的 `init` 直接打出 Python 内部错误。
- 修法：只有字符串的 `operation` 才参与估价、上限和审查器查找；列表或对象当作没有指定操作。改动在 `engine.py` 的 `_operation`、`reviewers.get_reviewer` 和 `workflow.py` 的 `preflight`。
- 测试：`NonStringOperationProperties`，修之前 26 个种子失败（1、2、3、4、8、14、15、18……）。

### 反例 2（未修，已记录）：先断行再 JSON 转义的版本标记能漏过盲评检查

- 复现：标记 `runs/v2/out.md`，材料里写 `{"path": "runs/v\n2/out.md"}`（JSON 里的 `\n` 是反斜杠加 n 两个字符）。`tests/test_properties.py` 里的 `test_counterexample_a_json_escaped_line_break_inside_a_marker` 就是这个例子，标为“预期失败”。
- 原因：v1.5.1 分别拦住了 JSON 转义的路径和中间断行的路径，但两者叠在一起时，文本里是字面的反斜杠加 n，统一斜杠以后成了 `/n`，和标记对不上。`references/blind-review.md` 列出的“查不到的写法”里没有这一种。
- 没有直接修：最简单的修法是比较前去掉 `\n`、`\t` 这类转义，但这会让 `C:\notes` 这样的正常 Windows 路径变成别的样子，可能误拦。要不要修、怎么修，留给维护者决定；修好以后那条测试会报“意外通过”，提醒把标记去掉。
- 随机测试的生成器因此不再产生“先插入换行再 JSON 转义”的写法，其余组合照常覆盖。20 倍规模（12,000 例）没有再找到别的反例。

### 反例 3（已修，审阅中发现）：新调度器在超时后仍启动同一轮挑中的任务

- 复现：三个互不依赖的节点按顺序为任务、审批、任务；准备审批内容耗时 100 毫秒，`timeout_seconds=0.05`。
- 旧行为（本 PR 第一版）：一轮扫描先挑中第一个任务，扫到审批时超过期限，记下 `RUN_TIMEOUT` 并取消运行，但这一轮挑中的任务仍在扫描结束后交给线程池，于是处理函数在超时之后才开始。`main` 上的旧引擎在处理审批之前就已启动它，没有这个问题。
- 修法：挑中任务时不写数据库；在每个审批之前和一轮结束时成批写下 `RUNNING`、提交、启动。启动前先查期限，已超时就把挑中的任务放回就绪列表，保持 `PENDING` 和原来的尝试次数。
- 测试：`TimeoutDispatchProperties`，在交给线程池的那一刻检查运行是否已被取消。修之前那个例子和随机图的第 37 号种子失败；`main` 的旧引擎和修好后都通过。

## 有意的差别

- `edit` 拒绝“会重复已完成的外部工作”时，报错里点名的节点：旧代码按集合的遍历顺序取第一个，每个进程都可能不同；现在按名字排序取第一个，每次相同。对照测试把这个节点名遮掉后比较。
