package org.hermesmobile.app.ui

import android.app.Application
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.ui.unit.dp
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.platform.SoftwareKeyboardController
import androidx.compose.ui.platform.LocalViewConfiguration
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.Robolectric
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class)
class NavigationUiTest {
    @get:Rule val compose = createEmptyComposeRule()
    private lateinit var controller: org.robolectric.android.controller.ActivityController<ComponentActivity>
    private fun mount(content: @Composable () -> Unit) {
        controller = Robolectric.buildActivity(ComponentActivity::class.java).setup()
        controller.get().setContent { MaterialTheme { content() } }
    }
    @After fun close() { if (::controller.isInitialized) controller.pause().stop().destroy() }

    @Test fun nativeConversationSearchOwnsItsHorizontalTouchWithoutLeavingTheList() {
        var listVisible by mutableStateOf(true)
        var search by mutableStateOf("")
        var pageChanges = 0
        mount {
            ConversationPages(listVisible, true, {
                if (listVisible != it) pageChanges++
                listVisible = it
            }, Modifier.fillMaxSize().testTag("pages"),
                list = {
                    Box(Modifier.fillMaxWidth().testTag("nativeSearchBounds")) {
                        ConversationListControls(search, { search = it })
                    }
                    Text("Zwykła lista", Modifier.fillMaxWidth().height(200.dp))
                }, chat = { Text("Rozmowa") })
        }
        val field = compose.onNode(hasSetTextAction())
        field.performClick().performTextInput("szukane")
        field.assertIsFocused()
        compose.onNodeWithTag("nativeSearchBounds", useUnmergedTree = true).performTouchInput {
            swipeLeft(startX = width * .85f, endX = width * .15f, durationMillis = 500)
        }
        compose.waitForIdle()
        compose.runOnIdle {
            assertTrue("A drag that starts in native search must stay on the list", listVisible)
            assertEquals("The search gesture must not change pages", 0, pageChanges)
            assertEquals("szukane", search)
        }
        field.assertIsFocused()
    }

    @Test fun settingsBackAndDestructiveActionRequireExplicitChoice() {
        var backs = 0; var deletes = 0
        mount { SettingsScreen(false, "https://desktop.invalid", "Offline", "Push test", false,
            { backs++ }, {}, {}, {}, { deletes++ }) }
        compose.runOnIdle { controller.get().onBackPressedDispatcher.onBackPressed() }
        compose.runOnIdle { assertEquals(1, backs); assertEquals(0, deletes) }
        compose.onNodeWithText("Usuń lokalne parowanie i cache").performScrollTo().performClick()
        compose.runOnIdle { assertEquals(0, deletes) }
        compose.onNodeWithText("Zachowaj dane").performClick()
        compose.onNodeWithText("Usuń lokalne parowanie i cache").performClick()
        compose.onNodeWithText("Usuń świadomie").performClick()
        compose.runOnIdle { assertEquals(1, deletes) }
    }

