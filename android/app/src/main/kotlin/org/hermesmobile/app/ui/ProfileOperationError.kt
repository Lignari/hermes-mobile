package org.hermesmobile.app.ui

/** Errors produced by non-Compose coroutines use the same active language as the screens. */
internal enum class ProfileOperationError { CREATE, STT_TIMEOUT, TTS_TIMEOUT, STT_FAILED, TTS_FAILED }

internal fun profileOperationError(
    kind: ProfileOperationError,
    httpCode: Int? = null,
    status: String = "",
    provider: String = "",
    language: AppLanguage = AppLanguageRegistry.current,
): String {
    val http = httpCode?.let { " (HTTP $it)" }.orEmpty()
    return when (kind) {
        ProfileOperationError.CREATE -> localizedText(
            "Nie udało się utworzyć rozmowy$http.",
            "Could not create the conversation$http.",
            "Die Unterhaltung konnte nicht erstellt werden$http.",
            "No se pudo crear la conversación$http.",
            "Impossible de créer la conversation$http.",
            language,
        )
        ProfileOperationError.STT_TIMEOUT -> localizedText(
            "PC nadal przetwarza nagranie (status: $status) — dotknij „Sprawdź status”, aby sprawdzić wynik bez ponownego nagrywania.",
            "The PC is still processing your recording ($status). Tap “Check status” without recording again.",
            "Der PC verarbeitet die Aufnahme noch ($status). Tippe auf „Status prüfen“, ohne erneut aufzunehmen.",
            "El PC sigue procesando la grabación ($status). Pulsa «Comprobar estado» sin volver a grabar.",
            "Le PC traite encore l’enregistrement ($status). Appuyez sur « Vérifier le statut » sans réenregistrer.",
            language,
        )
        ProfileOperationError.TTS_TIMEOUT -> localizedText(
            "PC nadal generuje audio TTS (status: $status) — dotknij „Sprawdź status”.",
            "The PC is still generating audio ($status). Tap “Check status”.",
            "Der PC erzeugt noch Audio ($status). Tippe auf „Status prüfen“.",
            "El PC sigue generando el audio ($status). Pulsa «Comprobar estado».",
            "Le PC génère encore l’audio ($status). Appuyez sur « Vérifier le statut ».",
            language,
        )
        ProfileOperationError.STT_FAILED -> localizedText(
            "Transkrypcja nie powiodła się (status: $status, silnik: $provider; brak cichego fallbacku).",
            "Transcription failed ($status, $provider). No other engine was used.",
            "Die Transkription ist fehlgeschlagen ($status, $provider). Kein Wechsel der Engine.",
            "Falló la transcripción ($status, $provider). No se usó otro motor.",
            "Échec de la transcription ($status, $provider). Aucun autre moteur n’a été utilisé.",
            language,
        )
        ProfileOperationError.TTS_FAILED -> localizedText(
            "Synteza TTS nie powiodła się (status: $status, silnik: $provider; brak cichego fallbacku).",
            "Speech synthesis failed ($status, $provider). No other engine was used.",
            "Die Sprachsynthese ist fehlgeschlagen ($status, $provider). Kein Wechsel der Engine.",
            "Falló la síntesis de voz ($status, $provider). No se usó otro motor.",
            "Échec de la synthèse vocale ($status, $provider). Aucun autre moteur n’a été utilisé.",
            language,
        )
    }
}
