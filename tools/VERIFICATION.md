# 验证说明：修过的 bug、隐式不变量和反例

这份说明列出图执行器和协议脚本靠着、但代码里没写明的规则（不变量），每条怎么验证，以及找到的反例。所有检查都只用 Python 标准库。`tests/` 和 `graph-runtime/tests/` 下的测试随 CI 跑，包括新旧引擎对照；把旧 bug 放回去、加大一档的穷举和性能测量要在本地手动跑。

这份说明和 `tools/`、`benchmarks/` 一起在仓库里，不在发布的 ZIP 里。

## 怎么跑、怎么复现

- 引擎属性测试：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_properties.py'`
- 引擎不变量：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_invariants.py'`
- 新旧引擎逐事件对照：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_differential.py'`。旧引擎是 `graph-runtime/tests/engine_v0_2_1.py`，v1.13.1 的 `engine.py` 的原样副本；第一项测试先核它的 SHA-256，改动过就报错。副本随包走，所以 CI 和解压的 ZIP 里也会真的比。要和别的版本比，用 `BJM_DIFF_BASE=<标签或提交>` 从 git 读那一版的引擎；读不到，或者读到的和正在测的一模一样，就跳过，并写明原因。
- 状态机随机会话：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_state_model.py'`
- 外部输入的边界：`python3 -B -m unittest discover -s graph-runtime/tests -p 'test_boundaries.py'` 和 `python3 -B -m unittest tests.test_boundaries`。名字里带 `counterexample` 的是反例 7 到 12 修好之前找到的最小例子。
- 脚本属性测试：`python3 -B -m unittest tests.test_properties`
- 每条属性测试会跑很多个随机种子。失败时报告会写出种子号，用 `BJM_PROPERTY_SEED=<种子>` 只重放那一个。`BJM_PROPERTY_SCALE=10` 把每条的用例数乘 10，用来在本地多找反例。`BJM_EXHAUSTIVE=1` 把穷举的规模各加一个节点。
- 把旧 bug 放回代码看测试能不能抓到：`python3 -B tools/mutation_replay.py`。它在临时目录里改代码，不动工作区；默认按 CPU 数并行，`--jobs 1` 逐个跑。开跑前先核对每条补丁都还对得上当前代码，对不上的一次列全。
- 性能基线：`python3 -B benchmarks/baseline.py --out 结果.json`，测吞吐、P99、内存峰值、工作量计数和代码规模；`--root` 换一份代码，`--compare` 比较两次结果，`--growth` 看规模翻倍时用时怎么涨。约两分钟，机器要空闲。精简和提速之前的数据在 `benchmarks/results/phase2.json`，之后的在 `phase4.json`，两份用同一版脚本测。计数每次都相同；用时会随机器漂移，隔一小时测同一份代码能差 10% 到 15%，所以两份文件只用来比计数、代码规模和成倍的变化。
- 提速之后仍和提速前一样：三个 AI 代理各写了新旧引擎的随机对比，共约 1 万组，核对结果、数据库里的行、指纹和事件顺序，包括中断和截止时间。已知的不同只有这些，都没有改：截止时间恰好落在写 `BUDGET_REACHED` 的那一刻，可能少记一条 `RUN_TIMEOUT`（两版都不会再启动任务）；Python 3.11 上，嵌套到将近一千层的输出，能处理的层数少一层；别的程序写进库里的花费事件，键名要是用转义写的，不再计入；库里有损坏的行时，`approve` 可能先存好决定再报错。
- 变慢的地方：`worker_limits` 列了一两百个以上的操作时，每个任务多花约 0.1 到 0.3 毫秒；内存里最多多留一组上游输出。
- 比较两份代码的速度：`python3 -B benchmarks/paired.py 旧代码目录`，两份交替着测，给出比值的区间。机器吵的时候，旧代码和它自己的副本比，`own_history` 也显示过 0.88 倍；先做这种对照，比它小的差别不算数。
- 计时算不算数：`python3 -B benchmarks/contract.py --self-test`。`baseline.py` 每次先查这 12 条承诺（同步落盘、启动前先存 `RUNNING`、指纹齐全、并发上限、记住退回、花费精确等），有一条不成立就不出数字；`--self-test` 把引擎改坏 17 种，核对每种都被认出来。
- 性能：`python3 -B benchmarks/bench_engine.py`，加 `--engine 某个/engine.py` 可以测别的版本，加 `--chain N` 测 N 个节点的链。

