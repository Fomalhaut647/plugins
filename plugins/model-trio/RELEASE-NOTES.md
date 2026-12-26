# model-trio 版本说明

## v0.2.0

同一条消息里发出的多个只读调用现在真正并行。

- **破坏性变更**：工具 `codex` 拆成 `codex_read`（只读调研）、`codex_review`（审查）、`codex_write`（写代码），不再有 `mode` 参数。权限规则里写过 `mcp__plugin_model-trio_peers__codex` 的要改成新名字。
- `antigravity`、`codex_read`、`codex_review` 标为只读，Claude Code 会并行执行它们。
- `codex_write` 在服务器里排队，逐个执行；前一个转到后台后，下一个也不会提前启动。
- Antigravity 每次调用各用一个工作目录，并行时不会互相覆盖临时文件。
- 修复：调用刚发出、子进程还没启动时取消，取消会丢失；子进程恰好结束时取消，服务器可能退出，连累其他调用。

为什么：一次发出 3 个 Gemini 调用，实际是前一个结束后才启动下一个。Claude Code 只并行执行标了只读的 MCP 工具，而标记按工具生效，所以能改文件的调用要拆成单独的工具。

## v0.1.0

初版，通过 `fomalhaut647-plugins` marketplace 首次发布。

- 新增一个本地 MCP 服务器，带两个工具：`codex` 把任务交给本机的 Codex 命令行（只读调研、写代码、审查三种模式，都限制在沙箱里），`antigravity` 向本机的 Antigravity 命令行提问或请它出方案（只读）。两个工具都等对方做完后返回它的汇报，都能续接上一次会话。
- 新增 skill `model-trio:codex`：什么活交给 Codex、任务书写什么、交回后怎么核实、审查发现怎么分级。只在用户的话里明确提到 Codex 时启用。它取代 `agent-team:codex`（在 agent-team 5.0.0 里删除）。
- 新增 skill `model-trio:antigravity`：请 Gemini 独立出一份方案，或给界面文案和交互提修改意见，结果由 Claude 核实后采纳。只在用户的话里明确提到 Antigravity、agy 或 Gemini 时启用。

为什么：用户的决定。分工照数字生命卡兹克[讲三家模型协同的文章](https://mp.weixin.qq.com/s/gwj0xLNHPfToQnQJN7IkMA)：Claude 站在中间，Codex 做严谨的硬活，Gemini 当军师。
