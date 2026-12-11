package org.hermesmobile.app.data

import java.io.ByteArrayOutputStream
import java.io.InputStream

fun InputStream.readBounded(limit: Int): ByteArray {
    val output = ByteArrayOutputStream()
    val buffer = ByteArray(8192)
    while (true) {
        val count = read(buffer)
        if (count < 0) break
        require(output.size() + count <= limit) { "Przekroczono limit pliku" }
        output.write(buffer, 0, count)
    }
    return output.toByteArray()
}
