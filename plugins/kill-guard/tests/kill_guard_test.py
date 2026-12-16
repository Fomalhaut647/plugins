"""kill-guard 的用例：只把命令文字喂给钩子，不执行任何一条。

运行：python3 plugins/kill-guard/tests/kill_guard_test.py
"""
import json, pathlib, subprocess, sys

HOOK = pathlib.Path(__file__).resolve().parent.parent / "hooks" / "kill_guard.py"

BLOCK = r"""
pkill -f cat
killall Finder
sudo pkill node
sudo -u root pkill node
/usr/bin/pkill -x foo
\pkill foo
cd /tmp && pkill foo
sleep 1 & pkill foo
(pkill foo)
echo "$(pkill foo)"
ps aux | grep foo | awk '{print $2}' | xargs kill
pgrep foo | xargs kill -9
pgrep foo | xargs -n 1 sudo kill
pgrep foo | xargs -I{} kill {}
pgrep foo | xargs -I % kill %
pgrep foo | xargs -I % sh -c 'echo %; kill %'
kill $(pgrep foo)
kill -9 $(pidof foo)
kill $(ps aux | grep foo)
kill `pgrep foo`
kill "$(pgrep -u me foo | head -1)"
if true; then pkill foo; fi
if pgrep foo; then :; else pkill foo; fi
for i in 1; do pkill foo; done
! pkill foo
{ pkill foo; }
time -p pkill foo
FOO=1 pkill foo
env A=1 pkill foo
timeout 5 pkill foo
timeout -s KILL 5 pkill foo
nohup nice -n 5 pkill foo
bash -c 'pkill foo'
/bin/zsh -lc "cd /tmp; pkill foo"
eval "pkill foo"
trap 'pkill foo' EXIT
stop() { pkill foo; }; stop
function stop { pkill foo; }
case $1 in stop) pkill foo;; esac
for p in $(pgrep foo); do kill $p; done
for p in $(ps aux | grep foo | awk '{print $2}'); do echo $p; kill -9 "$p" 2>/dev/null; done
P=$(pgrep foo); kill $P
P=$(pgrep foo) && [ -n "$P" ] && kill "$P"
P=($(pgrep foo)); kill "${P[@]}"
export P=$(pgrep foo); kill ${P}
P=$(pgrep foo); Q=$(echo $P | head -1); kill $Q
P=$(pgrep foo); bash -c "kill $P"
pgrep foo | while read p; do kill $p; done
ps aux | grep foo | while IFS= read -r a b c; do if true; then kill $b; fi; done
while read -r p; do kill $p; done < <(pgrep foo)
while read -r p; do kill $p; done <<< "$(pgrep foo)"
mapfile -t P < <(pgrep foo); kill "${P[@]}"
""".strip().split("\n") + [
    "echo hi\npkill foo", "pgrep foo |\n  xargs kill", "for p in $(pgrep foo)\ndo\n  kill $p\ndone",
    "bash <<'EOF'\npkill foo\nEOF", "cat <<EOF\n$(pkill foo)\nEOF", "cat > a <<'EOF'\ndon't\nEOF\npkill foo",
    "echo a # don't\npkill foo", "echo $((1<<2))\npkill foo", "sudo \\\n  pkill foo",
    "cat > /tmp/a.sh <<'EOF'\n#!/bin/zsh\npkill foo\nEOF\nchmod +x /tmp/a.sh; /tmp/a.sh",
    "tee a.sh <<'EOF' >/dev/null\npkill foo\n./a.sh\nEOF\nbash -e a.sh",
]

ALLOW = r"""
kill 12345
kill $!
kill -- -$PGID
kill $(cat server.pid)
P=$!; sleep 1; kill $P
P=$(cat server.pid); kill $P
P=$(pgrep foo); echo $P; P=$!; kill $P
P=$(pgrep foo); kill -0 $P
pgrep foo; kill 123
pgrep -fl foo
ps aux | grep foo
ps aux | grep foo | while read a b; do echo $b; done
for p in 12 34; do kill $p; done
kill $(lsof -ti tcp:8000 -sTCP:LISTEN)
P=$(lsof -ti tcp:8000 -sTCP:LISTEN); [ -n "$P" ] && kill $P
for p in $(lsof -ti tcp:8000 -sTCP:LISTEN); do kill $p; done
kill -- -$(ps -o pgid= -p $PID | tr -d ' ')
for c in $(pgrep -P $PID); do kill $c; done
grep pkill file
grep -E 'foo|pkill|killall' file
rg "(pkill|killall)" .
[[ $a =~ (x|pkill) ]] && echo yes
echo "别用 pkill"
echo '不要用 (pkill)'
echo "先 ps；然后 (killall) | xargs kill"
echo hi # ; pkill foo
command -v pkill
which pkill; man killall
A=(pkill killall); echo ${A[0]}
case $1 in pkill) echo a;; killall) echo b;; esac
ssh host 'pkill foo'
ssh host 'cd /tmp; pkill foo; kill $(pgrep bar)'
python3 -c 'print("a"); s = "(pkill)"'
""".strip().split("\n") + [
    "cat > notes.md <<'EOF'\npkill 会误杀\nkill $(pgrep foo)\nEOF", "cat <<-EOF\n\tpkill foo\n\tEOF\necho ok",
    "git commit -m '说明\npkill 已禁用'", 'git commit -m "说明\nkillall 已禁用"',
    "git commit -m \"$(cat <<'EOF'\ndon't use (\npkill foo\nEOF\n)\"", "ssh host <<'EOF'\npkill foo\nEOF",
    "cat > a.sh <<'EOF'\n#!/bin/zsh\npkill foo\nEOF\nchmod +x a.sh; cat a.sh",
    "cat > a.py <<'EOF'\n#!/usr/bin/env python3\nx = \"\"\"\npkill foo\n\"\"\"\nEOF\n./a.py",
    "python3 - <<'EOF'\nx = '''\npkill foo\n'''\nEOF",
]


def main():
    failures = 0
    for want, commands in ((2, BLOCK), (0, ALLOW)):
        for command in commands:
            r = subprocess.run([sys.executable, str(HOOK)], input=json.dumps({"tool_input": {"command": command}}),
                               capture_output=True, text=True)
            if r.returncode != want:
                failures += 1
                print("期望 %d，实际 %d：%r\n%s" % (want, r.returncode, command, r.stderr[-400:]))
    print("%d 条，%d 条不符" % (len(BLOCK) + len(ALLOW), failures))
    sys.exit(bool(failures))


if __name__ == "__main__":
    main()