## 修过的 bug 和对应的属性测试

下表除了写着 `test_scheduling.py` 的两行，每一行都写成了对一整类输入成立的性质，而不是一个写死的例子。标“防备”的几行没有出过错的记录，只防以后改丢。以前修过的 bug 没有全列进来，例如 v1.13.1 修的“Codex 在当前目录启动”，仍由 `test_v021_fixes.py` 里写死的例子看着。`tools/mutation_replay.py` 把下表每一行说的错误写法放回当前代码，另加五个开发中出现、没有发布过的，确认对应的测试会失败、改回来又通过。

| 修复版本 | bug | 测试 |
|---|---|---|
| v1.14.0 | `inputs.operation` 是列表或对象时，节点永远停在 `RUNNING`，CLI 打出 Python 内部错误 | `NonStringOperationProperties` |
| v1.14.0 | 处理函数里调用 `sys.exit()`、从收到的节点里取走引擎还要用的栏、`InputRejected` 的说明不是合法 UTF-8、`cost_usd` 是超出浮点数范围的整数、异常上的 `cost_usd` 取不出来，都让 `run` 退出，已启动的节点停在 `RUNNING`；处理函数抛出 `KeyboardInterrupt` 时 `run` 不结束 | `HandlerOutcomeProperties` |
| v1.14.0 | 几笔花费加起来超出浮点数范围，以后每次 `run` 都报 `OverflowError` 退出 | `BudgetProperties` |
| v1.14.0 | 产出是 JSON 时，用 `\uXXXX` 写的中文标记、被 `\n` 这类转义断开的标记漏过盲评检查 | `BlindReviewProperties` |
| v1.5.1 / v1.8.1 | 审批令牌可能以 `-` 开头，命令行把它当成选项 | `TokenProperties` |
| v1.9.1 | 退回过的内容改回原样后又被送审 | `ApprovalProperties` |
| v1.8.1 | 含孤立代理字符的输出让 `run` 报 `UnicodeEncodeError` 退出，节点停在 `RUNNING` | `OutputEncodingProperties` |
| v1.8.1 | `InputRejected` 丢了原因 | `InterruptProperties` |
| v1.13.1 | 取消后不看 `retry_on_interrupt` | `InterruptProperties` |
| v1.13.1 | 费用按节点而不是按每次尝试记 | `BudgetProperties` |
| v1.10.1 | 不是映射的上限（例如键值对的列表）被悄悄接受 | `WorkerLimitProperties` |
| 防备 | 按操作的并发上限不生效（v1.10 加的上限） | `WorkerLimitProperties` |
| 防备 | 事件游标不查范围（v1.11 加游标时就查了） | `EventPagingProperties` |
| 防备 | 结果没有马上提交，要等到下一次写入 | `test_scheduling.py` |
| 防备 | 调用方从外面取消以后，仍然开始新的一轮派发 | `test_scheduling.py` |
| 防备 | 有任务没有空位启动时，没有查期限 | `test_differential.py` |
| v1.12.1 | `init` 以外的命令遇到空文件也会建库 | `InitOnlyProperties` |
| v1.8.1 | `retry` 不接受可重试的 `UNCERTAIN` 节点 | `RetryProperties` |
| v1.13.1 | 两个参数再接 `cancel_event` 的审查函数被按三个参数调用 | `ReviewerCallProperties` |
| v1.13.1 | 文本在子进程启动后才编码，编码失败时子进程卡住 | `SubprocessEncodingProperties` |
| v1.8.1 | 只有标点的引文算作有据 | `GroundingProperties` |
| v1.13.1 | 跨模型检查漏判 | `CrossModelProperties` |
| v1.5.1 | 全角、大小写、零宽字符、空白、反斜杠、重复或带 `./` 的斜杠、JSON 转义、网址编码让版本标记漏过 | `BlindReviewProperties` |
| v1.5.1 | 只有 BOM、零宽字符或空白的文件不算空 | `BlindReviewProperties` |
| v1.8.1 | 带 BOM 的选票被拒；嵌套极深的 JSON 抛出内部错误 | `ReviewVoteProperties` |
| v1.13.1 | 旧库里的花费只存在输出里，`edit` 清掉输出就丢了 | `test_boundaries.NumberProperties` |
| 未发布 | 写错或借来的节点键被丢掉，先后顺序或审批跟着没了 | `GraphFileProperties` |
| 未发布 | 带 BOM 的任务图、检查点被拒 | `GraphFileProperties`、`CheckpointKeyProperties` |
| 未发布 | 几百位的 `timeout_seconds` 打出内部错误 | `test_boundaries.NumberProperties` |
| 未发布 | 换了写法的停止、阻塞原因被丢掉，停下的任务判成 `READY` | `CheckpointKeyProperties` |
| 防备 | `edit` 没有重置下游；中断后重做不可重试的工作；`RUNNING` 没存就启动；操作只存了一半；操作没记日志 | `StateMachineProperties` |

