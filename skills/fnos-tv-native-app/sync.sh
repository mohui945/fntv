#!/usr/bin/env bash
# 把技能目录同步进本仓库并推送 GitHub。
#
# 用法：
#   ./sync.sh <fnos-tv-native-app 技能目录> <fnos-webui-install 技能目录>
#   ./sync.sh                # 只提交并推送仓库当前状态（做一次快照）
#
# 行为：rsync 两个源目录进仓库对应位置（保留 README.md / sync.sh / .git / skills/），
#       有差异就 commit + push；无差异直接退出，不做空提交。
set -euo pipefail

REPO="$(cd "$(dirname "$0")" && pwd)"
cd "$REPO"

SRC_MAIN="${1:-}"
SRC_WEBUI="${2:-}"

if [ -n "$SRC_MAIN" ]; then
    [ -f "$SRC_MAIN/SKILL.md" ] || { echo "源目录不像技能目录（缺 SKILL.md）：$SRC_MAIN" >&2; exit 2; }
    rsync -a --delete \
        --exclude '.git' --exclude 'skills' --exclude 'README.md' --exclude 'sync.sh' \
        --exclude '.gitignore' \
        "$SRC_MAIN"/ "$REPO"/
fi

if [ -n "$SRC_WEBUI" ]; then
    [ -f "$SRC_WEBUI/SKILL.md" ] || { echo "源目录不像技能目录（缺 SKILL.md）：$SRC_WEBUI" >&2; exit 2; }
    mkdir -p "$REPO/skills/fnos-webui-install"
    rsync -a --delete --exclude '.git' \
        "$SRC_WEBUI"/ "$REPO/skills/fnos-webui-install"/
fi

if [ -z "$(git status --porcelain)" ]; then
    echo "无变化，跳过提交。"
    exit 0
fi

shift $# 2>/dev/null || true
git add -A
git -c user.name="${GIT_AUTHOR_NAME:-mohui945}" \
    -c user.email="${GIT_AUTHOR_EMAIL:-mohui945@users.noreply.github.com}" \
    commit -q -m "sync skills: $(date '+%Y-%m-%d %H:%M')"
git push origin HEAD:main
echo "已同步并推送：$(git log -1 --oneline)"
