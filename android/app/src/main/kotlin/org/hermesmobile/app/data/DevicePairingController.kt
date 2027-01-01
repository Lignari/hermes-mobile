package org.hermesmobile.app.data

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import java.io.IOException
import java.util.UUID
import javax.net.ssl.SSLException
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.asContextElement
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeout
import kotlinx.coroutines.withTimeoutOrNull
import org.hermesmobile.app.ui.AppLanguage
import org.hermesmobile.app.ui.localizedText
import org.json.JSONObject

/**
 * Handles cryptographic device-key enrollment (TrustedDevice ECDSA P-256) and standard pairing
 * without borrowing any existing device's Authorization header.
 */
internal class DevicePairingController(
    private val scope: CoroutineScope,
    private val installationKeys: InstallationKeys,
    private val gatewayFactory: (String, String, String) -> Gateway,
    private val savedProvider: () -> JSONObject,
    private val endpointProvider: () -> String,
    private val pinProvider: () -> String,
    private val pairedProvider: () -> Boolean,
    private val bindingFingerprint: () -> String,
    private val mobileDeviceIdentity: () -> String?,
    private val savePendingTrust: suspend (String, PendingDeviceKey) -> Unit,
    private val clearPendingTrust: suspend (String) -> Unit = {},
    private val installPairing: suspend (
        url: String,
        certificatePin: String,
        access: String,
        refresh: String,
        approvedDevice: String?,
        pending: PendingDeviceKey?,
        forceLocked: Boolean,
        startLockGen: Long?,
    ) -> Boolean,
    private val onStatus: (String) -> Unit,
    private val onStatusLocalized: ((AppLanguage) -> String) -> Unit = { resolver -> onStatus(resolver(org.hermesmobile.app.ui.AppLanguageRegistry.current)) },
    private val onPairedReady: (forceLocked: Boolean) -> Unit,
    private val runAction: (suspend () -> Unit) -> Unit,
    private val currentLockGeneration: () -> Long = { 0L },
    private val isForegroundUnlockedForPairing: () -> Boolean = { true },
    private val requireTrustedDevice: Boolean = false,
) {
    var pairingId by mutableStateOf("")
        private set
    var pairingState by mutableStateOf("idle")
        private set
    var pairingFingerprint by mutableStateOf("")
        private set

    private var pendingTrustJob: Job? = null

    private fun emitLocalizedStatus(pl: String, en: String, de: String, es: String, fr: String) {
        onStatusLocalized { lang -> localizedText(pl = pl, en = en, de = de, es = es, fr = fr, language = lang) }
    }

    fun cancelPendingTrust() {
        pendingTrustJob?.cancel()
        pendingTrustJob = null
    }

    fun resetState() {
        cancelPendingTrust()
        pairingId = ""
        pairingState = "idle"
        pairingFingerprint = ""
    }

    fun hasPendingTrust(): Boolean {
        val pending = savedProvider().optJSONObject(PENDING_DEVICE_KEY)?.let {
            runCatching { PendingDeviceKey.read(it) }.getOrNull()
        } ?: return false
        return pendingIsCurrent(pending)
    }

    fun hydratePendingIdentity() {
        val pending = savedProvider().optJSONObject(PENDING_DEVICE_KEY)?.let {
            runCatching { PendingDeviceKey.read(it) }.getOrNull()
        } ?: return
        if (!pendingIsCurrent(pending)) return
        if (pairingId.isBlank()) pairingId = pending.trust.pairing
        if (pairingFingerprint.isBlank()) pairingFingerprint = pending.trust.fingerprint
        if (pairingState == "idle") pairingState = "pending"
    }

    fun pendingIsCurrent(pending: PendingDeviceKey): Boolean {
        val saved = savedProvider()
        return pending.originalBinding == bindingFingerprint() &&
            saved.optJSONObject(PENDING_DEVICE_KEY)?.let { PendingDeviceKey.read(it) == pending } == true &&
            !saved.has(TRUSTED_DEVICE)
    }

    private fun revokeIssuedBearerBestEffort(url: String, access: String, cert: String) {
        if (url.isBlank() || access.isBlank() || cert.isBlank()) return
        scope.launch(Dispatchers.IO) {
            runCatching {
                withTimeoutOrNull(4_000L) {
                    gatewayFactory(url, access, cert).call("/device-auth/lock", JSONObject(), method = "POST")
                }
            }
        }
    }

    suspend fun deviceGrant(
        device: TrustedDevice,
        url: String,
        cert: String,
        enrolling: Boolean = false,
        issuedSlot: java.util.concurrent.atomic.AtomicReference<String?>? = null,
    ): String = coroutineScope {
        PairingInvitation.parse(url, cert, "x".repeat(32))
        val localSlot = issuedSlot ?: java.util.concurrent.atomic.AtomicReference<String?>(null)
        val budget = ViewReadBudget(ViewReadBudget.AUTH_GRANT_BUDGET_MS)
        val cancelCalls = launch(Dispatchers.Default, start = CoroutineStart.UNDISPATCHED) {
            try {
                awaitCancellation()
            } finally {
                budget.cancel()
            }
        }
        try {
            withTimeout(budget.remainingMillis()) {
                withContext(
                    Dispatchers.IO + Gateway.viewReadBudget.asContextElement(budget) +
                        Gateway.deliveryHeaders.asContextElement(Gateway.DeliveryHeaders(budget = budget)),
                ) {
                    val access = device.exchange(gatewayFactory(url, "", cert), deviceAuthOrigin(url), installationKeys)
                    localSlot.set(access)
                    try {
                        device.verifyCapabilities(gatewayFactory(url, access, cert).call("/capabilities"))
                        access
                    } catch (failure: Throwable) {
                        // Do not revoke a valid freshly minted token solely because /capabilities timed out on slow roaming.
                        val isTimeout = failure is java.net.SocketTimeoutException ||
                            failure is kotlinx.coroutines.TimeoutCancellationException ||
                            (failure is ViewPageUnavailable && failure.code == "VIEW_BUDGET_EXHAUSTED")
                        if (!isTimeout) {
                            localSlot.getAndSet(null)?.let { revokeIssuedBearerBestEffort(url, it, cert) }
                        }
                        if (failure is HttpFailure && enrolling && failure.code == 503) "" else throw failure
                    }
                }
            }
        } catch (t: Throwable) {
            val isTimeout = t is java.net.SocketTimeoutException ||
                t is kotlinx.coroutines.TimeoutCancellationException ||
                (t is ViewPageUnavailable && t.code == "VIEW_BUDGET_EXHAUSTED")
            if (!isTimeout) {
                localSlot.getAndSet(null)?.let { revokeIssuedBearerBestEffort(url, it, cert) }
            }
            throw t
        } finally {
            cancelCalls.cancel()
        }
    }

    fun resumePendingTrust(
        isVisible: Boolean,
        loading: Boolean,
        cacheFailure: Boolean,
        busy: Boolean,
        setBusy: (Boolean) -> Unit,
    ): Boolean {
        if (!isVisible || loading || cacheFailure || busy) return false
        val pending = savedProvider().optJSONObject(PENDING_DEVICE_KEY)?.let {
            runCatching { PendingDeviceKey.read(it) }.getOrNull()
        } ?: return false
        if (!pendingIsCurrent(pending)) return false
        if (pendingTrustJob?.isActive == true) return true
        setBusy(true)
        pairingId = pending.trust.pairing
        pairingFingerprint = pending.trust.fingerprint
        pairingState = "pending"
        pendingTrustJob = scope.launch {
            try {
                finishDevicePairing(pending, confirmedApproved = false)
            } catch (cancelled: CancellationException) {
                throw cancelled
            } catch (failure: Exception) {
                if (pendingIsCurrent(pending)) {
                    pairingState = "error"
                    when {
                        failure is DeviceAuthRequiredException -> emitLocalizedStatus(
                            pl = "Wymagana biometria — dotknij Sprawdź połączenie, aby dokończyć parowanie",
                            en = "Biometrics required — tap Check connection to complete pairing",
                            de = "Biometrie erforderlich — tippe auf Verbindung prüfen, um die Kopplung abzuschließen",
                            es = "Biometría requerida — toca Comprobar conexión para completar el emparejamiento",
                            fr = "Biométrie requise — appuyez sur Vérifier la connexion pour terminer l'appairage",
                        )
                        failure is HttpFailure && failure.detail?.optString("code") == "DEVICE_REVOKED" -> emitLocalizedStatus(
                            pl = "Dostęp cofnięty na PC",
                            en = "Access revoked on PC",
                            de = "Zugriff auf dem PC widerrufen",
                            es = "Acceso revocado en el PC",
                            fr = "Accès révoqué sur le PC",
                        )
                        else -> emitLocalizedStatus(
                            pl = "Sprawdź zatwierdzenie klucza na PC i ponów sprawdzenie połączenia",
                            en = "Check key approval on PC and retry checking connection",
                            de = "Prüfe die Schlüsselfreigabe auf dem PC und prüfe die Verbindung erneut",
                            es = "Comprueba la aprobación de la clave en el PC y vuelve a comprobar la conexión",
                            fr = "Vérifiez l'approbation de la clé sur le PC puis revérifiez la connexion",
                        )
                    }
                }
            } finally {
                setBusy(false)
            }
        }
        return true
    }

    fun beginPairing(url: String, certificatePin: String, codeOrUri: String) {
        runAction {
            pairingId = ""
            pairingFingerprint = ""
            pairingState = "starting"
            try {
                val saved = savedProvider()
                val invitation = PairingInvitation.parse(url, certificatePin, codeOrUri)
                PairingScopePolicy.checkAllowed(saved, invitation.endpoint, invitation.pin, false)
                val gateway = gatewayFactory(invitation.endpoint, "", invitation.pin)
                check(!saved.has(TRUSTED_DEVICE)) {
                    localizedText(
                        pl = "Parowanie kluczem jest już zapisane",
                        en = "Device-key pairing is already saved",
                        de = "Geräteschlüssel-Kopplung ist bereits gespeichert",
                        es = "El emparejamiento por clave de dispositivo ya está guardado",
                        fr = "L'appairage par clé d'appareil est déjà enregistré",
                    )
                }
                if (isTrustedInvitation(invitation.code)) {
                    beginDevicePairing(invitation, gateway)
                    return@runAction
                }
                if (requireTrustedDevice) {
                    pairingState = "error"
                    emitLocalizedStatus(
                        pl = "Sejf Sprzętowy wymaga parowania kluczem urządzenia — utwórz nowe zaproszenie na PC",
                        en = "Hardware Vault requires device-key pairing — create a new invitation on PC",
                        de = "Hardware-Tresor erfordert Geräteschlüssel-Kopplung — erstelle eine neue Einladung auf dem PC",
                        es = "Bóveda de hardware requiere emparejamiento por clave — crea una nueva invitación en el PC",
                        fr = "Coffre matériel exige un appairage par clé d'appareil — créez une nouvelle invitation sur PC",
                    )
                    return@runAction
                }
                val protocol = PairingProtocol()
                val start = withContext(Dispatchers.IO) {
                    gateway.call(
                        "/pairings",
                        JSONObject().put("pair_token", invitation.code)
                            .put("device_name", android.os.Build.MODEL.take(100).ifBlank { "Android" }),
                    )
                }
                val id = protocol.start(start)
                pairingId = id
                pairingState = "pending"
                emitLocalizedStatus(
                    pl = "Oczekuje na jawną zgodę na PC • sprawdź identyfikator urządzenia",
                    en = "Waiting for explicit approval on PC • check the device identifier",
                    de = "Wartet auf ausdrückliche Freigabe auf dem PC • Geräte-ID prüfen",
                    es = "Esperando aprobación explícita en el PC • comprueba el ID del dispositivo",
                    fr = "En attente d'approbation explicite sur PC • vérifiez l'identifiant de l'appareil",
                )
                val deadline = android.os.SystemClock.elapsedRealtime() + 120_000L
                while (android.os.SystemClock.elapsedRealtime() < deadline) {
                    delay(5000)
                    val result = withContext(Dispatchers.IO) {
                        gateway.callWithHeader(
                            "/pairings/${Gateway.segment(id)}",
                            "X-Hermes-Pair-Token",
                            invitation.code,
                        )
                    }
                    var acceptedBundle: JSONObject? = null
                    val next = protocol.accept(id, result) { acceptedBundle = it }
                    var acceptedLocked = false
                    acceptedBundle?.let { bundle ->
                        acceptedLocked = installPairing(
                            invitation.endpoint,
                            invitation.pin,
                            bundle.getString("access_token"),
                            bundle.getString("refresh_token"),
                            bundle.getString("pairing_id"),
                            null,
                            false,
                            null,
                        )
                    }
                    pairingState = next
                    if (next == "approved") {
                        emitLocalizedStatus(
                            pl = "Sparowano z bramą.",
                            en = "Paired with the gateway.",
                            de = "Mit dem Gateway gekoppelt.",
                            es = "Emparejado con la puerta de enlace.",
                            fr = "Appairé avec la passerelle.",
                        )
                        onPairedReady(acceptedLocked)
                        return@runAction
                    }
                    if (next != "pending") {
                        if (next == "expired") {
                            emitLocalizedStatus(
                                pl = "Zaproszenie wygasło — utwórz nowe na PC",
                                en = "Invitation expired — create a new one on PC",
                                de = "Einladung abgelaufen — erstelle eine neue auf dem PC",
                                es = "La invitación caducó — crea una nueva en el PC",
                                fr = "L'invitation a expiré — créez-en une nouvelle sur PC",
                            )
                        } else {
                            emitLocalizedStatus(
                                pl = "Parowanie odrzucone lub odwołane na PC",
                                en = "Pairing rejected or revoked on PC",
                                de = "Kopplung auf dem PC abgelehnt oder widerrufen",
                                es = "Emparejamiento rechazado o revocado en el PC",
                                fr = "Appairage refusé ou révoqué sur PC",
                            )
                        }
                        return@runAction
                    }
                }
                pairingState = "expired"
                emitLocalizedStatus(
                    pl = "Upłynął czas parowania — utwórz nowe zaproszenie na PC",
                    en = "Pairing timed out — create a new invitation on PC",
                    de = "Zeitüberschreitung beim Koppeln — erstelle eine neue Einladung auf dem PC",
                    es = "Tiempo de emparejamiento agotado — crea una nueva invitación en el PC",
                    fr = "Délai d'appairage expiré — créez une nouvelle invitation sur PC",
                )
            } catch (cancelled: CancellationException) {
                pairingState = "interrupted"
                throw cancelled
            } catch (failure: Exception) {
                if (pairedProvider() && pairingState == "approved") {
                    emitLocalizedStatus(
                        pl = "Sparowano z bramą; nie potwierdzono dostępności Hermesa na PC",
                        en = "Paired with the gateway; Hermes availability on PC not yet confirmed",
                        de = "Mit dem Gateway gekoppelt; Verfügbarkeit von Hermes auf dem PC noch unbestätigt",
                        es = "Emparejado con la puerta de enlace; disponibilidad de Hermes en el PC aún no confirmada",
                        fr = "Appairé avec la passerelle ; disponibilité de Hermes sur PC non encore confirmée",
                    )
                } else {
                    pairingState = "error"
                    when {
                        failure is DeviceAuthRequiredException -> emitLocalizedStatus(
                            pl = "Wymagane świeże uwierzytelnienie biometrią lub PIN-em — spróbuj ponownie",
                            en = "Fresh biometric or PIN authentication required — try again",
                            de = "Frische Biometrie- oder PIN-Authentifizierung erforderlich — erneut versuchen",
                            es = "Se requiere autenticación biométrica o por PIN reciente — inténtalo de nuevo",
                            fr = "Authentification biométrique ou par code PIN requise — réessayez",
                        )
                        failure is HttpFailure && failure.detail?.optString("code") == "DEVICE_REVOKED" -> emitLocalizedStatus(
                            pl = "Dostęp cofnięty na PC",
                            en = "Access revoked on PC",
                            de = "Zugriff auf dem PC widerrufen",
                            es = "Acceso revocado en el PC",
                            fr = "Accès révoqué sur le PC",
                        )
                        savedProvider().optJSONObject(PENDING_DEVICE_KEY) != null && pairingFingerprint.isNotBlank() -> emitLocalizedStatus(
                            pl = "Sprawdź zatwierdzenie klucza na PC i wybierz Sprawdź połączenie",
                            en = "Check key approval on PC and tap Check connection",
                            de = "Prüfe die Schlüsselfreigabe auf dem PC und wähle Verbindung prüfen",
                            es = "Comprueba la aprobación de la clave en el PC y selecciona Comprobar conexión",
                            fr = "Vérifiez l'approbation de la clé sur le PC et choisissez Vérifier la connexion",
                        )
                        failure is PairingScopeDenied -> onStatus(failure.message!!)
                        failure is HttpFailure && failure.code in setOf(401, 403, 410) -> emitLocalizedStatus(
                            pl = "Zaproszenie nieważne, wygasłe lub odwołane — utwórz nowe na PC",
                            en = "Invitation invalid, expired, or revoked — create a new one on PC",
                            de = "Einladung ungültig, abgelaufen oder widerrufen — erstelle eine neue auf dem PC",
                            es = "Invitación inválida, caducada o revocada — crea una nueva en el PC",
                            fr = "Invitation invalide, expirée ou révoquée — créez-en une nouvelle sur PC",
                        )
                        failure is HttpFailure && failure.code == 429 -> emitLocalizedStatus(
                            pl = "Limit prób bramy — odczekaj minutę i utwórz nowe zaproszenie",
                            en = "Gateway rate limit reached — wait a minute and create a new invitation",
                            de = "Gateway-Limit erreicht — warte eine Minute und erstelle eine neue Einladung",
                            es = "Límite de intentos alcanzado — espera un minuto y crea una nueva invitación",
                            fr = "Limite de tentatives atteinte — attendez une minute et créez une nouvelle invitation",
                        )
                        failure is SSLException -> emitLocalizedStatus(
                            pl = "Nie potwierdzono certyfikatu lub pinu bramy. Sprawdź je na PC",
                            en = "Could not verify gateway certificate or pin. Check them on PC",
                            de = "Gateway-Zertifikat oder Pin nicht bestätigt. Prüfe sie auf dem PC",
                            es = "No se pudo verificar el certificado o pin de la puerta de enlace. Revísalos en el PC",
                            fr = "Impossible de vérifier le certificat ou le pin de la passerelle. Vérifiez-les sur PC",
                        )
                        failure is IllegalArgumentException -> emitLocalizedStatus(
                            pl = "Nieprawidłowe dane zaproszenia lub niezgodna odpowiedź bramy",
                            en = "Invalid invitation data or incompatible gateway response",
                            de = "Ungültige Einladungsdaten oder inkompatible Gateway-Antwort",
                            es = "Datos de invitación inválidos o respuesta incompatible de la puerta de enlace",
                            fr = "Données d'invitation invalides ou réponse incompatible de la passerelle",
                        )
                        else -> emitLocalizedStatus(
                            pl = "Parowanie niepotwierdzone (sieć lub bezpieczny zapis). Utwórz nowe zaproszenie na PC",
                            en = "Pairing unconfirmed (network or secure storage). Create a new invitation on PC",
                            de = "Kopplung nicht bestätigt (Netzwerk oder sicherer Speicher). Erstelle eine neue Einladung auf dem PC",
                            es = "Emparejamiento no confirmado (red o almacenamiento seguro). Crea una nueva invitación en el PC",
                            fr = "Appairage non confirmé (réseau ou stockage sécurisé). Créez une nouvelle invitation sur PC",
                        )
                    }
                }
            }
        }
    }

    fun beginRecoveryPairing(code: String, recoveryAvailable: Boolean, migrationAvailable: Boolean, busy: Boolean) {
        if ((!recoveryAvailable && !migrationAvailable) || busy) return
        val ep = endpointProvider()
        val cert = pinProvider()
        val invitation = runCatching { PairingInvitation.parse(ep, cert, code.trim()) }.getOrNull()
        if (invitation == null || invitation.endpoint != ep.trimEnd('/') || invitation.pin != cert) {
            emitLocalizedStatus(
                pl = "Nieprawidłowe zaproszenie dla dotychczasowej bramy",
                en = "Invalid invitation for the existing gateway",
                de = "Ungültige Einladung für das bisherige Gateway",
                es = "Invitación inválida para la puerta de enlace actual",
                fr = "Invitation invalide pour la passerelle existante",
            )
            return
        }
        if (!isTrustedInvitation(invitation.code) && !recoveryAvailable) {
            emitLocalizedStatus(
                pl = "Na PC przygotuj zaproszenie do migracji tego urządzenia",
                en = "Prepare a migration invitation for this device on PC",
                de = "Erstelle auf dem PC eine Migrationseinladung für dieses Gerät",
                es = "Prepara en el PC una invitación de migración para este dispositivo",
                fr = "Préparez sur PC une invitation de migration pour cet appareil",
            )
            return
        }
        beginPairing(invitation.endpoint, invitation.pin, invitation.code)
    }

    private suspend fun beginDevicePairing(invitation: PairingInvitation, gateway: Gateway) {
        val binding = bindingFingerprint()
        val startLockGen = currentLockGeneration()
        val alias = "hermes-device-" + UUID.randomUUID()
        var pendingSaved = false
        try {
            val (body, fingerprint) = withContext(Dispatchers.IO) {
                deviceKeyEnrollment(
                    invitation,
                    alias,
                    installationKeys,
                    android.os.Build.MODEL.take(100).ifBlank { "Android" },
                )
            }
            val start = withContext(Dispatchers.IO) { gateway.call("/pairings", body) }
            val hwBacked = withContext(Dispatchers.IO) { installationKeys.isHardwareBacked(alias) }
            val trust = TrustedDevice.read(start, alias).copy(hardwareAuth = hwBacked)
            check(start.opt("status") == "pending" && !start.has("access_token") && !start.has("refresh_token"))
            check(trust.fingerprint == fingerprint)
            trust.verifyReply(start, includesFingerprint = true)
            val pending = PendingDeviceKey(trust, invitation.endpoint, invitation.pin, binding)
            if (trust.migration) {
                check(mobileDeviceIdentity() == trust.device && endpointProvider() == invitation.endpoint && pinProvider() == invitation.pin) {
                    localizedText(
                        pl = "Wybierz na PC wpis odpowiadający aktualnemu parowaniu",
                        en = "Select the entry on PC matching the current pairing",
                        de = "Wähle auf dem PC den Eintrag der aktuellen Kopplung",
                        es = "Selecciona en el PC la entrada correspondiente al emparejamiento actual",
                        fr = "Sélectionnez sur PC l'entrée correspondant à l'appairage actuel",
                    )
                }
            } else {
                check(!pairedProvider()) {
                    localizedText(
                        pl = "Do zachowania rozmowy użyj zaproszenia do migracji na PC",
                        en = "Use a migration invitation on PC to preserve conversations",
                        de = "Verwende eine Migrationseinladung auf dem PC, um Unterhaltungen zu behalten",
                        es = "Usa una invitación de migración en el PC para conservar las conversaciones",
                        fr = "Utilisez une invitation de migration sur PC pour conserver les conversations",
                    )
                }
            }
            savePendingTrust(binding, pending)
            pendingSaved = true
            pairingId = trust.pairing
            pairingFingerprint = fingerprint
            pairingState = "pending"
            emitLocalizedStatus(
                pl = "Porównaj odcisk klucza i zatwierdź instalację na PC",
                en = "Compare the key fingerprint and approve the installation on PC",
                de = "Vergleiche den Fingerabdruck des Schlüssels und bestätige die Installation auf dem PC",
                es = "Compara la huella de la clave y aprueba la instalación en el PC",
                fr = "Comparez l'empreinte de la clé et approuvez l'installation sur PC",
            )
            val startTime = android.os.SystemClock.elapsedRealtime()
            while (android.os.SystemClock.elapsedRealtime() - startTime < 120_000L) {
                delay(5000)
                check(pendingIsCurrent(pending))
                val result = withContext(Dispatchers.IO) {
                    gateway.callWithHeader(
                        "/pairings/${Gateway.segment(trust.pairing)}",
                        "X-Hermes-Pair-Token",
                        invitation.code,
                    )
                }
                trust.verifyReply(result, includesFingerprint = true)
                check(!result.has("access_token") && !result.has("refresh_token"))
                when (result.optString("status")) {
                    "approved" -> {
                        finishDevicePairing(pending, confirmedApproved = true, startLockGen = startLockGen)
                        return
                    }
                    "pending" -> Unit
                    else -> {
                        pendingSaved = false
                        throw IOException("Pairing not confirmed")
                    }
                }
            }
            // Keep pendingSaved = true on 120s timeout so Keystore key stays paired with PENDING_DEVICE_KEY
            // if the user approves slightly later on PC and taps "Check connection".
            pairingState = "expired"
            emitLocalizedStatus(
                pl = "Upłynął czas oczekiwania na zgodę — sprawdź parowanie na PC",
                en = "Approval wait timed out — check pairing on PC",
                de = "Wartezeit für die Freigabe abgelaufen — Kopplung auf dem PC prüfen",
                es = "Tiempo de espera de aprobación agotado — revisa el emparejamiento en el PC",
                fr = "Délai d'attente d'approbation expiré — vérifiez l'appairage sur PC",
            )
        } finally {
            if (!pendingSaved) {
                withContext(kotlinx.coroutines.NonCancellable + Dispatchers.IO) {
                    runCatching { installationKeys.delete(alias) }
                }
                withContext(kotlinx.coroutines.NonCancellable) {
                    runCatching { clearPendingTrust(alias) }
                }
            }
        }
    }

    private suspend fun finishDevicePairing(
        pending: PendingDeviceKey,
        confirmedApproved: Boolean,
        startLockGen: Long = currentLockGeneration(),
    ) {
        check(pendingIsCurrent(pending))
        val issuedSlot = java.util.concurrent.atomic.AtomicReference<String?>(null)
        val committedLocked = try {
            val access = try {
                deviceGrant(pending.trust, pending.endpoint, pending.pin, enrolling = true, issuedSlot = issuedSlot)
            } catch (bioExpired: DeviceAuthRequiredException) {
                if (!confirmedApproved) {
                    // Unconfirmed resume after restart: never mark locally paired without fresh server proof.
                    throw bioExpired
                }
                // PC explicitly returned status=approved during polling; finish installing pairing so Hardware Vault
                // BiometricPrompt unlocks cleanly and mints the first RAM-only Bearer token.
                ""
            }
            val preLock = currentLockGeneration() != startLockGen || !isForegroundUnlockedForPairing()
            installPairing(
                pending.endpoint,
                pending.pin,
                access,
                "",
                pending.trust.device,
                pending,
                preLock,
                startLockGen,
            ).also { issuedSlot.set(null) }
        } finally {
            issuedSlot.getAndSet(null)?.let { leftover ->
                if (leftover.isNotBlank()) {
                    revokeIssuedBearerBestEffort(pending.endpoint, leftover, pending.pin)
                }
            }
        }
        pairingState = "approved"
        emitLocalizedStatus(
            pl = "Urządzenie zaufane na PC",
            en = "Device trusted on PC",
            de = "Gerät auf dem PC als vertrauenswürdig eingestuft",
            es = "Dispositivo de confianza en el PC",
            fr = "Appareil approuvé sur PC",
        )
        onPairedReady(committedLocked)
    }
}