## 隐式不变量

“穷举”指在给定规模内把所有情况都跑一遍（小范围假设：多数错误在小例子里就会出现）。“随机”指用带种子的随机用例。

| 编号 | 不变量 | 方法 | 结果 |
|---|---|---|---|
| I1 | 任务只在所有依赖在当前修订号下成功以后才启动 | 随机 120 例，含失败、审批、改稿、多线程，按事件日志核对 | 成立 |
| I2 | 每次 `STARTED` 的尝试次数是上一次加 1，别的操作不改它 | 随机 80 例，含重试和改稿 | 成立 |
| I3 | 跑完的运行再跑一次，不写事件、状态不变 | 随机 80 例，含失败和等审批的 | 成立 |
| I4 | `preflight` 预报能启动的任务，恰好就是所有任务都成功时 `run` 启动的任务 | 穷举 2 个节点以内的所有图、类型、起始状态和 `retry_safe`，3 个节点随机 300 例；`BJM_EXHAUSTIVE=1` 穷举 3 个节点 | 成立 |
| I5 | 最终状态符合模型：节点成功当且仅当它自己不失败且依赖都成功；依赖都成功但自己失败的，`retry_safe` 时为 `FAILED`，否则 `UNCERTAIN`；其余仍是 `PENDING` | 穷举 3 个节点以内的所有图、所有失败子集、`retry_safe` 两种；`BJM_EXHAUSTIVE=1` 到 4 个节点 | 成立 |
| I6 | 改了输入的 `edit` 恰好重置该节点及其全部下游，修订号各加 1；没改输入的 `edit` 什么也不写 | 随机 120 例 | 成立 |
| I7 | 上游改动以后，旧审批令牌一定被拒，指纹一定变；直接改库伪造的行，令牌也被拒 | 随机 60 例加一个固定例 | 成立 |
| I8 | 指纹和审批摘要用的 `_json` 与键的顺序无关、能原样解回；NaN 和无穷大被拒 | 随机 500 例 | 成立 |
| I9 | `_validated_graph` 接受每个合法的无环图，注入任一种缺陷（环、未知依赖、重复 ID、重复依赖、类型错、`retry_safe` 不是布尔、审批上的 `retry_on_interrupt`、`inputs` 不是对象、空 ID）后拒绝 | 随机 400 例 | 成立 |
| I10 | 令牌存在当且仅当节点在等审批；令牌以 `bjm_` 开头；没成功的节点没有输出；尝试次数不为负、修订号至少为 1；事件 ID 严格递增 | `test_properties.py`、`test_invariants.py` 里每个用到运行库的测试结束时都查（自己动手改过节点状态的除外） | 成立 |
| I11 | 并发数不超过线程数，也不超过每种操作的上限（按事件日志算，不靠计时） | 随机 80 例 | 成立 |
| I12 | 新引擎和旧引擎写出的事件逐条相同，状态和报错相同（令牌和时间戳除外） | 单线程随机 300 例（含审批、退回、改回原样、预算、上限、估价、重试）；假时钟下期限在准备审批时到点的随机 300 例；多线程 150 例比最终状态 | 在这三种测法覆盖的范围内成立；已知的差别见下面“有意的差别” |
| I13 | 盲评：干净材料逐字保留；A、B 是两份产出的某种排列；映射文件写明排列和材料摘要；两种顺序都会出现 | 随机 120 例 | 成立 |
| I14 | 收票：任何字节内容的选票都只会得到列出的几种结果之一，不会抛异常；重复键记为 `invalid_json` | 随机 300 例 | 成立 |
| I15 | `route` 接受的领域名，恰好是不超过 64 个字符的小写连字符名 | 随机 800 例，对照独立写的模型；约三成是 63 到 65 个字符的 | 成立 |
| I16 | `route` 每次返回新列表，调用方改了也不影响下次；`depth` 跟着 `complex`；检查项总以该意图自己的检查开头 | 随机 300 例 | 成立 |
| I17 | `evaluate` 给出 `READY` 时，没有失败、没有要重查的，必需检查的版本都在，必需检查都是 PASS 或允许的不适用 | 随机 1000 例 | 成立 |
| I18 | `evaluate` 的结论与检查的排列顺序无关 | 随机 600 例 | 成立 |
| I19 | 加一个非必需的检查，不论证据是什么，都不改变 `evaluate` 的结论 | 随机 600 例 | 成立 |
| I20 | 证据绑定的版本和当前版本不同时，结果是 `STALE`，不会是 PASS | 随机 300 例 | 成立 |
| I21 | `fingerprint` 按 64 KiB 分块读，结果等于整个文件的 SHA-256（含正好跨块边界的大小） | 随机 40 例 | 成立 |
| I22 | 只凭事件日志就能重放出每个节点的状态、尝试次数和修订号，而且每一步都是允许的转换 | 随机 100 段会话，每段 14 个操作，混合 `run`、`edit`、`retry`、`resolve`、`approve`、`reject`，同一个库里两次运行交错 | 成立 |
| I23 | 被拒绝的操作不改数据库的任何一行 | 同上 | 成立 |
| I24 | 不是 `PENDING` 的节点，依赖全部是 `SUCCEEDED`；同一个库里别的运行不受影响 | 同上 | 成立 |
| I25 | 不可重试的任务，可能有外部影响的执行最多一次（`InputRejected` 承诺没有影响，不算） | 同上，加上 I26 的崩溃 | 成立 |
| I26 | 进程死在任何一条数据库语句或提交上，留下的状态仍满足 I22、I24、I25，下一次 `run` 之后没有节点停在 `RUNNING` | 随机 100 段会话，每段 10 次，在随机的语句上中断；是模拟的，不是真的杀进程或断电 | 成立 |
| I27 | Claude、Codex 返回任何 JSON，适配器要么读出有据的报告，要么报自己的错误 | 随机各 2000 例 | 成立（反例 7、10 已修） |
| I28 | 收票计数：每票恰好算一次，按版本算，不受 A、B 对调影响 | 随机 300 例 | 成立 |

