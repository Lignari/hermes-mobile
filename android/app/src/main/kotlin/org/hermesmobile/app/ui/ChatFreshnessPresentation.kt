package org.hermesmobile.app.ui

import java.time.ZonedDateTime
import java.time.format.DateTimeFormatter
import java.util.Locale

enum class ChatFreshnessTone { CACHED, CONNECTING, CURRENT, LIMITED, BLOCKED }

data class ChatFreshnessPresentation(
    val tone: ChatFreshnessTone,
    val explanation: String,
    val lastConfirmedLabel: String? = null,
    val actionLabel: String? = null,
    val statusLabel: String? = null,
)

/** RETAINED is visible but unconfirmed history. CONFIRMED_HEAD requires a protected latest-page commit
 * for the verified owner/profile and visible chat in the current connection, not a cursor page. */
enum class ChatFreshnessHistory { NONE, RETAINED, CONFIRMED_HEAD, OLDER }

/** READY requires a current, acknowledged subscription with view hints negotiated for that same chat and connection. */
enum class ChatFreshnessLive { UNKNOWN, READY, UNAVAILABLE }

enum class ChatFreshnessBlock { CONNECTION_FAILED, CONFIGURATION, ACCESS_DENIED, ACCESS_REVOKED, HISTORY_UNAVAILABLE }

/** Facts scoped by the repository, not flags read separately by the header.
 * A running attempt is a bounded latest-page/access attempt, not pagination or a job waiting on WSS.
 * A block is terminal for this scope, not an HTTP refusal still being handled by access recovery.
 * The last confirmation, if known, is the actual commit time for this chat, even if no longer current. */
data class ChatFreshnessFacts(
    val history: ChatFreshnessHistory = ChatFreshnessHistory.NONE,
    val live: ChatFreshnessLive = ChatFreshnessLive.UNKNOWN,
    val boundedAttemptRunning: Boolean = false,
    val block: ChatFreshnessBlock? = null,
    val lastConfirmedAt: ZonedDateTime? = null,
    val canCheckConnection: Boolean = false,
)

private fun confirmationLabel(time: ZonedDateTime, language: AppLanguage): String {
    val pattern = when (language) {
        AppLanguage.PL, AppLanguage.DE -> "dd.MM.uuuu, HH:mm"
        else -> "dd/MM/uuuu, HH:mm"
    }
    val value = DateTimeFormatter.ofPattern(pattern, Locale.forLanguageTag(language.localeTag)).format(time)
    return localizedText(
        "Ostatnie potwierdzenie: $value", "Last confirmed: $value", "Zuletzt bestätigt: $value",
        "Última confirmación: $value", "Dernière confirmation : $value", language,
    )
}

fun chatFreshness(facts: ChatFreshnessFacts, language: AppLanguage = AppLanguage.PL): ChatFreshnessPresentation {
    val block = facts.block
    val confirmed = facts.history == ChatFreshnessHistory.CONFIRMED_HEAD
    val state = when {
        block != null -> ChatFreshnessPresentation(
            ChatFreshnessTone.BLOCKED, block.explanation(language), statusLabel = block.statusLabel(language),
        )
        facts.boundedAttemptRunning -> ChatFreshnessPresentation(
            ChatFreshnessTone.CONNECTING,
            localizedText(
                "Łączenie — trwa próba uzyskania aktualnego widoku rozmowy.",
                "Connecting to get the latest messages.",
                "Verbindung wird hergestellt, um die neuesten Nachrichten abzurufen.",
                "Conectando para obtener los últimos mensajes.",
                "Connexion en cours pour récupérer les derniers messages.", language,
            ),
        )
        facts.history == ChatFreshnessHistory.OLDER -> ChatFreshnessPresentation(
            ChatFreshnessTone.CACHED,
            localizedText(
                "Przeglądasz starsze wiadomości. Nowe wiadomości są poza tym widokiem.",
                "You are viewing older messages. New messages are outside this view.",
                "Du siehst ältere Nachrichten. Neue Nachrichten liegen außerhalb dieser Ansicht.",
                "Estás viendo mensajes anteriores. Los nuevos no aparecen en esta vista.",
                "Vous consultez d’anciens messages. Les nouveaux ne figurent pas dans cette vue.", language,
            ),
            statusLabel = localizedText(
                "Starsze wiadomości", "Older messages", "Ältere Nachrichten", "Mensajes anteriores", "Anciens messages", language,
            ),
        )
        confirmed && facts.live == ChatFreshnessLive.READY -> ChatFreshnessPresentation(
            ChatFreshnessTone.CURRENT,
            localizedText(
                "Czat jest aktualny i może odświeżać się na żywo.",
                "The chat is up to date and can receive live updates.",
                "Der Chat ist aktuell und kann Live-Updates empfangen.",
                "El chat está al día y puede actualizarse en directo.",
                "Le chat est à jour et peut recevoir des mises à jour en direct.", language,
            ),
        )
        confirmed && facts.live == ChatFreshnessLive.UNAVAILABLE -> ChatFreshnessPresentation(
            ChatFreshnessTone.LIMITED,
            localizedText(
                "Możesz czytać, ale aktualizacje na żywo są niedostępne.",
                "You can read the chat, but live updates are unavailable.",
                "Du kannst den Chat lesen, aber Live-Updates sind nicht verfügbar.",
                "Puedes leer el chat, pero las actualizaciones en directo no están disponibles.",
                "Vous pouvez lire le chat, mais les mises à jour en direct sont indisponibles.", language,
            ),
        )
        facts.history == ChatFreshnessHistory.RETAINED -> ChatFreshnessPresentation(
            ChatFreshnessTone.CACHED,
            localizedText(
                "Pokazuję zapisane wiadomości; aktualność rozmowy nie jest potwierdzona.",
                "Showing saved messages. Chat freshness has not been confirmed.",
                "Gespeicherte Nachrichten werden angezeigt. Der aktuelle Stand ist nicht bestätigt.",
                "Se muestran los mensajes guardados. No se ha confirmado si el chat está al día.",
                "Affichage des messages enregistrés. La mise à jour du chat n’est pas confirmée.", language,
            ),
        )
        else -> ChatFreshnessPresentation(
            ChatFreshnessTone.CACHED,
            localizedText(
                "Aktualność rozmowy nie jest potwierdzona.", "Chat freshness has not been confirmed.",
                "Der aktuelle Stand des Chats ist nicht bestätigt.", "No se ha confirmado si el chat está al día.",
                "La mise à jour du chat n’est pas confirmée.", language,
            ),
        )
    }
    val offerCheck = facts.canCheckConnection && block != ChatFreshnessBlock.ACCESS_REVOKED &&
        state.tone != ChatFreshnessTone.CONNECTING && state.tone != ChatFreshnessTone.CURRENT
    return state.copy(
        lastConfirmedLabel = facts.lastConfirmedAt?.let { confirmationLabel(it, language) },
        actionLabel = if (offerCheck && block == null && facts.history == ChatFreshnessHistory.OLDER) localizedText(
            "Wróć do najnowszych", "Return to latest", "Zu den neuesten Nachrichten", "Ir a los más recientes", "Revenir aux derniers messages", language,
        ) else if (offerCheck) localizedText(
            "Sprawdź połączenie", "Check connection", "Verbindung prüfen", "Comprobar conexión", "Vérifier la connexion", language,
        ) else null,
    )
}

