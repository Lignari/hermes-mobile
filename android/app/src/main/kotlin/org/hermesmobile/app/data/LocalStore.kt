package org.hermesmobile.app.data

import org.json.JSONObject

/** Encrypted production store; tests inject an isolated in-memory boundary. */
interface LocalStore {
    fun load(): JSONObject
    fun save(data: JSONObject)
    fun clear()

    /** Upload-only prepare/commit boundary. Ordinary persistence is unchanged.
     * The callback must validate and linearize publication after physical preparation.
     * Stores without this boundary refuse rather than publish a possibly stale ref.
     */
    fun saveUploadPublication(data: JSONObject, publish: (() -> Unit) -> Boolean): Boolean =
        throw UnsupportedOperationException("Brak atomowej publikacji uploadu")
}
