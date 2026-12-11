package org.hermesmobile.app.ui

import java.time.Instant
import java.time.ZoneId
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

class ChatFreshnessPresentationTest {
    @Test fun onlyPublishedHeadAndLiveTogetherAreCurrent() {
        val confirmed = ChatFreshnessFacts(history = ChatFreshnessHistory.CONFIRMED_HEAD)
        assertEquals(ChatFreshnessTone.CACHED, chatFreshness(confirmed).tone)
        assertEquals(ChatFreshnessTone.CACHED, chatFreshness(ChatFreshnessFacts(live = ChatFreshnessLive.READY)).tone)
        assertEquals(ChatFreshnessTone.CURRENT, chatFreshness(confirmed.copy(live = ChatFreshnessLive.READY)).tone)
    }

    @Test fun disconnectRemovesCurrentEvenIfHistoryIsStillOnScreen() {
        val connected = ChatFreshnessFacts(ChatFreshnessHistory.CONFIRMED_HEAD, ChatFreshnessLive.READY)
        assertEquals(ChatFreshnessTone.CURRENT, chatFreshness(connected).tone)
        val disconnected = connected.copy(history = ChatFreshnessHistory.RETAINED, live = ChatFreshnessLive.UNKNOWN)
        assertEquals(ChatFreshnessTone.CACHED, chatFreshness(disconnected).tone)
    }

    @Test fun explicitLiveLossWithStillConfirmedHeadIsLimitedButUnknownIsNotAnOutage() {
        val connected = ChatFreshnessFacts(ChatFreshnessHistory.CONFIRMED_HEAD, ChatFreshnessLive.READY)
        assertEquals(ChatFreshnessTone.CURRENT, chatFreshness(connected).tone)
        val limited = chatFreshness(connected.copy(live = ChatFreshnessLive.UNAVAILABLE))
        assertEquals(ChatFreshnessTone.LIMITED, limited.tone)
        assertEquals("Możesz czytać, ale aktualizacje na żywo są niedostępne.", limited.explanation)
        assertEquals(ChatFreshnessTone.CACHED, chatFreshness(connected.copy(live = ChatFreshnessLive.UNKNOWN)).tone)
    }

    @Test fun retainedHistoryDoesNotProveCurrentAndDoesNotDiagnoseNetworkFailure() {
        val cached = chatFreshness(ChatFreshnessFacts(ChatFreshnessHistory.RETAINED, ChatFreshnessLive.READY))
        assertEquals(ChatFreshnessTone.CACHED, cached.tone)
        assertEquals("Pokazuję zapisane wiadomości; aktualność rozmowy nie jest potwierdzona.", cached.explanation)
        assertEquals("Aktualność rozmowy nie jest potwierdzona.", chatFreshness(ChatFreshnessFacts()).explanation)
        assertEquals(ChatFreshnessTone.CACHED, chatFreshness(ChatFreshnessFacts(live = ChatFreshnessLive.UNAVAILABLE)).tone)
    }

    @Test fun boundedAccessRecoveryEndsWhenAttemptEndsAndNeverOffersASecondAttemptWhileRunning() {
        val retained = ChatFreshnessFacts(history = ChatFreshnessHistory.RETAINED, canCheckConnection = true)
        val recovering = chatFreshness(retained.copy(boundedAttemptRunning = true))
        assertEquals(ChatFreshnessTone.CONNECTING, recovering.tone)
        assertNull(recovering.actionLabel)
        assertEquals(ChatFreshnessTone.CACHED, chatFreshness(retained).tone)
    }

    @Test fun terminalDenialWinsOverRetainedHistoryAndPendingIndicators() {
        val ready = ChatFreshnessFacts(ChatFreshnessHistory.CONFIRMED_HEAD, ChatFreshnessLive.READY)
        for (history in listOf(ready, ready.copy(history = ChatFreshnessHistory.RETAINED))) {
            val revoked = chatFreshness(history.copy(boundedAttemptRunning = true,
                block = ChatFreshnessBlock.ACCESS_REVOKED, canCheckConnection = true))
            assertEquals(ChatFreshnessTone.BLOCKED, revoked.tone)
            assertEquals("Dostęp do czatu został cofnięty na komputerze.", revoked.explanation)
            assertNull(revoked.actionLabel)
        }
        for (reason in ChatFreshnessBlock.entries) {
            assertEquals(ChatFreshnessTone.BLOCKED, chatFreshness(ready.copy(block = reason)).tone)
        }
    }

    @Test fun failedConnectionOffersOnlyTheExplicitCheckWhenItIsAvailable() {
        val failed = ChatFreshnessFacts(history = ChatFreshnessHistory.RETAINED, block = ChatFreshnessBlock.CONNECTION_FAILED)
        assertNull(chatFreshness(failed).actionLabel)
        val withCheck = chatFreshness(failed.copy(canCheckConnection = true))
        assertEquals(ChatFreshnessTone.BLOCKED, withCheck.tone)
        assertEquals("Sprawdź połączenie", withCheck.actionLabel)
        val current = ChatFreshnessFacts(ChatFreshnessHistory.CONFIRMED_HEAD, ChatFreshnessLive.READY,
            canCheckConnection = true)
        assertNull(chatFreshness(current).actionLabel)
    }

    @Test fun lastConfirmationUsesOnlyObservedTimeIncludingAfterDisconnect() {
        val verified = ChatFreshnessFacts(ChatFreshnessHistory.CONFIRMED_HEAD, ChatFreshnessLive.READY)
        assertNull(chatFreshness(verified).lastConfirmedLabel)
        val time = Instant.parse("2026-11-25T13:07:00Z").atZone(ZoneId.of("Europe/Warsaw"))
        val published = verified.copy(lastConfirmedAt = time)
        val afterDisconnect = published.copy(history = ChatFreshnessHistory.RETAINED, live = ChatFreshnessLive.UNKNOWN)
        assertEquals("Ostatnie potwierdzenie: 25.11.2026, 14:07", chatFreshness(published).lastConfirmedLabel)
        assertEquals(chatFreshness(published).lastConfirmedLabel, chatFreshness(afterDisconnect).lastConfirmedLabel)
        assertNull(chatFreshness(afterDisconnect.copy(lastConfirmedAt = null)).lastConfirmedLabel)
    }
}
