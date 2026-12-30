package com.fnnas.tvremote

import android.content.Context
import android.os.Looper
import android.text.InputType
import android.view.KeyEvent
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputConnection
import android.view.inputmethod.InputConnectionWrapper
import android.widget.EditText

/**
 * 触控板专用输入框：手机输入法只负责“打字”，真正上屏到 TV。
 *
 * 用标准 EditText（不是自绘 BasicTextField，项目在 vivo 上踩过吞字）：
 * - 拼音组合态（setComposingText）只显示在手机输入框里，绝不发 TV；
 * - 选词/英文提交（commitText）时把最终文字发给 TV，然后清空本地框；
 * - 退格/回车转成 backspace/enter 命令；手机键盘收起或没组字时不误发。
 */
class RemoteInputEditText(ctx: Context) : EditText(ctx) {
    var onText: (String) -> Unit = {}
    var onBackspace: () -> Unit = {}
    var onEnter: () -> Unit = {}

    init {
        background = null
        setPadding(0, 0, 0, 0)
        isSingleLine = true
        inputType = InputType.TYPE_CLASS_TEXT
        imeOptions = EditorInfo.IME_ACTION_SEND or EditorInfo.IME_FLAG_NO_EXTRACT_UI
        showSoftInputOnFocus = true
        setTextColor(0xFFE7EAEE.toInt())
        setHintTextColor(0xFFB5B9C2.toInt())
        textSize = 15f
        setOnEditorActionListener { _, actionId, event ->
            if (event != null) {
                if (event.action == KeyEvent.ACTION_DOWN &&
                    (event.keyCode == KeyEvent.KEYCODE_ENTER ||
                        event.keyCode == KeyEvent.KEYCODE_DPAD_CENTER ||
                        event.keyCode == KeyEvent.KEYCODE_NUMPAD_ENTER)
                ) {
                    onEnter()
                    return@setOnEditorActionListener true
                }
                return@setOnEditorActionListener false
            }
            if (actionId == EditorInfo.IME_ACTION_SEND ||
                actionId == EditorInfo.IME_ACTION_DONE ||
                actionId == EditorInfo.IME_ACTION_GO ||
                actionId == EditorInfo.IME_ACTION_NEXT
            ) {
                onEnter()
                true
            } else false
        }
    }

    override fun onCreateInputConnection(outAttrs: EditorInfo): InputConnection? {
        outAttrs.imeOptions = (outAttrs.imeOptions and EditorInfo.IME_MASK_ACTION.inv()) or
            EditorInfo.IME_ACTION_SEND or EditorInfo.IME_FLAG_NO_EXTRACT_UI
        if (outAttrs.inputType == InputType.TYPE_NULL) {
            outAttrs.inputType = InputType.TYPE_CLASS_TEXT
        }
        val base = super.onCreateInputConnection(outAttrs)
        return if (base == null) null else RemoteInputConnection(base)
    }

    private fun clearLocal() {
        val clear = {
            // 优先直接清 Editable，保留 InputConnection，不触发输入法重建会话
            val ed = text as? android.text.Editable
            if (ed != null) ed.clear() else setText("")
        }
        if (Looper.myLooper() == Looper.getMainLooper()) clear() else post { clear() }
    }

    private inner class RemoteInputConnection(target: InputConnection) :
        InputConnectionWrapper(target, false) {

        override fun commitText(text: CharSequence?, newCursorPosition: Int): Boolean {
            val s = text?.toString().orEmpty()
            if (s.isEmpty()) {
                return super.commitText(text, newCursorPosition)
            }
            // 先把本地组合态/预览清掉，手机框恢复空白；最终文字只交给 TV
            runCatching { super.setComposingText("", newCursorPosition) }
            clearLocal()
            if (s == "\n" || s == "\r\n" || s == "\r") {
                onEnter()
            } else {
                val cleaned = s.replace("\r\n", "\n").replace('\r', '\n')
                val parts = cleaned.split('\n')
                for ((idx, part) in parts.withIndex()) {
                    if (idx > 0) onEnter()
                    if (part.isNotEmpty()) onText(part)
                }
            }
            return true
        }

        override fun setComposingText(text: CharSequence?, newCursorPosition: Int): Boolean {
            // 只让手机显示拼音/候选组合，不发 TV
            return super.setComposingText(text, newCursorPosition)
        }

        override fun deleteSurroundingText(beforeLength: Int, afterLength: Int): Boolean {
            val ed = text
            if (!ed.isNullOrEmpty()) {
                // 手机里还在组字：先让输入法删本地拼音，不误删 TV 文本
                return super.deleteSurroundingText(beforeLength, afterLength)
            }
            if (beforeLength > 0) {
                val times = beforeLength.coerceIn(1, 4)
                repeat(times) { onBackspace() }
                return true
            }
            return super.deleteSurroundingText(beforeLength, afterLength)
        }

        override fun deleteSurroundingTextInCodePoints(beforeLength: Int, afterLength: Int): Boolean {
            return deleteSurroundingText(beforeLength, afterLength)
        }

        override fun sendKeyEvent(event: KeyEvent?): Boolean {
            if (event != null) {
                val down = event.action == KeyEvent.ACTION_DOWN
                if (event.keyCode == KeyEvent.KEYCODE_DEL ||
                    event.keyCode == KeyEvent.KEYCODE_FORWARD_DEL
                ) {
                    val ed = text
                    if (ed.isNullOrEmpty()) {
                        if (down) onBackspace()
                        return true
                    }
                    return super.sendKeyEvent(event)
                }
                if (event.keyCode == KeyEvent.KEYCODE_ENTER ||
                    event.keyCode == KeyEvent.KEYCODE_DPAD_CENTER ||
                    event.keyCode == KeyEvent.KEYCODE_NUMPAD_ENTER
                ) {
                    if (down) onEnter()
                    return true
                }
            }
            return super.sendKeyEvent(event)
        }

        override fun performEditorAction(actionCode: Int): Boolean {
            onEnter()
            return true
        }
    }
}