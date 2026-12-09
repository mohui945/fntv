package com.fnnas.tvremote

import android.annotation.SuppressLint
import android.media.AudioFormat
import android.media.AudioRecord
import android.media.MediaRecorder
import java.io.ByteArrayOutputStream
import kotlin.concurrent.thread

/**
 * 手机端录音。
 *
 * 为什么录音在手机：电视盒子/整机基本都没有麦克风，就算有也离人三米远，
 * parecord 录出来峰值恒 0（kankan 那台就是）。遥控器贴着人嘴，手机录最靠谱。
 *
 * 格式固定 16k / 单声道 / 16bit：TV 侧 voice_input.py 的 VAD 阈值和 vosk 中文
 * 小模型都是按这个调的，换采样率识别率会掉。
 */
object VoiceRecorder {
    const val SAMPLE_RATE = 16000
    private const val CHANNEL = AudioFormat.CHANNEL_IN_MONO
    private const val ENCODING = AudioFormat.ENCODING_PCM_16BIT

    class Rec {
        private val minBuf = AudioRecord.getMinBufferSize(SAMPLE_RATE, CHANNEL, ENCODING)
        private val bufSize = if (minBuf > 0) maxOf(minBuf, SAMPLE_RATE / 2) else SAMPLE_RATE
        private val ar: AudioRecord? = runCatching {
            @SuppressLint("MissingPermission")
            AudioRecord(
                MediaRecorder.AudioSource.VOICE_RECOGNITION,
                SAMPLE_RATE, CHANNEL, ENCODING, bufSize
            )
        }.getOrNull()

        @Volatile private var running = false
        private val pcm = ByteArrayOutputStream()

        val usable: Boolean
            get() = ar != null && ar.state == AudioRecord.STATE_INITIALIZED

        fun start(): Boolean {
            val a = ar ?: return false
            if (!usable) return false
            pcm.reset()
            running = true
            runCatching { a.startRecording() }.onFailure { running = false; return false }
            thread(isDaemon = true, name = "voice-rec") {
                val buf = ByteArray(3200)
                while (running) {
                    val n = runCatching { a.read(buf, 0, buf.size) }.getOrDefault(-1)
                    if (n > 0) synchronized(pcm) { pcm.write(buf, 0, n) }
                }
            }
            return true
        }

        /**
         * 停止并返回 WAV。太短（<300ms）返回 null：手指碰一下就松开会录到半帧，
         * 这种送过去也是 no_speech，不如本地就拦掉。
         */
        fun stop(): ByteArray? {
            val a = ar ?: return null
            running = false
            runCatching { a.stop() }
            runCatching { a.release() }
            val raw = synchronized(pcm) { pcm.toByteArray() }
            if (raw.size < SAMPLE_RATE / 3 * 2) return null
            return wav(raw)
        }

        fun cancel() {
            running = false
            runCatching { ar?.stop() }
            runCatching { ar?.release() }
        }
    }

    private fun wav(pcm: ByteArray): ByteArray {
        val out = ByteArrayOutputStream(44 + pcm.size)
        fun le32(v: Int) {
            out.write(v and 0xff); out.write((v shr 8) and 0xff)
            out.write((v shr 16) and 0xff); out.write((v shr 24) and 0xff)
        }
        fun le16(v: Int) { out.write(v and 0xff); out.write((v shr 8) and 0xff) }
        fun tag(s: String) = out.write(s.toByteArray(Charsets.US_ASCII))

        tag("RIFF"); le32(36 + pcm.size); tag("WAVE")
        tag("fmt "); le32(16); le16(1); le16(1)
        le32(SAMPLE_RATE); le32(SAMPLE_RATE * 2); le16(2); le16(16)
        tag("data"); le32(pcm.size); out.write(pcm)
        return out.toByteArray()
    }
}
