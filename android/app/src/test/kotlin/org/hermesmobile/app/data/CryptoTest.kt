package org.hermesmobile.app.data
import org.junit.Test
import org.junit.Assert.*
import javax.crypto.KeyGenerator
class CryptoTest {
 @Test fun authenticatedEncryptionHidesContentAndRejectsTampering() {
 val k=KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
 val cipher=CacheCipher(k); val bytes=cipher.encrypt("prywatna rozmowa".toByteArray())
 assertFalse(String(bytes).contains("prywatna")); assertEquals("prywatna rozmowa",String(cipher.decrypt(bytes)))
 bytes[bytes.lastIndex]=(bytes.last().toInt() xor 1).toByte()
 assertThrows(Exception::class.java) { cipher.decrypt(bytes) }
 }
}
