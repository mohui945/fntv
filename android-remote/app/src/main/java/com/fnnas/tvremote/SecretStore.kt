package com.fnnas.tvremote

import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import android.util.Base64
import java.security.KeyStore
import javax.crypto.Cipher
import javax.crypto.KeyGenerator
import javax.crypto.SecretKey
import javax.crypto.spec.GCMParameterSpec

/**
 * 存 fnOS 密码用的加密封装。
 *
 * 为什么存密码：fnOS 会话 7 天就过期，过期之后遥控是整个断的。用户不可能每 7 天
 * 手动登一次，所以只能把凭据留在本机，等会话失效时静默重登。
 *
 * 不能明文放 SharedPreferences：现在 APK 是 debug 签名、谁都能 adb backup 出来看。
 * 走 Android Keystore 生成的 AES 密钥，密钥本身在 TEE/StrongBox 里，进程被杀、
 * 数据被拖走都解不开；卸载 App 密钥一起没。
 *
 * 格式：Base64(iv || ciphertext || tag)，iv 12 字节，GCM 128 位。
 */
object SecretStore {
    private const val ALIAS = "tvremote_creds"
    private const val PROVIDER = "AndroidKeyStore"

    private fun key(): SecretKey {
        val ks = KeyStore.getInstance(PROVIDER).apply { load(null) }
        (ks.getEntry(ALIAS, null) as? KeyStore.SecretKeyEntry)?.let { return it.secretKey }
        val gen = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, PROVIDER)
        gen.init(
            KeyGenParameterSpec.Builder(
                ALIAS,
                KeyProperties.PURPOSE_ENCRYPT or KeyProperties.PURPOSE_DECRYPT
            )
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build()
        )
        return gen.generateKey()
    }

    fun encrypt(plain: String): String {
        if (plain.isEmpty()) return ""
        return runCatching {
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(Cipher.ENCRYPT_MODE, key())
            Base64.encodeToString(c.iv + c.doFinal(plain.toByteArray()), Base64.NO_WRAP)
        }.getOrDefault("")
    }

    fun decrypt(blob: String): String {
        if (blob.isEmpty()) return ""
        return runCatching {
            val all = Base64.decode(blob, Base64.NO_WRAP)
            if (all.size <= 12) return ""
            val c = Cipher.getInstance("AES/GCM/NoPadding")
            c.init(
                Cipher.DECRYPT_MODE,
                key(),
                GCMParameterSpec(128, all.copyOfRange(0, 12))
            )
            String(c.doFinal(all.copyOfRange(12, all.size)))
        }.getOrDefault("")
    }
}