## 反例

### 反例 1（已修）：非字符串的 `operation` 让节点永远停在 `RUNNING`

- 复现：图里任一任务节点的 `inputs.operation` 写成列表或对象，例如 `{"operation": ["a"]}`，然后 `run`。
- 旧行为：节点先被标成 `RUNNING`、处理函数已经执行，之后查估价表时抛出 `TypeError: unhashable type`，节点留在 `RUNNING`。以后每次 `run` 都在恢复阶段再抛一次，这个运行再也跑不动。命令行的 `init` 直接打出 Python 内部错误。
- 修法：只有字符串的 `operation` 才参与估价、上限和审查器查找；列表或对象当作没有指定操作。改动在 `engine.py` 的 `_operation`、`reviewers.get_reviewer` 和 `workflow.py` 的 `preflight`。
- 测试：`NonStringOperationProperties`，修之前 26 个种子失败（1、2、3、4、8、14、15、18……）。

### 反例 2（v1.14.0 已修）：JSON 转义能让版本标记漏过盲评检查

- 复现一：标记 `runs/v2/out.md`，材料里写 `{"path": "runs/v\n2/out.md"}`（JSON 里的 `\n` 是反斜杠加 n 两个字符）。v1.5.1 分别拦住了 JSON 转义的路径和中间断行的路径，但两者叠在一起时，文本里是字面的反斜杠加 n，统一斜杠以后成了 `/n`，和标记对不上。`tests/test_properties.py` 里的 `test_counterexample_a_json_escaped_line_break_inside_a_marker` 就是这个例子，修好以前标为“预期失败”。
- 复现二（发版前复核时找到）：标记是中文，例如 `新流程`，材料是 JSON，中文写成 `\u65b0\u6d41\u7a0b`。不少程序默认就这样输出，这比复现一常见得多。
- 修法：比较时多查一种写法，把正文按 JSON 字符串的转义规则解一层（`\uXXXX`、`\n`、`\t`、`\\`、`\/` 等，连同一个字用两个 `\uXXXX` 写的）。原来的几种写法照样查，所以只会多拦，不会少拦。代价是可能多拦：正文里本来就写着反斜杠、解开以后碰巧凑成标记的，也会被拦。
- 测试：`BlindReviewProperties`。随机测试的生成器现在也产生“整段按 JSON 写出”的写法（`\uXXXX` 大小写都有），约三成标记带中文，20 倍规模（12,000 例）没有再找到反例。只解一层，JSON 里再装一段 JSON 的仍然查不到，写在 `references/blind-review.md` 的“查不到的写法”里。

