package org.hermesmobile.app.data

import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.AppLanguageRegistry

/**
 * Localized diagnostic texts for code paths that have no Compose/Context access (network formatter, repository).
 * Strictly the 5 supported languages; Polish is the default and the fallback.
 */
internal enum class ErrorText(
    private val pl: String,
    private val en: String,
    private val de: String,
    private val es: String,
    private val fr: String,
) {
    FALLBACK(
        "Nie udało się połączyć z komputerem PC.",
        "Could not connect to the PC.",
        "Verbindung zum PC fehlgeschlagen.",
        "No se pudo conectar con el PC.",
        "Impossible de se connecter au PC.",
    ),
    PHONE_OFFLINE(
        "Brak połączenia z internetem na telefonie — włącz Wi-Fi lub dane komórkowe.",
        "The phone has no internet connection — turn on Wi-Fi or mobile data.",
        "Das Telefon hat keine Internetverbindung — Wi-Fi oder mobile Daten einschalten.",
        "El teléfono no tiene conexión a internet: activa el Wi-Fi o los datos móviles.",
        "Le téléphone n'a pas de connexion internet — activez le Wi-Fi ou les données mobiles.",
    ),
    PC_UNREACHABLE(
        "Nie można połączyć z komputerem PC — sprawdź, czy komputer nie jest uśpiony oraz czy Hermes i Tailscale działają.",
        "Cannot reach the PC — check that the computer is awake and that Hermes and Tailscale are running.",
        "PC nicht erreichbar — prüfen, ob der Computer nicht schläft und Hermes sowie Tailscale laufen.",
        "No se puede conectar con el PC: comprueba que el equipo no esté suspendido y que Hermes y Tailscale funcionen.",
        "PC injoignable — vérifiez que l'ordinateur n'est pas en veille et que Hermes et Tailscale fonctionnent.",
    ),
    HOST_NOT_FOUND(
        "Nie znaleziono komputera PC w sieci Tailscale — sprawdź połączenie z internetem i Tailscale na telefonie.",
        "The PC was not found on the Tailscale network — check the internet connection and Tailscale on the phone.",
        "Der PC wurde im Tailscale-Netz nicht gefunden — Internetverbindung und Tailscale auf dem Telefon prüfen.",
        "No se encontró el PC en la red Tailscale: comprueba la conexión a internet y Tailscale en el teléfono.",
        "PC introuvable sur le réseau Tailscale — vérifiez la connexion internet et Tailscale sur le téléphone.",
    ),
    TLS(
        "Błąd weryfikacji certyfikatu TLS bramy — sprawdź certyfikat lub parowanie.",
        "TLS certificate verification of the gateway failed — check the certificate or the pairing.",
        "TLS-Zertifikatsprüfung des Gateways fehlgeschlagen — Zertifikat oder Kopplung prüfen.",
        "Falló la verificación del certificado TLS de la pasarela: revisa el certificado o el emparejamiento.",
        "Échec de la vérification du certificat TLS de la passerelle — vérifiez le certificat ou l'appairage.",
    ),
    IO_ERROR(
        "Błąd połączenia z komputerem PC — sprawdź sieć i Tailscale.",
        "Connection error with the PC — check the network and Tailscale.",
        "Verbindungsfehler zum PC — Netzwerk und Tailscale prüfen.",
        "Error de conexión con el PC: revisa la red y Tailscale.",
        "Erreur de connexion avec le PC — vérifiez le réseau et Tailscale.",
    ),
    VOICE_CLOUD(
        "Błąd chmury ElevenLabs na PC (%1\$s) — sprawdź klucz API lub przełącz na lokalny VoiceStudio PC.",
        "ElevenLabs cloud error on the PC (%1\$s) — check the API key or switch to local VoiceStudio PC.",
        "ElevenLabs-Cloudfehler auf dem PC (%1\$s) — API-Schlüssel prüfen oder auf lokales VoiceStudio PC wechseln.",
        "Error de la nube ElevenLabs en el PC (%1\$s): revisa la clave API o cambia a VoiceStudio PC local.",
        "Erreur du cloud ElevenLabs sur le PC (%1\$s) — vérifiez la clé API ou passez à VoiceStudio PC local.",
    ),
    VOICE_LOCAL(
        "Błąd lokalnego silnika głosu VoiceStudio PC (%1\$s) — bez cichego przełączenia na chmurę.",
        "Local VoiceStudio PC voice engine error (%1\$s) — no silent switch to the cloud.",
        "Fehler der lokalen Sprach-Engine VoiceStudio PC (%1\$s) — kein stilles Umschalten auf die Cloud.",
        "Error del motor de voz local VoiceStudio PC (%1\$s): sin cambio silencioso a la nube.",
        "Erreur du moteur vocal local VoiceStudio PC (%1\$s) — sans bascule silencieuse vers le cloud.",
    ),
    DESKTOP_CLOSED(
        "Hermes Desktop jest zamknięty lub niegotowy na komputerze PC — uruchom aplikację Hermes Desktop.",
        "Hermes Desktop is closed or not ready on the PC — start the Hermes Desktop app.",
        "Hermes Desktop ist auf dem PC geschlossen oder nicht bereit — Hermes Desktop starten.",
        "Hermes Desktop está cerrado o no está listo en el PC: inicia la aplicación Hermes Desktop.",
        "Hermes Desktop est fermé ou n'est pas prêt sur le PC — lancez l'application Hermes Desktop.",
    ),
    HTTP_401(
        "Token dostępu wygasł lub został cofnięty — sprawdź parowanie na PC.",
        "The access token has expired or was revoked — check the pairing on the PC.",
        "Das Zugriffstoken ist abgelaufen oder wurde widerrufen — Kopplung auf dem PC prüfen.",
        "El token de acceso ha caducado o fue revocado: revisa el emparejamiento en el PC.",
        "Le jeton d'accès a expiré ou a été révoqué — vérifiez l'appairage sur le PC.",
    ),
    HTTP_403(
        "Brak uprawnień do tego zasobu na komputerze PC.",
        "No permission for this resource on the PC.",
        "Keine Berechtigung für diese Ressource auf dem PC.",
        "Sin permisos para este recurso en el PC.",
        "Aucune autorisation pour cette ressource sur le PC.",
    ),
    LOCAL_PROFILES_GRANT_REQUIRED(
        "Brak dostępu do profili na tym PC — w kreatorze na PC otwórz „Zarządzaj urządzeniami” i przyznaj dostęp do profili.",
        "No permission for profiles on this PC — open Manage devices in the PC Setup Wizard and grant profile access.",
        "Kein Zugriff auf Profile auf diesem PC — öffne im PC-Assistenten „Geräte verwalten“ und erteile den Profilzugriff.",
        "Sin acceso a los perfiles en este PC — abre Administrar dispositivos en el asistente del PC y concede acceso.",
        "Aucun accès aux profils sur ce PC — ouvrez Gérer les appareils dans l'assistant PC et accordez l'accès aux profils.",
    ),
    HTTP_409(
        "Brama PC odrzuciła operację (HTTP 409) — odśwież rozmowę lub sprawdź stan Hermes Desktop.",
        "The PC gateway rejected the operation (HTTP 409) — refresh the chat or check Hermes Desktop status.",
        "Das PC-Gateway hat den Vorgang abgelehnt (HTTP 409) — Chat aktualisieren oder Status von Hermes Desktop prüfen.",
        "La pasarela del PC rechazó la operación (HTTP 409): actualiza el chat o revisa el estado de Hermes Desktop.",
        "La passerelle du PC a refusé l'opération (HTTP 409) — actualisez la conversation ou vérifiez l'état de Hermes Desktop.",
    ),
    HTTP_503(
        "Hermes Desktop nie jest jeszcze gotowy lub jest zamknięty na komputerze PC — spróbuj ponownie za chwilę.",
        "Hermes Desktop is not ready yet or is closed on the PC — try again in a moment.",
        "Hermes Desktop ist noch nicht bereit oder auf dem PC geschlossen — gleich erneut versuchen.",
        "Hermes Desktop aún no está listo o está cerrado en el PC: inténtalo de nuevo en un momento.",
        "Hermes Desktop n'est pas encore prêt ou est fermé sur le PC — réessayez dans un instant.",
    ),
    HTTP_OTHER(
        "Błąd bramy PC (HTTP %1\$s).",
        "PC gateway error (HTTP %1\$s).",
        "PC-Gateway-Fehler (HTTP %1\$s).",
        "Error de la pasarela del PC (HTTP %1\$s).",
        "Erreur de la passerelle du PC (HTTP %1\$s).",
    ),
    PUSH_TEST_SENDING(
        "Wysyłanie testowego powiadomienia…",
        "Sending test notification…",
        "Testbenachrichtigung wird gesendet…",
        "Enviando notificación de prueba…",
        "Envoi de la notification de test…",
    ),
    PUSH_TEST_SENT(
        "Testowe powiadomienie wysłane przez Tailscale — sprawdź pasek powiadomień!",
        "Test notification sent over Tailscale — check your notification bar!",
        "Testbenachrichtigung über Tailscale gesendet — Benachrichtigungsleiste prüfen!",
        "Notificación de prueba enviada por Tailscale: revisa la barra de notificaciones.",
        "Notification de test envoyée via Tailscale — vérifiez la barre de notifications !",
    ),
    PUSH_TEST_UNCONFIRMED(
        "PC nie potwierdził wysyłki powiadomienia.",
        "The PC did not confirm the notification.",
        "Der PC hat die Benachrichtigung nicht bestätigt.",
        "El PC no confirmó la notificación.",
        "Le PC n'a pas confirmé la notification.",
    ),
    PUSH_TEST_NOT_CONFIGURED(
        "Powiadomienia nie są dostępne po stronie PC.",
        "Notifications are not available on the PC.",
        "Benachrichtigungen sind auf dem PC nicht verfügbar.",
        "Las notificaciones no están disponibles en el PC.",
        "Les notifications ne sont pas disponibles sur le PC.",
    ),
    PUSH_TEST_SEND_FAILED(
        "PC nie zdołał wysłać testowego powiadomienia (HTTP 502).",
        "The PC could not send the test notification (HTTP 502).",
        "Der PC konnte die Testbenachrichtigung nicht senden (HTTP 502).",
        "El PC no pudo enviar la notificación de prueba (HTTP 502).",
        "Le PC n'a pas pu envoyer la notification de test (HTTP 502).",
    ),
    PUSH_TEST_HTTP_ERR(
        "Nie udało się wysłać testowego pusha (HTTP %1\$s).",
        "Failed to send the test push (HTTP %1\$s).",
        "Test-Push konnte nicht gesendet werden (HTTP %1\$s).",
        "No se pudo enviar el push de prueba (HTTP %1\$s).",
        "Impossible d'envoyer le push de test (HTTP %1\$s).",
    ),
    PUSH_TEST_CONN_ERR(
        "Błąd połączenia podczas testu push.",
        "Connection error during the push test.",
        "Verbindungsfehler beim Push-Test.",
        "Error de conexión durante la prueba de push.",
        "Erreur de connexion lors du test push.",
    ),
    PUSH_PREFS_READ_ERR(
        "Nie udało się odczytać ustawień powiadomień z PC.",
        "Could not read notification settings from the PC.",
        "Benachrichtigungseinstellungen konnten nicht vom PC gelesen werden.",
        "No se pudieron leer los ajustes de notificaciones del PC.",
        "Impossible de lire les paramètres de notification depuis le PC.",
    ),
    PUSH_PREFS_SAVE_ERR(
        "Nie udało się zapisać ustawień powiadomień na PC.",
        "Could not save notification settings on the PC.",
        "Benachrichtigungseinstellungen konnten nicht auf dem PC gespeichert werden.",
        "No se pudieron guardar los ajustes de notificaciones en el PC.",
        "Impossible d'enregistrer les paramètres de notification sur le PC.",
    ),
    INTERRUPT_ERR(
        "Nie udało się zatrzymać generowania.",
        "Could not stop generation.",
        "Generierung konnte nicht angehalten werden.",
        "No se pudo detener la generación.",
        "Impossible d'arrêter la génération.",
    ),
    ZIP_ARCHIVE_LIMIT_EXCEEDED(
        "Archiwum przekracza limit katalogu (maks. 2000 plików lub 100 MiB po rozpakowaniu) — zmniejsz archiwum.",
        "Archive exceeds directory limits (max 2000 entries or 100 MiB uncompressed) — reduce the archive.",
        "Archiv überschreitet die Verzeichnislimits (max. 2000 Einträge oder 100 MiB entpackt) — Archiv verkleinern.",
        "El archivo supera los límites del directorio (máx. 2000 entradas o 100 MiB descomprimidos): reduce el archivo.",
        "L'archive dépasse les limites du répertoire (max. 2000 entrées ou 100 Mio décompressés) — réduisez l'archive.",
    ),
    UNSAFE_ZIP_MEMBER(
        "Archiwum zawiera niedozwoloną ścieżkę pliku i zostało odrzucone.",
        "Archive contains an unsafe file path and was rejected.",
        "Archiv enthält einen unsicheren Dateipfad und wurde abgelehnt.",
        "El archivo contiene una ruta de archivo insegura y fue rechazado.",
        "L'archive contient un chemin de fichier non sécurisé et a été rejetée.",
    );

    fun text(language: AppLanguage = AppLanguageRegistry.current, vararg args: Any): String {
        val template = when (language) {
            AppLanguage.PL -> pl
            AppLanguage.EN_UK -> en
            AppLanguage.DE -> de
            AppLanguage.ES -> es
            AppLanguage.FR -> fr
        }
        return if (args.isEmpty()) template else String.format(template, *args)
    }
}

