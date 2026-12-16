# kill-guard

> [English version](README.en.md)

一个 Claude Code plugin，只含一个钩子：Claude 要执行的 Bash 命令里出现「按名字或命令行文字找进程再停」的写法时直接挡住，并告诉它改成按进程号停。

## 为什么需要

`pkill -f` 拿整条命令行做子串匹配。Mac 上几乎所有程序都在 `/Applications` 或 `Application Support` 下，路径里就含 cat、app 这些常见字母。一条 `pkill -f "cat"` 曾把 Claude 桌面端、所有并行会话、Chrome、微信一起杀掉，正在做的工作和没保存的内容全丢了。写在 CLAUDE.md 里的规矩靠模型自觉；开着跳过权限确认时，执行那一刻没有任何东西拦它。这个钩子在执行前把它挡住。

## 挡什么、放什么

| 挡住 | 放行 |
|---|---|
| `pkill …`、`killall …`（含完整路径，`sudo`、`env`、`timeout`、`FOO=1` 等前缀，`then`、`do`、`{` 之后，`bash -c '…'`、`eval`、`trap` 里面） | `kill <进程号>`、`kill $!`、`kill $(cat 进程号文件)` |
| `… \| xargs kill`（`ps \| grep \| xargs kill`、`pgrep \| xargs kill` 等） | `pgrep -fl`、`ps … \| grep …` 只列出来看 |
| `kill $(pgrep …)`、`kill $(pidof …)`、`kill $(ps …)` | `kill $(lsof -ti tcp:<端口> -sTCP:LISTEN)` 按端口只停监听者 |
| 先存变量再停：`P=$(pgrep …); kill $P`；逐个停：`for p in $(pgrep …)`、`pgrep … \| while read p` | `kill $(pgrep -P <进程号>)`、`kill $(ps -o pgid= -p <进程号>)` 这类只按进程号查的；`kill -0` 只看在不在 |

钩子照 shell 的语法把命令拆开，只看真正会执行的部分：引号里的文字、注释、heredoc 正文（例如多行的提交说明、写进文件的内容）只是提到这个词，不挡；同一条命令里用 heredoc 写出脚本又接着执行它的，照样看脚本内容。ssh 到别的机器执行的（引号里的远程命令）也不挡。挡住时命令不执行，Claude 收到原因和改法。

看不到的：早先写好的脚本文件里的内容、Python 等别的语言里停进程的代码、把进程号先写进文件再读出来停、拼成文字再交给 `sh` 执行（`awk '{print "kill "$1}' | sh`）、函数参数里传进来的进程号。

## 安装

本 plugin 通过 [`fomalhaut647-plugins`](../..) marketplace 分发：

```
/plugin marketplace add Fomalhaut647/plugins
/plugin install kill-guard@fomalhaut647-plugins
```

桌面端在「设置 → 插件」里同步本 marketplace 后启用 kill-guard。需要本机有 `python3`。

## 目录结构

```
plugins/kill-guard/
├── .claude-plugin/
│   └── plugin.json
├── hooks/
│   ├── hooks.json        # PreToolUse，匹配 Bash
│   └── kill_guard.py     # 判断规则和提示语
├── tests/
│   └── kill_guard_test.py  # 该挡和该放的用例
├── CLAUDE.md
├── README.md             # 本文件（中文）
├── README.en.md          # English
└── RELEASE-NOTES.md
```

## 许可证

MIT —— 见 [marketplace 根目录的 LICENSE](../../LICENSE)。
