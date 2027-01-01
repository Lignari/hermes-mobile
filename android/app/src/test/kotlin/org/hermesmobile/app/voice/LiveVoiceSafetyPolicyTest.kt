package org.hermesmobile.app.voice

import android.app.Application
import android.media.AudioDeviceInfo
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.material3.MaterialTheme
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.onNodeWithTag
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.hermesmobile.app.ui.LiveVoiceChatBar
import org.hermesmobile.app.ui.LiveVoicePhase

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class LiveVoiceSafetyPolicyTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>

    @After
    fun tearDown() {
        if (::controller.isInitialized) controller.pause().stop().destroy()
    }

    @Test fun fgsPolicyRequiresExplicitOptInVisibleActivityAndPermissions() {
        assertFalse(VoiceFgsPolicy.canStartForeground(false, true, true, true, sdkInt = 35))
        assertFalse(VoiceFgsPolicy.canStartForeground(true, false, true, true, sdkInt = 35))
        assertFalse(VoiceFgsPolicy.canStartForeground(true, true, false, true, sdkInt = 35))
        assertFalse(VoiceFgsPolicy.canStartForeground(true, true, true, false, sdkInt = 35))
        assertNotNull(VoiceFgsPolicy.missingRequirementMessage(true, true, true, false, sdkInt = 35))

        assertTrue(VoiceFgsPolicy.canStartForeground(true, true, true, true, sdkInt = 35))
        assertNull(VoiceFgsPolicy.missingRequirementMessage(true, true, true, true, sdkInt = 35))
        // Pre-API 33 does not require runtime POST_NOTIFICATIONS
        assertTrue(VoiceFgsPolicy.canStartForeground(true, true, true, false, sdkInt = 32))
    }

    @Test fun privateAudioDevicePolicyDetectsBluetoothAndExcludesBuiltInSpeaker() {
        assertTrue(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_BLUETOOTH_A2DP))
        assertTrue(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_BLUETOOTH_SCO))
        assertTrue(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_BLE_HEADSET))
        assertTrue(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_WIRED_HEADSET))
        assertTrue(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_USB_HEADSET))
        assertFalse(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_BUILTIN_SPEAKER))
        assertFalse(PrivateAudioDevicePolicy.isPrivateHeadsetType(AudioDeviceInfo.TYPE_BUILTIN_EARPIECE))
    }

    @Test fun liveVoiceChatBarShowsCloudBadgeLocalVadFgsToggleAndBluetoothPauseReason() {
        var fgsToggled = 0
        var pauseToggled = 0
        var vadToggled = 0
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent {
            org.hermesmobile.app.ui.ProvideAppLanguage(org.hermesmobile.app.ui.AppLanguage.PL) {
            MaterialTheme {
                LiveVoiceChatBar(
                    phase = LiveVoicePhase.PAUSED,
                    elapsedMs = 4_200L,
                    liveLevel = 0f,
                    providerLabel = "ElevenLabs",
                    error = null,
                    onPrimaryAction = {},
                    onClose = {},
                    isCloudProvider = true,
                    localVadEnabled = true,
                    backgroundFgsEnabled = true,
                    pauseReason = "Rozłączono słuchawki Bluetooth — wstrzymano sesję głosową, aby nie przełączyć na głośnik.",
                    onToggleBackgroundFgs = { fgsToggled++ },
                    onTogglePause = { pauseToggled++ },
                    onToggleLocalVad = { vadToggled++ },
                )
            }
            }
        }
        compose.onNodeWithText("Live Chat • Wstrzymano").assertIsDisplayed()
        compose.onNodeWithText("ElevenLabs (chmura) • VAD lokalny (~1,5 s)").assertIsDisplayed()
        compose.onNodeWithTag("LiveVoicePauseReason").assertIsDisplayed()
        compose.onNodeWithTag("LiveVoiceFgsToggle").performClick()
        compose.onNodeWithTag("LiveVoiceVadToggle").performClick()
        compose.onNodeWithTag("LiveVoicePauseResume").performClick()
        compose.runOnIdle {
            assertTrue(fgsToggled == 1)
            assertTrue(vadToggled == 1)
            assertTrue(pauseToggled == 1)
        }
    }

    @Test fun floatingOverlayPolicyEnforcesMinimizedUnlockedNonSealedActiveAndPermission() {
        // Shown ONLY when minimized + unlocked + non-Sealed + active + overlay permission granted
        assertTrue(
            VoiceFloatingOverlayPolicy.shouldShowOverlay(
                isAppInBackground = true,
                isScreenLocked = false,
                isSealedProfile = false,
                phase = LiveVoicePhase.LISTENING,
                hasOverlayPermission = true,
            ),
        )
        assertTrue(
            VoiceFloatingOverlayPolicy.shouldShowOverlay(
                isAppInBackground = true,
                isScreenLocked = false,
                isSealedProfile = false,
                phase = LiveVoicePhase.PAUSED,
                hasOverlayPermission = true,
            ),
        )
        // Never in foreground
        assertFalse(VoiceFloatingOverlayPolicy.shouldShowOverlay(false, false, false, LiveVoicePhase.LISTENING, true))
        // Never on locked screen
        assertFalse(VoiceFloatingOverlayPolicy.shouldShowOverlay(true, true, false, LiveVoicePhase.LISTENING, true))
        // Never on Sealed profile
        assertFalse(VoiceFloatingOverlayPolicy.shouldShowOverlay(true, false, true, LiveVoicePhase.LISTENING, true))
        // Never when IDLE
        assertFalse(VoiceFloatingOverlayPolicy.shouldShowOverlay(true, false, false, LiveVoicePhase.IDLE, true))
        // Never without SYSTEM_ALERT_WINDOW permission
        assertFalse(VoiceFloatingOverlayPolicy.shouldShowOverlay(true, false, false, LiveVoicePhase.LISTENING, false))
    }

    @Test fun continuousMicFgsStaysHeldAcrossActiveLiveVoicePhases() {
        assertTrue(VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(LiveVoicePhase.LISTENING))
        assertTrue(VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(LiveVoicePhase.TRANSCRIBING))
        assertTrue(VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(LiveVoicePhase.THINKING))
        assertTrue(VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(LiveVoicePhase.SPEAKING))
        assertFalse(VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(LiveVoicePhase.PAUSED))
        assertFalse(VoiceFloatingOverlayPolicy.shouldIncludeMicInFgs(LiveVoicePhase.IDLE))
    }
}