private fun ChatFreshnessBlock.explanation(language: AppLanguage): String = when (this) {
    ChatFreshnessBlock.CONNECTION_FAILED -> localizedText(
        "Nie udało się połączyć z Hermesem na komputerze.", "Could not connect to Hermes on the PC.",
        "Verbindung zu Hermes auf dem PC fehlgeschlagen.", "No se pudo conectar con Hermes en el PC.",
        "Impossible de se connecter à Hermes sur le PC.", language,
    )
    ChatFreshnessBlock.CONFIGURATION -> localizedText(
        "Konfiguracja połączenia nie pozwala bezpiecznie otworzyć czatu.",
        "The connection settings prevent the chat from opening securely.",
        "Die Verbindungseinstellungen verhindern das sichere Öffnen des Chats.",
        "La configuración de la conexión impide abrir el chat de forma segura.",
        "Les paramètres de connexion empêchent l’ouverture sécurisée du chat.", language,
    )
    ChatFreshnessBlock.ACCESS_DENIED -> localizedText(
        "Nie udało się potwierdzić dostępu do tej rozmowy.", "Could not confirm access to this conversation.",
        "Der Zugriff auf diese Unterhaltung konnte nicht bestätigt werden.",
        "No se pudo confirmar el acceso a esta conversación.",
        "Impossible de confirmer l’accès à cette conversation.", language,
    )
    ChatFreshnessBlock.ACCESS_REVOKED -> localizedText(
        "Dostęp do czatu został cofnięty na komputerze.", "Chat access was revoked on the PC.",
        "Der Zugriff auf den Chat wurde am PC entzogen.", "Se revocó el acceso al chat en el PC.",
        "L’accès au chat a été révoqué sur le PC.", language,
    )
    ChatFreshnessBlock.HISTORY_UNAVAILABLE -> localizedText(
        "Nie udało się pobrać aktualnej historii tej rozmowy.", "Could not load the latest chat history.",
        "Der aktuelle Chatverlauf konnte nicht geladen werden.", "No se pudo cargar el historial actualizado del chat.",
        "Impossible de charger le dernier historique du chat.", language,
    )
}

private fun ChatFreshnessBlock.statusLabel(language: AppLanguage): String = when (this) {
    ChatFreshnessBlock.CONNECTION_FAILED -> localizedText(
        "Brak połączenia", "No connection", "Keine Verbindung", "Sin conexión", "Aucune connexion", language,
    )
    ChatFreshnessBlock.CONFIGURATION -> localizedText(
        "Nieprawidłowe połączenie", "Invalid connection", "Ungültige Verbindung", "Conexión no válida", "Connexion incorrecte", language,
    )
    ChatFreshnessBlock.ACCESS_DENIED -> localizedText(
        "Brak dostępu", "No access", "Kein Zugriff", "Sin acceso", "Aucun accès", language,
    )
    ChatFreshnessBlock.ACCESS_REVOKED -> localizedText(
        "Dostęp cofnięty", "Access revoked", "Zugriff entzogen", "Acceso revocado", "Accès révoqué", language,
    )
    ChatFreshnessBlock.HISTORY_UNAVAILABLE -> localizedText(
        "Historia niedostępna", "History unavailable", "Verlauf nicht verfügbar", "Historial no disponible", "Historique indisponible", language,
    )
}