### 反例 3（发布前已修）：新调度器在超时后仍启动同一轮挑中的任务

- 复现：三个互不依赖的节点按顺序为任务、审批、任务；准备审批内容的用时超过 `timeout_seconds`（测试里是 1 秒对 0.5 秒，机器偶尔卡一下也不会误报）。
- 开发中的一版（没有发布过）：一轮扫描先挑中第一个任务，扫到审批时超过期限，记下 `RUN_TIMEOUT` 并取消运行，但这一轮挑中的任务仍在扫描结束后交给线程池，于是处理函数在超时之后才开始。v1.13.1 的引擎在处理审批之前就已启动它，没有这个问题。
- 修法：挑中任务时不写数据库；在每个审批之前和一轮结束时，把挑中的逐个写下 `RUNNING`、提交、启动。每启动一个以前先查期限，已超时就把还没启动的放回就绪列表，保持 `PENDING` 和原来的尝试次数。
- 测试：`TimeoutDispatchProperties`，在交给线程池的那一刻检查运行是否已被取消。修之前那个例子和随机图的第 37 号种子失败，v1.13.1 的引擎和修好后都通过。另有一项用假时钟让期限落在挑中和启动之间，核对没有任务晚启动。这一项 v1.13.1 过不去：它先查期限、再算指纹、然后启动，所以可能有一个任务晚启动，晚的只是算一次指纹的工夫，实际用起来看不出来。

### 反例 4（发布前已修）：一次中断牵连同一轮挑中的所有任务

- 复现：四个互不依赖、不可重试的任务，`--workers 4`，在第一个任务交给线程池的当口按 Ctrl-C，或者线程池起不了线程。
- 开发中的一版（没有发布过）：一轮挑中的任务先全部记成 `RUNNING`，再一个个交出去，所以四个任务的处理函数一个都没跑，却都成了 `UNCERTAIN`，要人逐个核对；给了 `--call-cost-estimate-usd` 时，每个还会按估算数记一笔。v1.13.1 是逐个登记、逐个交出，一次最多留下一个。
- 修法：改回逐个登记、逐个交出，每个审批也单独提交。
- 测试：`InterruptProperties` 的 `test_an_interrupt_during_dispatch_touches_only_the_task_being_handed_over`，在随机图的随机一次交接上中断或抛出线程池的错误，核对还没交出去的任务仍是 `PENDING`、尝试次数没变。修之前 200 个种子里有 13 个失败。审批那一处由 `test_scheduling.py` 的 `test_an_approval_is_saved_before_the_next_one_is_prepared` 看着。

### 反例 5（发布前已修）：没有空位时，每个审批前都多查一次期限

- 复现：`--workers 1`，四个互不依赖的节点按顺序为任务、任务、审批、审批。第一个任务可以重试、`retry_on_interrupt` 为 `false`，一启动就失败；准备第一个审批的时间超过 `timeout_seconds`。
- 开发中的一版（没有发布过）：第二个任务没有空位，新调度器就在每个审批之前、这一轮结束时各多查一次期限，在第二个审批前发现超时、取消了运行。第二个审批这次没有提出；第一个任务早就失败了，却按“被打断”记成 `UNCERTAIN`，而 v1.13.1 只在路过任务时查，记的是 `FAILED`，两个审批都提出。
- 修法：两个审批之间有没查过的任务才查，和 v1.13.1 查的地方一样。
- 测试：`test_differential.py` 的 `test_a_call_that_failed_before_the_deadline_is_stored_as_failed`，和一项随机对照（只有准备审批时时钟才走）。修之前随机对照的 300 个种子里有 13 个失败。

