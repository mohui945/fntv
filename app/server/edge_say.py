#!/usr/bin/env python3
"""把一句话合成播音腔语音（edge-tts，微软神经语音，免费无需 key）。

用法（由 tts_engine 调用，跑在 edge-tts 自己的 venv 里）：
    python edge_say.py --text "要念的话" --out /tmp/x.mp3 [--voice zh-CN-XiaoxiaoNeural]

输出是 mp3，tts_engine 再转 wav 交给 paplay。失败时返回非 0，调用方退回
本机 espeak-ng 机械音，保证断网也能出声。
"""
import argparse
import asyncio
import sys


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--voice", default="zh-CN-XiaoxiaoNeural")
    ap.add_argument("--rate", default="+0%")
    a = ap.parse_args()

    import edge_tts

    async def run():
        comm = edge_tts.Communicate(a.text, a.voice, rate=a.rate)
        await comm.save(a.out)

    try:
        asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        print("ERR %r" % (exc,), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