    @Test fun swipeReturnsToSameChatWithoutChangingDraft() {
        var list by mutableStateOf(false)
        var draft by mutableStateOf("szkic bez wysyłki")
        mount { ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
            list = { Text("Lista rozmów") }, chat = { Text("Ostatnia rozmowa"); ChatComposer(draft, { draft = it }, true, {}, { fail("Swipe sent message") }) }) }
        compose.onNodeWithTag("pages").performTouchInput { swipeRight() }
        compose.waitForIdle()
        compose.runOnIdle { assertTrue(list); assertEquals("szkic bez wysyłki", draft) }
        compose.onNodeWithText("Lista rozmów").assertIsDisplayed()
        compose.onNodeWithTag("pages").performTouchInput { swipeLeft() }
        compose.waitForIdle()
        compose.runOnIdle { assertFalse(list); assertEquals("szkic bez wysyłki", draft) }
        compose.onNodeWithText("Ostatnia rozmowa").assertIsDisplayed()
    }

    @Test fun indicatorPulsesOnlyWhenFetchingAndKeepsFourColors() {
        var refreshing by mutableStateOf(false)
        mount { ConnectionIndicator(ConnectionState.OWNER_ACTION, refreshing) }
        compose.onNodeWithContentDescription("Połączenie: OWNER_ACTION").assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "Stan stały"))
        compose.runOnIdle { refreshing = true }
        compose.onNodeWithContentDescription("Połączenie: OWNER_ACTION").assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "Pobieranie rozmowy"))
        compose.runOnIdle { refreshing = false }
        compose.onNodeWithContentDescription("Połączenie: OWNER_ACTION").assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "Stan stały"))
        assertEquals(4, ConnectionState.entries.map(::connectionColor).distinct().size)
    }

    @Test fun newlySelectedConversationBecomesReachableWithoutRecreatingPager() {
        var list by mutableStateOf(true)
        var selected by mutableStateOf(false)
        mount { ConversationPages(list, selected, { list = it }, Modifier.fillMaxSize().testTag("pages"),
            list = { Text("Lista"); Button(onClick = { selected = true; list = false }) { Text("Wybierz A") } },
            chat = { Text("Rozmowa A") }) }
        compose.onNodeWithText("Wybierz A").performClick()
        compose.waitForIdle()
        compose.runOnIdle { assertFalse(list) }
        compose.onNodeWithText("Rozmowa A").assertIsDisplayed()
    }

    @Test fun gestureLockIsReferenceCountedAndExtraReleaseCannotPoisonNextGesture() {
        val lock = ConversationGestureLock()
        assertFalse(lock.locked)
        lock.acquire(); lock.acquire()
        assertTrue(lock.locked)
        lock.release()
        assertTrue(lock.locked)
        lock.release(); lock.release()
        assertFalse(lock.locked)
        lock.acquire()
        assertTrue(lock.locked)
        lock.release()
        assertFalse(lock.locked)
    }

    @Test fun protectedChildOwnsDownUntilUpOrCancelWithoutConsumingNativeTextEditing() {
        var list by mutableStateOf(false)
        var draft by mutableStateOf("edytowalny szkic")
        lateinit var lock: ConversationGestureLock
        var plainDowns = 0
        var plainDownWasLocked = false
        mount {
            ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
                list = { Text("Lista") }, chat = {
                    lock = checkNotNull(LocalConversationGestureLock.current)
                    OutlinedTextField(draft, { draft = it },
                        Modifier.fillMaxWidth().ownConversationGestures().testTag("protectedEditor"))
                    Text("Zwykła historia", Modifier.fillMaxWidth().height(200.dp)
                        .pointerInput(lock) {
                            // Observe the real hit path, not merely the semantics bounds.
                            // This must neither acquire ownership nor consume a change.
                            awaitPointerEventScope {
                                while (true) {
                                    val event = awaitPointerEvent(PointerEventPass.Initial)
                                    if (event.changes.any { it.pressed && !it.previousPressed }) {
                                        plainDowns++
                                        plainDownWasLocked = lock.locked
                                    }
                                }
                            }
                        }.testTag("plain"))
                })
        }
        // Editing/focus belongs to merged native TextField semantics; touch geometry
        // belongs to the tagged layout in the unmerged tree. Do not conflate them.
        val editor = compose.onNodeWithTag("protectedEditor")
        val editorTouch = compose.onNodeWithTag("protectedEditor", useUnmergedTree = true)
        editor.assertIsDisplayed().performClick().performTextInput(" — dopisany")
        compose.runOnIdle {
            assertTrue("Native text input must update the draft", draft.contains(" — dopisany"))
            assertFalse("Focus alone must not own the pager", lock.locked)
        }
        editorTouch.performTouchInput { down(center) }
        compose.runOnIdle { assertTrue("Protected editor must own the first down", lock.locked) }
        editorTouch.performTouchInput { up() }
        compose.runOnIdle { assertFalse("Native up must release ownership", lock.locked) }
        editorTouch.performTouchInput { down(center) }
        compose.runOnIdle { assertTrue("Protected editor must own the next down", lock.locked) }
        editorTouch.performTouchInput { cancel() }
        compose.runOnIdle { assertFalse("Native cancel must release ownership", lock.locked) }
        // Stay inside the real editor instead of starting exactly on its border.
        editorTouch.performTouchInput { swipeRight(startX = width * .1f, endX = width * .9f) }
        compose.runOnIdle {
            assertFalse("A protected native editing drag must not navigate", list)
            assertFalse("The editing drag must not leave stale ownership", lock.locked)
        }
        // Focus is still inside the editor: ONE ordinary interior swipe must navigate.
        // Default swipeRight starts at x=0 (the page/window edge), not an interior
        // history gesture. Use the tagged layout's unmerged bounds and prove delivery.
        editor.assertIsFocused()
        val plain = compose.onNodeWithTag("plain", useUnmergedTree = true)
        plain.assertIsDisplayed().performTouchInput {
            swipeRight(startX = width * .1f, endX = width * .9f)
        }
        compose.waitForIdle()
        compose.runOnIdle {
            assertEquals("The single outside down must reach the plain history", 1, plainDowns)
            assertFalse("Editor focus must not lock an outside down", plainDownWasLocked)
            assertTrue("One outside swipe must navigate despite editor focus", list)
            assertTrue("Navigation must preserve the edited draft", draft.contains(" — dopisany"))
            assertFalse("Navigation must not leave stale ownership", lock.locked)
        }
        compose.onNodeWithText("Lista").assertIsDisplayed()
    }

    private class FocusPagerProbe {
        var list by mutableStateOf(false)
        var draft by mutableStateOf("identyczny szkic")
        var downs = 0
        var hides = 0
        var transitions = 0
        var slop = 0f
        lateinit var lock: ConversationGestureLock
        val hidesAtTransition = mutableListOf<Int>()
    }

    @OptIn(ExperimentalComposeUiApi::class)
    private fun mountFocusPager(probe: FocusPagerProbe, history: @Composable ColumnScope.() -> Unit = {}) {
        val keyboard = object : SoftwareKeyboardController {
            override fun show() {}
            override fun hide() { probe.hides++ }
        }
        mount {
            probe.slop = LocalViewConfiguration.current.touchSlop
            CompositionLocalProvider(LocalSoftwareKeyboardController provides keyboard) {
                ConversationPages(probe.list, true, { probe.list = it }, Modifier.fillMaxSize().testTag("focusPages"),
                    list = {
                        OutlinedTextField("szukaj", {}, Modifier.fillMaxWidth().ownConversationGestures().testTag("listEditor"))
                        Text("Lista kontrolna")
                    }, chat = {
                        probe.lock = checkNotNull(LocalConversationGestureLock.current)
                        OutlinedTextField(probe.draft, { probe.draft = it },
                            Modifier.fillMaxWidth().ownConversationGestures().testTag("focusEditor"))
                        Button(onClick = { probe.list = true }) { Text("Własny powrót do listy") }
                        history()
                        Text("Kontrolna historia", Modifier.fillMaxWidth().height(120.dp)
                            .pointerInput(probe) {
                                awaitPointerEventScope {
                                    while (true) {
                                        val event = awaitPointerEvent(PointerEventPass.Initial)
                                        if (event.changes.any { it.pressed && !it.previousPressed }) probe.downs++
                                    }
                                }
                            }.testTag("focusPlain"))
                    }, onPageTransition = {
                        probe.transitions++
                        probe.hidesAtTransition += probe.hides
                    })
            }
        }
    }

    @Test fun oneInteriorSwipeWithNoFocusIsTheControlForFocusedPager() = assertSingleFocusPagerSwipe(focused = false)

    @Test fun oneInteriorSwipeWithNativeFocusAndNoPreviousProtectedDragNavigates() = assertSingleFocusPagerSwipe(focused = true)

    private fun assertSingleFocusPagerSwipe(focused: Boolean) {
        val probe = FocusPagerProbe()
        mountFocusPager(probe)
        val editor = compose.onNodeWithTag("focusEditor")
        if (focused) editor.performClick().assertIsFocused() else editor.assertIsNotFocused()
        compose.runOnIdle { assertFalse(probe.lock.locked); probe.hides = 0 }
        compose.onNodeWithTag("focusPlain", useUnmergedTree = true).performTouchInput {
            swipeRight(startX = width * .1f, endX = width * .9f)
        }
        compose.runOnIdle {
            assertEquals("Exactly one history DOWN, no retry", 1, probe.downs)
            assertTrue("The only changed input is native editor focus=$focused", probe.list)
            assertEquals(1, probe.transitions)
            assertTrue(probe.hidesAtTransition.single() > 0)
            assertEquals("identyczny szkic", probe.draft)
            assertFalse(probe.lock.locked)
        }
        compose.onNodeWithText("Lista kontrolna").assertIsDisplayed()
    }

    @Test fun horizontalIntentReleasesFocusBeforeUpButOnlySettlementNotifiesPresentation() {
        val probe = FocusPagerProbe()
        mountFocusPager(probe)
        val editor = compose.onNodeWithTag("focusEditor")
        editor.performClick().assertIsFocused()
        compose.runOnIdle { probe.hides = 0 }
        val plain = compose.onNodeWithTag("focusPlain", useUnmergedTree = true)
        plain.performTouchInput {
            down(Offset(width * .1f, centerY))
            moveTo(Offset(width * .1f + probe.slop * .5f, centerY), delayMillis = 40)
        }
        editor.assertIsFocused()
        compose.runOnIdle { assertEquals(0, probe.hides); assertEquals(0, probe.transitions); assertFalse(probe.list) }
        plain.performTouchInput { moveTo(Offset(width * .4f, centerY), delayMillis = 40) }
        // Still the same DOWN and still pressed: settledPage-only blur is too late.
        editor.assertIsNotFocused()
        compose.runOnIdle {
            assertEquals(1, probe.downs)
            assertEquals("IME must be dismissed at unclaimed horizontal slop", 1, probe.hides)
            assertEquals("A drag is not yet a presentation transition", 0, probe.transitions)
            assertFalse(probe.list)
        }
        plain.performTouchInput {
            moveTo(Offset(width * .9f, centerY), delayMillis = 40)
            up()
        }
        compose.runOnIdle {
            assertTrue(probe.list); assertEquals(1, probe.downs); assertEquals(1, probe.transitions)
            assertEquals("identyczny szkic", probe.draft)
        }
    }

    @Test fun cancelledOutsideHorizontalIntentDoesNotReportAPresentationTransition() {
        val probe = FocusPagerProbe()
        mountFocusPager(probe)
        compose.onNodeWithTag("focusEditor").performClick().assertIsFocused()
        compose.runOnIdle { probe.hides = 0 }
        compose.onNodeWithTag("focusPlain", useUnmergedTree = true).performTouchInput {
            down(Offset(width * .1f, centerY))
            moveTo(Offset(width * .3f, centerY), delayMillis = 300)
            cancel()
        }
        compose.runOnIdle {
            assertEquals(1, probe.downs)
            assertTrue("A deliberate horizontal intent already dismisses IME", probe.hides > 0)
            assertFalse(probe.list)
            assertEquals("Cancelling before a page change must not collapse presentation panels", 0, probe.transitions)
            assertEquals("identyczny szkic", probe.draft)
        }
        compose.onNodeWithTag("focusEditor").assertIsDisplayed().assertIsNotFocused()
    }

    @Test fun focusedTapVerticalAndProtectedDragDoNotDismissEvenAfterProtectedUp() {
        val probe = FocusPagerProbe()
        mountFocusPager(probe) {
            LazyColumn(Modifier.fillMaxWidth().height(100.dp).testTag("focusVertical")) {
                items(40) { Text("Pion $it", Modifier.fillMaxWidth().height(48.dp)) }
            }
        }
        val editor = compose.onNodeWithTag("focusEditor")
        editor.performClick().assertIsFocused()
        compose.runOnIdle { probe.hides = 0 }
        val plain = compose.onNodeWithTag("focusPlain", useUnmergedTree = true)
        plain.performTouchInput { click(center) }
        editor.assertIsFocused()
        plain.performTouchInput { down(center); moveTo(center + Offset(2f, 0f)); cancel() }
        editor.assertIsFocused()
        compose.onNodeWithTag("focusVertical").performTouchInput { swipeUp() }
        compose.onNodeWithText("Pion 0").assertIsNotDisplayed()
        editor.assertIsFocused()
        compose.onNodeWithTag("focusEditor", useUnmergedTree = true).performTouchInput {
            swipeRight(startX = width * .1f, endX = width * .9f)
        }
        editor.assertIsFocused()
        compose.runOnIdle {
            assertEquals("Native editing/vertical/tap must not hide IME", 0, probe.hides)
            assertFalse(probe.list); assertEquals(0, probe.transitions); assertFalse(probe.lock.locked)
            assertEquals("identyczny szkic", probe.draft)
        }
    }

    @Test fun focusedCodeBoundaryAndNativeScrollDoNotDismiss() = assertFocusedHorizontalChild(table = false)

    @Test fun focusedTableBoundaryAndNativeScrollDoNotDismiss() = assertFocusedHorizontalChild(table = true)

    private fun assertFocusedHorizontalChild(table: Boolean) {
        val probe = FocusPagerProbe()
        lateinit var scroll: androidx.compose.foundation.ScrollState
        mountFocusPager(probe) {
            scroll = rememberScrollState()
            // No ownConversationGestures: consumed native movement must win on Main
            // before the page's pre-pager observer even at the child's boundary.
            Column(Modifier.fillMaxWidth().height(80.dp).horizontalScroll(scroll).testTag("focusHorizontal")) {
                if (table) Row { repeat(12) { Text("Komórka $it", Modifier.width(140.dp)) } }
                else Text("native source ".repeat(200), softWrap = false)
            }
        }
        val editor = compose.onNodeWithTag("focusEditor")
        editor.performClick().assertIsFocused()
        compose.runOnIdle { probe.hides = 0 }
        compose.onNodeWithTag("focusHorizontal").performTouchInput { swipeRight(startX = width * .1f, endX = width * .9f) }
        editor.assertIsFocused()
        compose.onNodeWithTag("focusHorizontal").performTouchInput { swipeLeft(startX = width * .9f, endX = width * .1f) }
        editor.assertIsFocused()
        compose.runOnIdle {
            assertTrue("The native child must actually scroll", scroll.value > 0)
            assertEquals(0, probe.hides); assertFalse(probe.list); assertEquals(0, probe.transitions)
        }
        compose.onNodeWithTag("focusPlain", useUnmergedTree = true).performTouchInput {
            swipeRight(startX = width * .1f, endX = width * .9f)
        }
        compose.runOnIdle {
            assertEquals(1, probe.downs); assertTrue(probe.list); assertEquals(1, probe.transitions)
            assertEquals("identyczny szkic", probe.draft)
        }
    }

    @Test fun ownButtonAndProgrammaticReturnDismissFocusedPagesAndNotifyOnlyRealTransitions() {
        val probe = FocusPagerProbe()
        mountFocusPager(probe)
        compose.onNodeWithTag("focusEditor").performClick().assertIsFocused()
        compose.runOnIdle { probe.hides = 0 }
        compose.onNodeWithText("Własny powrót do listy").performClick()
        compose.onNodeWithTag("listEditor").assertIsDisplayed()
        compose.runOnIdle {
            assertTrue(probe.list); assertEquals(1, probe.transitions)
            assertTrue("The old editor must dismiss before button transition notification", probe.hidesAtTransition.single() > 0)
        }
        compose.onNodeWithTag("listEditor").performClick().assertIsFocused()
        compose.runOnIdle { probe.hides = 0; probe.list = false }
        compose.onNodeWithTag("focusEditor").assertIsDisplayed().assertIsNotFocused()
        compose.runOnIdle {
            assertFalse(probe.list); assertEquals(2, probe.transitions)
            assertTrue("Programmatic navigation also dismisses the focused list editor", probe.hidesAtTransition.last() > 0)
            probe.list = false // No new presentation transition.
        }
        compose.runOnIdle { assertEquals(2, probe.transitions); assertEquals("identyczny szkic", probe.draft) }
    }

    @Test fun disposingProtectedChildDuringDownReleasesPagerLock() {
        var show by mutableStateOf(true)
        var list by mutableStateOf(false)
        lateinit var lock: ConversationGestureLock
        mount {
            ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
                list = { Text("Lista") }, chat = {
                    lock = checkNotNull(LocalConversationGestureLock.current)
                    if (show) Text("Chroniony", Modifier.fillMaxWidth().height(100.dp)
                        .ownConversationGestures().testTag("protected"))
                    Text("Historia", Modifier.fillMaxWidth().height(200.dp).testTag("plain"))
                })
        }
        compose.onNodeWithTag("protected").performTouchInput { down(center) }
        compose.runOnIdle { assertTrue(lock.locked); show = false }
        compose.waitForIdle()
        compose.runOnIdle { assertFalse(lock.locked) }
        compose.onNodeWithTag("pages").performTouchInput { cancel() }
        compose.onNodeWithTag("plain").performTouchInput { swipeRight() }
        compose.runOnIdle { assertTrue(list) }
    }

    @Test fun noSelectionCannotOpenOrCreateChatEvenWithStaleChatVisibilityRequest() {
        var list by mutableStateOf(false)
        var transitions = 0
        mount {
            ConversationPages(list, false, { list = it }, Modifier.fillMaxSize().testTag("pages"),
                list = { Text("Wybierz rozmowę") }, chat = { fail("No selected conversation must not compose a chat") },
                onPageTransition = { transitions++ })
        }
        compose.onNodeWithText("Wybierz rozmowę").assertIsDisplayed()
        compose.onNodeWithTag("pages").performTouchInput { swipeLeft() }
        compose.runOnIdle { assertTrue(list); assertEquals(0, transitions) }
    }

    @Test fun latestNavigationCallbacksReceiveOnlySettledTransitionsFromSwipeAndButtons() {
        var list by mutableStateOf(false)
        var version by mutableStateOf(0)
        val transitions = mutableListOf<Int>()
        val visibleEvents = mutableListOf<Pair<Int, Boolean>>()
        mount {
            val capturedVersion = version
            ConversationPages(list, true, { visibleEvents += capturedVersion to it; list = it },
                Modifier.fillMaxSize().testTag("pages"),
                list = { Text("Lista") }, chat = { Text("Czat") },
                onPageTransition = { transitions += capturedVersion })
        }
        compose.runOnIdle { visibleEvents.clear(); version = 1 }
        compose.onNodeWithTag("pages").performTouchInput { swipeRight() }
        compose.runOnIdle {
            assertTrue(list)
            assertEquals(listOf(1), transitions)
            assertEquals(listOf(1 to true), visibleEvents)
            list = false // The same input as header navigation, no new session.
        }
        compose.waitForIdle()
        compose.runOnIdle {
            assertFalse(list)
            assertEquals(listOf(1, 1), transitions)
            assertEquals(listOf(1 to true, 1 to false), visibleEvents)
        }
    }

    @Test fun codeBoundaryRemainderDoesNotEscapeChildNestedScroll() = assertHorizontalBoundaries(table = false)

    @Test fun tableBoundaryRemainderDoesNotEscapeChildNestedScroll() = assertHorizontalBoundaries(table = true)

    private fun assertHorizontalBoundaries(table: Boolean) {
        var list by mutableStateOf(false)
        var transitions = 0
        val childStates = mutableMapOf<String, androidx.compose.foundation.ScrollState>()
        @Composable fun ProtectedContent(page: String) {
            val state = rememberScrollState()
            childStates[page] = state
            // Deliberately no ownConversationGestures: the page-column post-scroll
            // fence must handle native horizontalScroll overflow independently.
            Column(Modifier.fillMaxWidth().height(140.dp).horizontalScroll(state).testTag("$page-inner")) {
                if (table) repeat(3) { row ->
                    Row { repeat(8) { cell -> Text("Cell $row:$cell", Modifier.width(160.dp).height(40.dp)) } }
                } else Text("native code ".repeat(250), softWrap = false)
            }
            Text("Zwykła historia $page", Modifier.fillMaxWidth().height(160.dp).testTag("$page-plain"))
            if (page == "chat") ChatComposer("szkic", {}, true, {}, { fail("Pager must not send") },
                onMic = { fail("Pager must not activate audio") })
        }
        mount {
            ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
                list = { ProtectedContent("list") }, chat = { ProtectedContent("chat") },
                onPageTransition = { transitions++ })
        }
        compose.runOnIdle { assertEquals(0, childStates.getValue("chat").value) }
        // Outward drag at the start boundary would otherwise open the conversation list.
        repeat(2) { compose.onNodeWithTag("chat-inner").performTouchInput { swipeRight() } }
        compose.runOnIdle { assertFalse(list); assertEquals(0, transitions) }
        compose.onNodeWithTag("chat-inner").performTouchInput { swipeLeft() }
        compose.runOnIdle { assertTrue("Inner native scrolling must still work", childStates.getValue("chat").value > 0) }
        compose.onNodeWithTag("chat-plain").performTouchInput { swipeRight() }
        compose.runOnIdle { assertTrue(list); assertEquals(1, transitions) }
        compose.runOnIdle {
            kotlinx.coroutines.runBlocking { childStates.getValue("list").scrollTo(childStates.getValue("list").maxValue) }
        }
        repeat(2) { compose.onNodeWithTag("list-inner").performTouchInput { swipeLeft() } }
        compose.runOnIdle { assertTrue(list); assertEquals(1, transitions) }
        compose.onNodeWithTag("list-inner").performTouchInput { swipeRight() }
        compose.runOnIdle { assertTrue(childStates.getValue("list").value < childStates.getValue("list").maxValue) }
        compose.onNodeWithTag("list-plain").performTouchInput { swipeLeft() }
        compose.runOnIdle { assertFalse(list); assertEquals(2, transitions) }
    }

    @Test fun protectedVerticalChildStillScrollsNativelyAndCanceledPlainGestureHasNoTransition() {
        var list by mutableStateOf(false)
        var transitions = 0
        mount {
            ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
                list = { Text("Lista") }, chat = {
                    Text("Zwykła historia", Modifier.fillMaxWidth().height(160.dp).testTag("plain"))
                    LazyColumn(Modifier.fillMaxSize().ownConversationGestures().testTag("protectedVertical")) {
                        items(60) { Text("Wiersz $it", Modifier.fillMaxWidth().height(70.dp)) }
                    }
                }, onPageTransition = { transitions++ })
        }
        compose.onNodeWithTag("protectedVertical").performTouchInput { swipeUp() }
        compose.onNodeWithText("Wiersz 0").assertIsNotDisplayed()
        compose.runOnIdle { assertFalse(list); assertEquals(0, transitions) }
        compose.onNodeWithTag("plain").performTouchInput {
            down(center)
            moveTo(center + androidx.compose.ui.geometry.Offset(2f, 0f))
            cancel()
        }
        compose.runOnIdle { assertFalse(list); assertEquals(0, transitions) }
        compose.onNodeWithTag("plain").performTouchInput { swipeRight() }
        compose.runOnIdle { assertTrue(list); assertEquals(1, transitions) }
    }

    @Test fun productionMarkdownCodeAndTablesKeepBoundarySwipesInsideChat() {
        var list by mutableStateOf(false)
        var table by mutableStateOf(false)
        mount {
            ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
                list = { Text("Lista") }, chat = {
                    MessageMarkdown(if (table) "| Cell A | Cell B | Cell C | Cell D |\n| --- | --- | --- | --- |\n| 1 | 2 | 3 | 4 |"
                        else "```kotlin\n" + "val source = 123; ".repeat(70) + "\n```")
                    Text("Zwykła historia", Modifier.fillMaxWidth().height(200.dp).testTag("plain"))
                })
        }
        val innerHorizontal = SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.HorizontalScrollAxisRange) and
            !hasTestTag("pages")
        compose.waitUntil(5_000) { compose.onAllNodes(innerHorizontal).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodes(innerHorizontal).onFirst().performTouchInput { swipeRight() }
        compose.runOnIdle { assertFalse(list); table = true }
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Cell A").fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodes(innerHorizontal).onFirst().performTouchInput { swipeRight() }
        compose.runOnIdle { assertFalse(list) }
        compose.onNodeWithTag("plain").performTouchInput { swipeRight() }
        compose.runOnIdle { assertTrue(list) }
    }

    @Test fun nestedCodeScrollDoesNotNavigateAndVerticalTimelineStillScrolls() {
        var list by mutableStateOf(false)
        mount { ConversationPages(list, true, { list = it }, Modifier.fillMaxSize().testTag("pages"),
            list = { Text("Lista") }, chat = {
                Row(Modifier.fillMaxWidth().height(80.dp).horizontalScroll(rememberScrollState()).testTag("code")) {
                    Text("Kod ".repeat(300))
                }
                LazyColumn(Modifier.fillMaxSize().testTag("timeline")) {
                    items(60) { Text("Wiadomość $it", Modifier.height(70.dp)) }
                }
            }) }
        compose.onNodeWithTag("code").performTouchInput { swipeLeft() }
        compose.onNodeWithTag("code").performTouchInput { swipeRight() }
        compose.runOnIdle { assertFalse(list) }
        compose.onNodeWithTag("timeline").performTouchInput { swipeUp() }
        compose.onNodeWithText("Wiadomość 0").assertIsNotDisplayed()
        compose.runOnIdle { assertFalse(list) }
    }
}
