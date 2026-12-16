# kill-guard 版本说明

## v0.2.0

判断方式从正则搜整段文字改成照 shell 语法拆出真正会执行的命令。

- 补上漏挡：`then`、`do`、`!`、`{` 之后和 `env`、`timeout`、`FOO=1` 等前缀之后的 `pkill`；`bash -c`、`eval`、`trap` 里的命令；`P=$(pgrep …); kill $P`；`for`、`while read` 逐个停；`xargs -I % kill %`。
- 去掉误挡：引号、注释、heredoc 正文里的文字，例如多行提交说明、`grep -E 'a|pkill'`、写进文件的内容；`command -v pkill`；`ssh` 远程命令里分号后面的部分。
- `pgrep -P <进程号>`、`ps -p <进程号>` 这类只按进程号查的，以及 `kill -0`，现在放行。
- 新增用例 `tests/kill_guard_test.py`。

## v0.1.0

初版，通过 `fomalhaut647-plugins` marketplace 首次发布。

- PreToolUse 钩子，匹配 Bash：挡住 `pkill`、`killall`、`… | xargs kill`、`kill $(pgrep|pidof|ps …)`，退出码 2 把原因和改法交给 Claude。
- 只认命令所在的位置，只是提到这个词的命令和 ssh 的远程命令不挡。
