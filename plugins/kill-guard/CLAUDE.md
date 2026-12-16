# kill-guard —— 贡献者指南

- 规则和提示语都在 `hooks/kill_guard.py`。改规则前先想清楚两头：漏挡会让误杀重演，误挡会让 Claude 连提到这个词的命令都跑不了。
- 判断分两步：`Parser` 照 shell 语法拆出真正会执行的命令，`Guard` 按执行顺序逐条看，并记住哪些变量装着按名字找来的进程号。不要退回到用正则直接搜整段文字，那样分不清命令和引号、heredoc 里的文字。
- 改完运行用例，该挡的退出码是 2、该放的是 0；改了哪种写法就在 `BLOCK` 或 `ALLOW` 里补一条：

```bash
python3 plugins/kill-guard/tests/kill_guard_test.py
```

- 只用 Python 标准库，不引第三方依赖；要能在 macOS 自带的 Python 3.9 上运行。
- 改了行为就升 `plugin.json` 的版本号，写进 `RELEASE-NOTES.md`，README 中英两份一起改。
