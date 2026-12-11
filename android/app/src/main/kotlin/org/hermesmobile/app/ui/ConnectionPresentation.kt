package org.hermesmobile.app.ui

import kotlinx.coroutines.CancellationException
import org.hermesmobile.app.data.HttpFailure

enum class ConnectionState { CONNECTED, OWNER_ACTION, ERROR, OFFLINE }
class ConnectionUnavailable(val state: ConnectionState) : java.io.IOException("Desktop unavailable")

fun connectionFailure(failure: Throwable): ConnectionState? {
    val chain = generateSequence(failure) { it.cause }.take(16).toList()
    chain.filterIsInstance<CancellationException>().firstOrNull()?.let { throw it }
    return when {
        chain.any { it is javax.net.ssl.SSLException || it is org.json.JSONException || it is java.net.ProtocolException } -> ConnectionState.ERROR
        chain.any { it is HttpFailure && it.code in setOf(401, 403) } -> ConnectionState.OWNER_ACTION
        chain.any { it is ConnectionUnavailable } -> chain.filterIsInstance<ConnectionUnavailable>().first().state
        chain.any { it is java.io.IOException } -> ConnectionState.OFFLINE
        else -> null // A business validation failure is not a connection failure.
    }
}
