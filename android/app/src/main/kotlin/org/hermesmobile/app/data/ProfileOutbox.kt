package org.hermesmobile.app.data

import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppLanguageRegistry
import org.hermesmobile.app.ui.localizedText
import org.json.JSONArray
import org.json.JSONObject

internal enum class ConversationContinuity {
    UNCHANGED,
    CHANGED_SINCE_SNAPSHOT,
    UNVERIFIED,
}

/** R15-33: Structured outbox error codes so restored queue errors re-translate when UI language changes. */
internal object OutboxErrorCodes {
    const val CONFLICT_CHANGED = "CONFLICT_CHANGED"
    const val CONFLICT_UNVERIFIED = "CONFLICT_UNVERIFIED"
    const val BLOCKED_PROFILE_METHOD = "BLOCKED_PROFILE_METHOD"
    const val PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    const val REJECTED_HTTP = "REJECTED_HTTP"
    const val HTTP_ERROR = "HTTP_ERROR"
    const val UNKNOWN_STATUS = "UNKNOWN_STATUS"
    const val UNKNOWN_TRANSPORT = "UNKNOWN_TRANSPORT"
    const val CORRUPT_ATTACHMENTS = "CORRUPT_ATTACHMENTS"
    const val DISK_WRITE_ERROR = "DISK_WRITE_ERROR"
    const val WRITES_DISABLED = "WRITES_DISABLED"
    const val ATTACHMENT_EXPIRED = "ATTACHMENT_EXPIRED"
    const val TERMINAL_OUTCOME = "TERMINAL_OUTCOME"

