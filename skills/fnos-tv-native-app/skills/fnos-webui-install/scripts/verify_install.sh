#!/bin/bash
# 安装后验收：版本 + 运行状态 + 关键路径可读 + 负载
# 用法：
#   verify_install.sh --profile laomi999 --app guangyapan-tv --version 2.8.8 \
#       [--path /vol1/1000/光鸭云盘] [--path ...] [--cpu]
# 退出码：0 全部通过；1 有失败项
set -u

PROFILE=""
APP=""
WANT_VERSION=""
PATHS=()
CHECK_CPU=0

while [ $# -gt 0 ]; do
    case "$1" in
        --profile) PROFILE="$2"; shift 2;;
        --app) APP="$2"; shift 2;;
        --version) WANT_VERSION="$2"; shift 2;;
        --path) PATHS+=("$2"); shift 2;;
        --cpu) CHECK_CPU=1; shift;;
        -h|--help) sed -n '2,8p' "$0"; exit 0;;
        *) echo "unknown arg: $1" >&2; exit 2;;
    esac
done

[ -n "${PROFILE}" ] && [ -n "${APP}" ] || { echo "需要 --profile 和 --app" >&2; exit 2; }

CLI="${FNOS_CLI:-/home/user/.doubao/agent_mode/workspace/.user_skills/fnos-cli/scripts/fnos-cli}"
[ -x "${CLI}" ] || { echo "找不到 fnos-cli：${CLI}（用 FNOS_CLI=... 指定）" >&2; exit 2; }

fail=0
say() { printf '%s %s\n' "$1" "$2"; }

status_json=$("${CLI}" --profile "${PROFILE}" app status "${APP}" 2>&1)
version=$(printf '%s' "${status_json}" | grep -m1 '"version"' | sed -E 's/.*"version"[[:space:]]*:[[:space:]]*"([^"]*)".*/\1/')
state=$(printf '%s' "${status_json}" | grep -m1 '"status"' | sed -E 's/.*"status"[[:space:]]*:[[:space:]]*"([^"]*)".*/\1/')

if [ -z "${version}" ]; then
    say "FAIL" "读不到应用状态：$(printf '%s' "${status_json}" | head -n 3)"
    exit 1
fi

if [ -n "${WANT_VERSION}" ] && [ "${version}" != "${WANT_VERSION}" ]; then
    say "FAIL" "版本 ${version}，期望 ${WANT_VERSION}"
    fail=1
else
    say "PASS" "版本 ${version}"
fi

if [ "${state}" = "running" ]; then
    say "PASS" "状态 running"
else
    say "FAIL" "状态 ${state}（不是 running）"
    fail=1
fi

for p in "${PATHS[@]+"${PATHS[@]}"}"; do
    out=$("${CLI}" --profile "${PROFILE}" file ls "$p" 2>&1)
    if printf '%s' "${out}" | grep -q '"name"'; then
        n=$(printf '%s' "${out}" | grep -c '"name"')
        say "PASS" "可读 ${p}（${n} 项）"
    else
        say "FAIL" "不可读 ${p}：$(printf '%s' "${out}" | head -n 2 | tr '\n' ' ')"
        fail=1
    fi
done

if [ "${CHECK_CPU}" = "1" ]; then
    cpu=$("${CLI}" --profile "${PROFILE}" monitor cpu 2>&1)
    load1=$(printf '%s' "${cpu}" | grep -m1 '"avg1min"' | sed -E 's/.*:[[:space:]]*([0-9.]+).*/\1/')
    busy=$(printf '%s' "${cpu}" | grep -m1 '"all"' | sed -E 's/.*:[[:space:]]*([0-9.]+).*/\1/')
    say "INFO" "CPU ${busy:-?}%  load1 ${load1:-?}"
fi

if [ "${fail}" = "0" ]; then
    say "OK" "验收通过"
else
    say "NG" "有失败项，去翻 install_callback / info.log"
fi
exit "${fail}"