### 反例 6（v1.14.0 之后已修）：预算正好等于几次调用的花费时，多派发一次

- 复现：`--workers 1`，每次调用估价 0.7，`--max-cost-usd 2.1`。旧引擎（v0.2.1、v0.2.2 都这样）派发 4 次，应是 3 次；估价 0.1、上限 1.0 时派发 11 次，应是 10 次。
- 原因：花费按浮点数累加，三个 0.7 加起来略小于 2.1，没有“达到上限”。换成 `math.fsum` 也不够：0.7 这个浮点数本身就略小于 0.7。
- 修法：每笔花费和上限都按写出来的十进制数（`repr`）换成 `Decimal` 再累加、再比较；写进事件的仍是普通数字。
- 测试：`BudgetProperties` 的 `test_a_budget_worth_n_calls_starts_n_calls`，三个固定例加随机的价格、次数和续跑位置。

反例 7 到 12 是同一批找到、同一批修的（v1.14.0 之后）。下面写的“行为”都是修之前的。测试在两处 `test_boundaries.py`。

### 反例 7（v1.14.0 之后已修）：CLI 报的整数超出浮点数范围，付过费的报告丢掉

- 复现：Claude 的结果里 `total_cost_usd` 或 `duration_ms` 是 `10**309` 这样的整数，其余都正常。
- 行为：`claude_review._extract_metrics` 抛出 `OverflowError`，有效的报告丢掉；调用本来就失败时，真正的原因也被它盖住。引擎（v1.14.0）和 `timeout_seconds` 修过同样的问题，这里漏了。真实 CLI 没见过这样的数。
- 修法：改用引擎的 `_valid_cost`，放不进浮点数的当作没有报。

### 反例 8（v1.14.0 之后已修）：键里两个字母写反，审批没了

- 复现：`{"id": "send", "dpes": ["gate"]}`，`init` 照收，`send` 不等 `gate` 就跑；`{"id": "gate", "kidn": "approval"}` 成了普通任务。
- 原因：`_misspelled_node_key` 的相似度门槛是 0.8，四个字母的键写反两个只有 0.75。`deps`、`kind` 各有三种写反都漏，`retry_safe`、`retry_on_interrupt` 不漏。少写、多写一个字母都拦得住（已穷举）。
- 修法：相邻两个字母写反也算写错。审查时又找到同类的 `dependancies`、`prerequisite`、`blocked_on`，以及写成 `node_type`、`tpye` 的审批，一并拦住。`required`、`dependents` 这类近似的普通键照收。用旧版登记过的运行不受影响，里面已经丢掉的审批也不会补回来。

### 反例 9（v1.14.0 之后已修）：任务图里重复的键，审批没了

- 复现：`{"id": "send", "deps": ["gate"], "deps": []}`，`gate` 是审批。Python 读 JSON 时留最后一个，`send` 不等审批就跑。
- `scripts/` 下两个读 JSON 的脚本都拒绝重复的键，图执行器的 `init`、`edit`、`resolve` 不查。
- 修法：三处都拒绝重复的键，嵌套在里面的也查。

### 反例 10（v1.14.0 之后已修）：嵌套极深的 JSON 是 Python 内部错误

- 复现一：命令行 `edit`、`resolve` 的参数是 20 万个 `[`，打出 `RecursionError`；`init` 读文件时没有这个问题。
- 复现二：Codex 的最后一条消息是同样的内容，适配器抛 `RecursionError`；Claude 适配器会报成报告错误。节点照样停在失败状态，只是说不清原因。
- 修法：两处都接住 `RecursionError`，报成普通错误。

### 反例 11（v1.14.0 之后已修）：检查点里的关口换个写法就失效