    fun format(
        code: String?,
        param: String?,
        fallback: String? = null,
        language: AppLanguage = AppLanguageRegistry.current,
    ): String? = when (code) {
        TERMINAL_OUTCOME -> {
            val outcome = when (param) {
                "rejected" -> localizedText("Odrzucono", "Rejected", "Abgelehnt", "Rechazado", "Refusé", language)
                "interrupted" -> localizedText("Przerwano", "Interrupted", "Unterbrochen", "Interrumpido", "Interrompu", language)
                "cancelled" -> localizedText("Anulowano", "Cancelled", "Abgebrochen", "Cancelado", "Annulé", language)
                else -> localizedText("Niepowodzenie", "Failed", "Fehlgeschlagen", "Error", "Échec", language)
            }
            localizedText(
                pl = "$outcome. Przywróć tekst, aby sprawdzić go przed ponownym wysłaniem.",
                en = "$outcome. Restore the text to review it before sending again.",
                de = "$outcome. Stelle den Text wieder her und prüfe ihn vor dem erneuten Senden.",
                es = "$outcome. Restaura el texto y revísalo antes de volver a enviarlo.",
                fr = "$outcome. Restaurez le texte pour le vérifier avant de le renvoyer.",
                language = language,
            )
        }
        ATTACHMENT_EXPIRED -> localizedText(
            pl = "Załącznik wygasł lub jest niedostępny. Dołącz plik ponownie przed wysłaniem.",
            en = "The attachment expired or is unavailable. Attach the file again before sending.",
            de = "Der Anhang ist abgelaufen oder nicht verfügbar. Hänge die Datei vor dem Senden erneut an.",
            es = "El archivo adjunto ha caducado o no está disponible. Vuelve a adjuntarlo antes de enviar.",
            fr = "La pièce jointe a expiré ou est indisponible. Joignez à nouveau le fichier avant l’envoi.",
            language = language,
        )
        CONFLICT_CHANGED -> localizedText(
            pl = "Wątek różni się od ostatnio zsynchronizowanego widoku — nie wysłano automatycznie. Wybierz „Wyślij mimo zmiany” lub „Usuń”.",
            en = "The thread differs from the last synced view — auto-send was paused. Choose \"Send anyway\" or \"Delete\".",
            de = "Der Verlauf weicht von der zuletzt synchronisierten Ansicht ab — automatischer Versand gestoppt. Wähle „Trotzdem senden“ oder „Löschen“.",
            es = "El hilo difiere de la última vista sincronizada; se detuvo el envío automático. Elige «Enviar igualmente» o «Eliminar».",
            fr = "Le fil diffère de la dernière vue synchronisée — l'envoi automatique est en pause. Choisissez « Envoyer quand même » ou « Supprimer ».",
            language = language,
        )
        CONFLICT_UNVERIFIED -> localizedText(
            pl = "Nie udało się potwierdzić ciągłości wątku przed wysyłką. Wybierz „Wyślij mimo zmiany” lub „Usuń”.",
            en = "Could not confirm thread continuity before sending. Choose \"Send anyway\" or \"Delete\".",
            de = "Die Kontinuität des Verlaufs konnte vor dem Senden nicht bestätigt werden. Wähle „Trotzdem senden“ oder „Löschen“.",
            es = "No se pudo confirmar la continuidad del hilo antes de enviar. Elige «Enviar igualmente» o «Eliminar».",
            fr = "Impossible de confirmer la continuité du fil avant l'envoi. Choisissez « Envoyer quand même » ou « Supprimer ».",
            language = language,
        )
        BLOCKED_PROFILE_METHOD -> localizedText(
            pl = "Komputer zablokował wysyłkę wieloprofilową (HTTP 409)",
            en = "PC blocked multi-profile sending (HTTP 409)",
            de = "PC hat Multi-Profil-Versand blockiert (HTTP 409)",
            es = "El PC bloqueó el envío multiperfil (HTTP 409)",
            fr = "Le PC a bloqué l'envoi multi-profil (HTTP 409)",
            language = language,
        )
        PAYLOAD_TOO_LARGE -> localizedText(
            pl = "Wiadomość przekracza limit rozmiaru na PC (HTTP 413) — skróć treść.",
            en = "Message exceeds the PC size limit (HTTP 413) — shorten the text.",
            de = "Nachricht überschreitet das PC-Größenlimit (HTTP 413) — Text kürzen.",
            es = "El mensaje supera el límite de tamaño del PC (HTTP 413) — acorta el texto.",
            fr = "Le message dépasse la limite de taille du PC (HTTP 413) — raccourcissez le texte.",
            language = language,
        )
        REJECTED_HTTP -> {
            val http = param ?: "?"
            localizedText(
                pl = "Odrzucono przez PC (HTTP $http)",
                en = "Rejected by PC (HTTP $http)",
                de = "Vom PC abgelehnt (HTTP $http)",
                es = "Rechazado por el PC (HTTP $http)",
                fr = "Rejeté par le PC (HTTP $http)",
                language = language,
            )
        }
        HTTP_ERROR -> "HTTP ${param ?: "?"}"
        UNKNOWN_STATUS -> localizedText(
            pl = "Status nieznany",
            en = "Status unknown",
            de = "Status unbekannt",
            es = "Estado desconocido",
            fr = "Statut inconnu",
            language = language,
        )
        UNKNOWN_TRANSPORT -> localizedText(
            pl = "Brak potwierdzenia transportu",
            en = "No transport confirmation",
            de = "Keine Übertragungsbestätigung",
            es = "Sin confirmación de transporte",
            fr = "Aucune confirmation de transport",
            language = language,
        )
        CORRUPT_ATTACHMENTS -> localizedText(
            pl = "Uszkodzona lista załączników — zweryfikuj przed wysłaniem.",
            en = "Corrupted attachment list — verify before sending.",
            de = "Beschädigte Anhangsliste — vor dem Senden prüfen.",
            es = "Lista de adjuntos dañada — verifica antes de enviar.",
            fr = "Liste des pièces jointes corrompue — vérifiez avant d'envoyer.",
            language = language,
        )
        DISK_WRITE_ERROR -> localizedText(
            pl = "Błąd zapisu kolejki",
            en = "Queue write error",
            de = "Fehler beim Schreiben der Warteschlange",
            es = "Error al guardar la cola",
            fr = "Erreur d'écriture de la file d'attente",
            language = language,
        )
        WRITES_DISABLED -> localizedText(
            pl = "Komputer nie udostępnia jeszcze wysyłki wieloprofilowej.",
            en = "PC does not yet allow multi-profile sending.",
            de = "PC unterstützt noch keinen Multi-Profil-Versand.",
            es = "El PC aún no permite el envío multiperfil.",
            fr = "Le PC ne permet pas encore l'envoi multi-profil.",
            language = language,
        )
        else -> fallback
    }
}

/**
 * Stage 3 (PRD §7.6) per-(profileRef, sessionId) encrypted offline text queue.
 * Persistence is invoked ONLY on explicit user mutations (enqueue, status update, local delete),
 * never during passive profile reads (preserving ProfileRepositoryGateTest invariants).
 */