/** Localized names of [ErrorCategory] for the developer diagnostics card. */
internal fun ErrorCategory.localizedLabel(language: AppLanguage = AppLanguageRegistry.current): String {
    if (language == AppLanguage.PL) return labelPl
    val (en, de, es, fr) = when (this) {
        ErrorCategory.PHONE_OFFLINE -> listOf("No network on the phone", "Kein Netz am Telefon", "Sin red en el teléfono", "Pas de réseau sur le téléphone")
        ErrorCategory.TAILSCALE_OR_PC_UNREACHABLE -> listOf("No connection to PC / Tailscale", "Keine Verbindung zu PC / Tailscale", "Sin conexión con el PC / Tailscale", "Pas de connexion au PC / Tailscale")
        ErrorCategory.DESKTOP_CLOSED -> listOf("Hermes Desktop closed", "Hermes Desktop geschlossen", "Hermes Desktop cerrado", "Hermes Desktop fermé")
        ErrorCategory.TOKEN_EXPIRED -> listOf("Expired or revoked token", "Abgelaufenes oder widerrufenes Token", "Token caducado o revocado", "Jeton expiré ou révoqué")
        ErrorCategory.TLS_ERROR -> listOf("TLS certificate error", "TLS-Zertifikatsfehler", "Error de certificado TLS", "Erreur de certificat TLS")
        ErrorCategory.VOICE_ERROR -> listOf("Voice service error", "Sprachdienst-Fehler", "Error del servicio de voz", "Erreur du service vocal")
        ErrorCategory.PERMISSION_DENIED -> listOf("No permission", "Keine Berechtigung", "Sin permisos", "Aucune autorisation")
        ErrorCategory.GATEWAY_ERROR -> listOf("PC gateway error", "PC-Gateway-Fehler", "Error de la pasarela del PC", "Erreur de la passerelle du PC")
        ErrorCategory.UNKNOWN -> listOf("Unknown error", "Unbekannter Fehler", "Error desconocido", "Erreur inconnue")
    }
    return when (language) {
        AppLanguage.EN_UK -> en
        AppLanguage.DE -> de
        AppLanguage.ES -> es
        AppLanguage.FR -> fr
        AppLanguage.PL -> labelPl
    }
}