- 复现：`external_action` 写成 `externalAction`，没有审批也判 `READY`；`requires_isolation` 写成 `requiresIsolation`，没有隔离审查也判 `READY`；`max_revisions: 0` 写成 `maxRevisions: 0`，该停下的判成 `REVISE`。
- 和已修的“停止原因换了写法”是同一类，那次只修了 `stop_reason`、`blocked_reason`。
- 修法：这几个键（加上 `revision_count`）换写法、错一两个字母都报错；检查项上名字含 `isolat`、值为 `true` 的未知键也报错。**没有拦**换了说法的修订上限，例如 `maximum_revisions`、`revision_limit`，写在 `references/runtime.md`；它们最多让 `STOPPED` 变成 `REVISE`，不会变成 `READY`。代价是 `external_action_id` 这类紧贴着关口名字的备注键也会被拒。

### 反例 12（v1.14.0 之后已修）：变体选择符能藏住版本标记

- 复现：标记 `prodrun9`，材料里写 `prod<U+FE0F>run9`，看起来一样，盲评检查放行。
- 原因：`drop_format_characters` 只去掉 Cf 类字符，U+FE0F 是 Mn 类。U+034F、U+180B、U+115F、U+3164、U+E0100 也一样。`references/blind-review.md` 的“查不到的写法”没有列出这一种。
- 修法：Unicode 定为“默认可忽略”的字符全部去掉再比，归一化之前先去一遍。只有这类字符的文件现在算空文件。空字符、盲文空格 U+2800 仍然能藏住标记，已写进“查不到的写法”。另有一种不自然的写法反而从拦变成放行：标记末尾的字母后面夹一个不可见字符、再跟组合重音（显示出来是另一个字母）；没有那个不可见字符时，新旧版本都放行。

### 存疑，没有写成测试

- 任务图顶层的 `edges` 会被悄悄忽略，节点的 `parents`、`upstream`、`prereqs`、`depends_upon` 等叫法也会。要不要拦是设计取舍。
- Codex 报告里重复的 `findings` 键只留最后一个，前面的意见会丢。

## 有意的差别

- 预算正好等于几次调用的花费时：旧引擎可能多派发一次，见反例 6。对照测试用的花费和上限（0.3、0.4 对 0.5、2.0）没有碰到这种差别。
- 运行期间锁文件被人删掉、另一个进程又 `edit` 了还没轮到的节点：旧引擎每一轮重读库，会用新稿；新引擎用内存里的图，按旧稿做，库里存的却是新稿，也没有提示。程序没有为这种情形加检查，`graph-runtime/README.md` 写明运行期间不要删锁文件。
- `edit` 拒绝“会重复已完成的外部工作”时，报错里点名的节点：旧代码按集合的遍历顺序取第一个，每个进程都可能不同；现在按名字排序取第一个，每次相同。对照测试把这个节点名遮掉后比较。
- 对照测试不含中断和中途出错，`--run-timeout` 只对照了期限在准备审批时到点的情形。这几处另有差别：期限正好落在一轮挑任务的当中时（每挑一个要算一次指纹），旧引擎挑一个启动一个，正在挑的那个会晚启动；新引擎挑完（最多 `--workers` 个）才启动，这一轮挑中还没启动的都留在 `PENDING`，排在后面的审批这次也不提出，下次 `run` 再来；期限正好落在启动一个任务的当口、又有别的任务在等空位时，旧引擎当场记下超时，新引擎要到下一次查期限才发现，所以这个任务要是马上自己失败，标了 `retry_safe`、又把 `retry_on_interrupt` 设成 `false` 的，记的是 `FAILED` 而不是 `UNCERTAIN`，排在后面的审批也可能照常提出；一轮派发中途出错时，这一轮还没启动的任务都留在 `PENDING`，还没写进数据库的审批下次重提，旧引擎这时可能已经启动了前几个，它们的结果会丢。
- Python 3.10、3.11 上，输出嵌套到将近 1000 层、再深两三层就会被拒收的那几种深度：旧引擎能交给下游，新引擎读它时多了几层调用，`run` 会报 `RecursionError` 退出，要用 `edit` 改上游那个节点才能继续（它没标 `retry_safe` 就改不了，只能另开一次运行）。3.12、3.13 上没有这个差别。
- 处理函数改动自己收到的节点：旧引擎接着用改过的，动了 `retry_safe`、`operation`，这一次记成 `FAILED` 还是 `UNCERTAIN`、算多少估算花费都跟着变，取走 `inputs` 就报错退出；新引擎给处理函数的是一份拷贝，改了不影响。