internal data class ProfileQueuedItem(
    val submissionId: String,
    val profileRef: String,
    val sessionId: String,
    val text: String,
    val createdAtMs: Long,
    val status: String = "queued", // queued | sending | unknown | conflict_changed | failed
    val baseUpperBound: String? = null,
    val baseLastMessageId: String? = null,
    val error: String? = null,
    val attachments: List<String> = emptyList(),
    val errorCode: String? = null,
    val errorParam: String? = null,
    val attachmentExpiresAtMs: Long? = null,
    val retryNotBeforeMs: Long? = null,
) {
    // The immutable payload is measured once instead of re-encoding every previous message on each edit.
    val textBytes: Int by lazy(LazyThreadSafetyMode.PUBLICATION) { text.toByteArray(Charsets.UTF_8).size }

    fun expired(nowMs: Long): Boolean = attachments.isNotEmpty() &&
        (errorCode == OutboxErrorCodes.ATTACHMENT_EXPIRED || attachmentExpiresAtMs?.let { it <= nowMs } == true)

    fun withExpiredAttachment() = copy(
        status = "failed", errorCode = OutboxErrorCodes.ATTACHMENT_EXPIRED, errorParam = null,
        error = OutboxErrorCodes.format(OutboxErrorCodes.ATTACHMENT_EXPIRED, null),
    )
}

/** Admission limits only. Older oversized queues remain readable, recoverable and removable. */
internal object OutboxLimits {
    const val MAX_ITEMS = 100
    const val MAX_TEXT_BYTES = 1024 * 1024

    fun canAdd(current: List<ProfileQueuedItem>, item: ProfileQueuedItem): Boolean =
        current.size < MAX_ITEMS && current.sumOf { it.textBytes.toLong() } + item.textBytes <= MAX_TEXT_BYTES
}

internal interface ProfileOutboxPersistence {
    fun load(): List<ProfileQueuedItem>
    fun save(items: List<ProfileQueuedItem>)
    suspend fun saveAwait(items: List<ProfileQueuedItem>): Boolean {
        save(items)
        return true
    }
}

internal object ProfileOutboxJson {
    const val STORE_KEY = "profile_outbox_v1"

    fun encode(items: List<ProfileQueuedItem>): JSONArray {
        val array = JSONArray()
        for (item in items) {
            val obj = JSONObject()
                .put("submission_id", item.submissionId)
                .put("profile_ref", item.profileRef)
                .put("session_id", item.sessionId)
                .put("text", item.text)
                .put("created_at_ms", item.createdAtMs)
                .put("status", item.status)
            if (item.baseUpperBound != null) obj.put("base_upper_bound", item.baseUpperBound)
            if (item.baseLastMessageId != null) obj.put("base_last_message_id", item.baseLastMessageId)
            if (item.error != null) obj.put("error", item.error)
            if (item.errorCode != null) obj.put("error_code", item.errorCode)
            if (item.errorParam != null) obj.put("error_param", item.errorParam)
            item.retryNotBeforeMs?.let { obj.put("retry_not_before_ms", it) }
            item.attachmentExpiresAtMs?.let { obj.put("attachment_expires_at_ms", it) }
            if (item.attachments.isNotEmpty()) {
                val att = JSONArray()
                item.attachments.forEach { att.put(it) }
                obj.put("attachments", att)
            }
            array.put(obj)
        }
        return array
    }

