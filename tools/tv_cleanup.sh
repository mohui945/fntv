#!/bin/sh
export DISPLAY=:0
# 1) 停播放（走 IPC，让 mpv 自己退，避免留孤儿）
S=$(ls -t /tmp/fn-media-tv-mpv-*.sock 2>/dev/null | head -1)
if [ -n "$S" ]; then
    python3 - "$S" <<'PY'
import json, socket, sys
try:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(3); s.connect(sys.argv[1])
    s.sendall(json.dumps({"command": ["quit"]}).encode() + b"\n")
    print("已发 quit")
except Exception as e:
    print("quit 失败:", e)
PY
fi
sleep 2

# 2) 退出我手动拉起的影视TV（只杀本次那个实例）
P=$(pgrep -f "fnos-tv-media/main.py" | head -1)
if [ -n "$P" ]; then kill "$P" 2>/dev/null && echo "已退出影视TV pid=$P"; fi

# 3) 恢复 X 屏保原来设置（刚才为了截图临时关过）
xset s blank
xset s 600 600
xset q | grep -A2 -i "screen saver" | head -4

echo "--- 残留检查"
pgrep -af "mpv --no-config|fnos-tv-media/main.py" | grep -v "grep" | head -3
echo "--- 启动器"
pgrep -af "fnos-tv-launcher$" | head -2