    fun decode(array: JSONArray?): List<ProfileQueuedItem> {
        if (array == null) return emptyList()
        val out = mutableListOf<ProfileQueuedItem>()
        for (i in 0 until array.length()) {
            val obj = array.optJSONObject(i) ?: continue
            val subId = obj.optString("submission_id")
            val ref = obj.optString("profile_ref")
            val sid = obj.optString("session_id")
            val text = obj.optString("text")
            if (subId.isBlank() || ref.isBlank() || sid.isBlank() || text.isBlank()) continue
            var status = obj.optString("status", "unknown").let {
                if (it in setOf("queued", "sending", "unknown", "conflict_changed", "failed")) it else "unknown"
            }
            var errorMsg = obj.optString("error").takeIf { it.isNotBlank() }
            var errorCode = obj.optString("error_code").takeIf { it.isNotBlank() }
            val errorParam = obj.optString("error_param").takeIf { it.isNotBlank() }
            val atts = if (!obj.has("attachments") || obj.isNull("attachments")) {
                emptyList()
            } else {
                val attArr = obj.optJSONArray("attachments")
                if (attArr == null) {
                    status = "failed"
                    errorCode = errorCode ?: OutboxErrorCodes.CORRUPT_ATTACHMENTS
                    errorMsg = errorMsg ?: OutboxErrorCodes.format(OutboxErrorCodes.CORRUPT_ATTACHMENTS, null)
                    emptyList()
                } else {
                    val parsed = mutableListOf<String>()
                    var badAtt = false
                    for (j in 0 until attArr.length()) {
                        val rawAtt = attArr.opt(j)
                        if (rawAtt is String && rawAtt.isNotBlank()) {
                            parsed += rawAtt
                        } else {
                            badAtt = true
                        }
                    }
                    if (badAtt) {
                        status = "failed"
                        errorCode = errorCode ?: OutboxErrorCodes.CORRUPT_ATTACHMENTS
                        errorMsg = errorMsg ?: OutboxErrorCodes.format(OutboxErrorCodes.CORRUPT_ATTACHMENTS, null)
                    }
                    parsed
                }
            }
            out += ProfileQueuedItem(
                submissionId = subId,
                profileRef = ref,
                sessionId = sid,
                text = text,
                createdAtMs = obj.optLong("created_at_ms", 0L),
                status = if (status == "sending") "unknown" else status,
                baseUpperBound = obj.optString("base_upper_bound").takeIf { it.isNotBlank() },
                baseLastMessageId = obj.optString("base_last_message_id").takeIf { it.isNotBlank() },
                error = errorMsg,
                attachments = atts,
                retryNotBeforeMs = obj.optLong("retry_not_before_ms", 0L).takeIf { it > 0 },
                attachmentExpiresAtMs = obj.optLong("attachment_expires_at_ms", 0L).takeIf { it > 0 },
                errorCode = errorCode,
                errorParam = errorParam,
            )
        }
        return out
    }

    private val NON_CONVERSATIONAL_KINDS = setOf(
        "hidden", "model_switch", "auto_continue", "personality_switch",
        "async_delegation_complete", "process_complete", "failed_turn",
    )

    private fun isVisibleConversationRow(row: JSONObject): Boolean {
        val role = row.optString("role")
        if (role != "user" && role != "assistant") return false
        if (row.opt("hidden") == true) return false
        if (row.optString("display_kind") in NON_CONVERSATIONAL_KINDS) return false
        val dm = row.opt("display_metadata") as? JSONObject
        if (dm?.opt("hidden") == true || dm?.opt("model_only") == true) return false
        return true
    }

    fun lastMessageKey(window: MobileViewWindow?): String? {
        if (window == null) return null
        if (!window.visibleHead.isNullOrBlank()) return "vhead:${window.visibleHead}"
        val last = window.rows.lastOrNull(::isVisibleConversationRow)
        if (last != null) {
            val id = ViewMessageId.of(last) ?: return null
            return "${id.type}:${id.literal}"
        }
        if (window.rows.isEmpty() && !window.hasMore) return "empty"
        return null
    }

    /**
     * PRD §4.4 / R15-55: classify thread continuity against the last synced head at enqueue time,
     * distinguishing an observed head change from unverified continuity (missing baseline / unreadable head).
     */
    fun checkConversationContinuity(
        baseUpperBound: String?,
        baseLastMessageId: String?,
        latestWindow: MobileViewWindow?,
    ): ConversationContinuity {
        if (latestWindow == null) return ConversationContinuity.UNVERIFIED
        if (baseLastMessageId != null) {
            val latestKey = lastMessageKey(latestWindow) ?: return ConversationContinuity.UNVERIFIED
            return if (latestKey == baseLastMessageId) {
                ConversationContinuity.UNCHANGED
            } else {
                ConversationContinuity.CHANGED_SINCE_SNAPSHOT
            }
        }
        if (baseUpperBound == null) return ConversationContinuity.UNVERIFIED
        return if (latestWindow.upperBound == baseUpperBound) {
            ConversationContinuity.UNCHANGED
        } else {
            ConversationContinuity.CHANGED_SINCE_SNAPSHOT
        }
    }

    /**
     * PRD §7.6: auto-flush ONLY if visible user/assistant conversation history did NOT change since enqueue.
     * Hidden/system records that only shift raw upperBound do not cause false conflicts when the visible
     * conversation marker is reliably known; if the marker cannot be established, fails closed (true).
     */
    fun hasConversationChanged(
        baseUpperBound: String?,
        baseLastMessageId: String?,
        latestWindow: MobileViewWindow?,
    ): Boolean = checkConversationContinuity(baseUpperBound, baseLastMessageId, latestWindow) != ConversationContinuity.UNCHANGED
}
