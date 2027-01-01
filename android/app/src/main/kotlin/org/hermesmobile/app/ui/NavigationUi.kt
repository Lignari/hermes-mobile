package org.hermesmobile.app.ui

import androidx.activity.compose.BackHandler
import androidx.compose.animation.core.*
import androidx.compose.foundation.background
import androidx.compose.foundation.border
import androidx.compose.foundation.clickable
import androidx.compose.foundation.focusable
import androidx.compose.foundation.gestures.awaitEachGesture
import androidx.compose.foundation.gestures.awaitFirstDown
import androidx.compose.foundation.layout.*
import androidx.compose.foundation.pager.*
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.selection.toggleable
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.*
import androidx.compose.runtime.*
import androidx.compose.ui.Modifier
import androidx.compose.ui.Alignment
import androidx.compose.ui.composed
import androidx.compose.ui.draw.alpha
import androidx.compose.ui.focus.FocusRequester
import androidx.compose.ui.focus.focusRequester
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.input.pointer.PointerEventPass
import androidx.compose.ui.input.pointer.PointerType
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalLayoutDirection
import androidx.compose.ui.unit.LayoutDirection
import kotlin.math.abs
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.LocalSoftwareKeyboardController
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.semantics.*
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import org.hermesmobile.app.R
import org.hermesmobile.app.data.ClientDiagnostics

/** Desktop filters plug into this slot; no invented local session metadata. */
@Composable fun ConversationListControls(
    search: String,
    onSearch: (String) -> Unit,
    sealed: Boolean = false,
    searchFocusRequester: FocusRequester? = null,
    filters: @Composable () -> Unit = {},
) {
    val colors = MaterialTheme.colorScheme
    val searchHint = tr(R.string.list_search_hint)
    val clearSearchDesc = tr(R.string.list_search_clear)
    Row(
        Modifier.fillMaxWidth().padding(start = 13.dp, end = 13.dp, top = 12.dp, bottom = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
        horizontalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(
            Modifier.weight(1f).heightIn(min = 48.dp).ownConversationGestures()
                .background(colors.surfaceVariant, RoundedCornerShape(12.dp))
                .border(1.dp, colors.outline, RoundedCornerShape(12.dp))
                .padding(start = 11.dp, end = 2.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(7.dp),
        ) {
            ReferenceIcon("search", modifier = Modifier.size(17.dp), tint = colors.onSurfaceVariant)
            SealedSecureTextInput(sealed = sealed) {
                BasicTextField(
                    search,
                    onSearch,
                    singleLine = true,
                    keyboardOptions = androidx.compose.foundation.text.KeyboardOptions(
                        autoCorrectEnabled = !sealed,
                        platformImeOptions = if (sealed) {
                            androidx.compose.ui.text.input.PlatformImeOptions(privateImeOptions = "nm")
                        } else null,
                    ),
                    textStyle = MaterialTheme.typography.bodyMedium.copy(fontSize = 15.sp, color = colors.onSurface),
                    cursorBrush = SolidColor(colors.onSurface),
                    modifier = Modifier.weight(1f).heightIn(min = 48.dp).ownConversationGestures()
                        .then(if (searchFocusRequester != null) Modifier.focusRequester(searchFocusRequester) else Modifier)
                        .semantics { contentDescription = searchHint },
                    decorationBox = { input ->
                        Box(contentAlignment = Alignment.CenterStart, modifier = Modifier.heightIn(min = 48.dp)) {
                            if (search.isEmpty()) Text(
                                searchHint,
                                color = colors.onSurfaceVariant,
                                style = MaterialTheme.typography.bodyMedium.copy(fontSize = 15.sp),
                            )
                            input()
                        }
                    },
                )
            }
            if (search.isNotEmpty()) {
                IconButton(
                    onClick = { onSearch("") },
                    modifier = Modifier.size(48.dp)
                        .semantics { testTag = "SearchClearButton"; contentDescription = clearSearchDesc },
                ) {
                    Text("✕", style = MaterialTheme.typography.titleMedium, color = colors.onSurfaceVariant)
                }
            }
        }
        filters()
    }
}

fun connectionColor(state: ConnectionState): Color = when (state) {
    ConnectionState.CONNECTED -> Color(0xff39ff73)
    ConnectionState.OWNER_ACTION -> Color(0xffff9800)
    ConnectionState.ERROR -> Color(0xffff3046)
    ConnectionState.OFFLINE -> Color.Gray
}

@OptIn(androidx.compose.ui.ExperimentalComposeUiApi::class)
@Composable fun ConnectionIndicator(state: ConnectionState, refreshing: Boolean, renewalObservation: String? = null) {
    val alpha = if (refreshing) {
        val transition = rememberInfiniteTransition(label = "conversation-fetch")
        transition.animateFloat(1f, .3f, infiniteRepeatable(tween(650), RepeatMode.Reverse), label = "alpha").value
    } else 1f
    Box(Modifier.padding(end = 8.dp).size(8.dp).alpha(alpha).background(connectionColor(state), androidx.compose.foundation.shape.CircleShape).semantics {
        contentDescription = "Połączenie: ${state.name}"
        stateDescription = if (refreshing) "Pobieranie rozmowy" else "Stan stały"
        if (renewalObservation != null) {
            testTagsAsResourceId = true
            testTag = renewalObservation
        }
    })
}

/** UI-thread gesture ownership, shared by protected descendants of one pager. */
@Stable
class ConversationGestureLock {
    private var owners by mutableIntStateOf(0)
    val locked: Boolean get() = owners > 0

    fun acquire() { owners++ }
    fun release() { if (owners > 0) owners-- }
}

val LocalConversationGestureLock: ProvidableCompositionLocal<ConversationGestureLock?> =
    staticCompositionLocalOf { null }

/**
 * Observe the child's pointer lifetime without consuming native editing/scroll events.
 * Focus and IME do not own the pager: only a down that starts here acquires the lock.
 * Nested protected children are safe; every acquire is paired on up/cancel/disposal.
 */
fun Modifier.ownConversationGestures(): Modifier = composed {
    val lock = LocalConversationGestureLock.current
    if (lock == null) this else pointerInput(lock) {
        awaitEachGesture {
            awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Initial)
            lock.acquire()
            try {
                do {
                    val event = awaitPointerEvent(PointerEventPass.Final)
                } while (event.changes.any { it.pressed })
            } finally {
                lock.release()
            }
        }
    }
}

/**
 * This connection belongs on the page COLUMN, below HorizontalPager. Only leftover
 * horizontal scroll dispatched by an inner scrollable is fenced; direct pager
 * swipes never pass through it. No pre-scroll or vertical delta is consumed.
 */
private class ConversationChildScrollFence : NestedScrollConnection {
    override fun onPostScroll(consumed: Offset, available: Offset, source: NestedScrollSource): Offset =
        Offset(available.x, 0f)

    override suspend fun onPostFling(consumed: androidx.compose.ui.unit.Velocity, available: androidx.compose.ui.unit.Velocity): androidx.compose.ui.unit.Velocity =
        androidx.compose.ui.unit.Velocity(available.x, 0f)
}

@Composable fun ConversationPages(
    listVisible: Boolean,
    hasConversation: Boolean,
    onListVisible: (Boolean) -> Unit,
    modifier: Modifier = Modifier,
    list: @Composable ColumnScope.() -> Unit,
    chat: @Composable ColumnScope.() -> Unit,
    // Presentation-only notification, shared by header navigation and settled swipes.
    // Owners may collapse panels here; never stop audio or mutate a session.
    onPageTransition: () -> Unit = {},
) {
    val currentHasConversation by rememberUpdatedState(hasConversation)
    val currentOnListVisible by rememberUpdatedState(onListVisible)
    val currentOnPageTransition by rememberUpdatedState(onPageTransition)
    val currentLayoutDirection by rememberUpdatedState(LocalLayoutDirection.current)
    val focusManager = LocalFocusManager.current
    val keyboard = LocalSoftwareKeyboardController.current
    val restingFocus = remember { FocusRequester() }
    val currentDismissEditor by rememberUpdatedState<() -> Unit>({
        keyboard?.hide()
        focusManager.clearFocus(force = true)
        // A neutral target OUTSIDE page items prevents restoring the sole editable
        // target after clearFocus, without focusing another session's editor.
        restingFocus.requestFocus()
    })
    val gestureLock = remember { ConversationGestureLock() }
    val childScrollFence = remember { ConversationChildScrollFence() }
    val pager = rememberPagerState(initialPage = if (listVisible || !hasConversation) 0 else 1, pageCount = { 2 })
    LaunchedEffect(listVisible, hasConversation) {
        val target = if (listVisible || !hasConversation) 0 else 1
        if (pager.currentPage != target || pager.currentPageOffsetFraction != 0f) {
            // Header/button navigation must release the old page's focused/pinned
            // editor BEFORE moving it, just like a deliberate outside pager drag.
            currentDismissEditor()
            pager.scrollToPage(target)
        }
    }
    LaunchedEffect(pager) {
        var previousPage = pager.settledPage
        snapshotFlow { pager.settledPage }.collect { page ->
            if (page == 1 && !currentHasConversation) {
                pager.scrollToPage(0)
            } else {
                if (previousPage != page) {
                    // Fallback for accessibility/programmatic pager actions. Pointer
                    // drags already dismiss before scrolling, not after visibility wins.
                    currentDismissEditor()
                    currentOnPageTransition()
                    previousPage = page
                }
                currentOnListVisible(page == 0)
            }
        }
    }
    CompositionLocalProvider(LocalConversationGestureLock provides gestureLock) {
        HorizontalPager(pager, modifier.focusRequester(restingFocus).focusable(), userScrollEnabled = hasConversation && !gestureLock.locked,
            beyondViewportPageCount = 0) { page ->
            Column(Modifier.fillMaxSize().nestedScroll(childScrollFence)
                .pointerInput(pager, gestureLock) {
                    awaitEachGesture {
                        // Main visits descendants first, then this page, THEN the
                        // pager. Initial would run before native selection/scroll
                        // can claim the move; Final would run after the pager.
                        val down = awaitFirstDown(requireUnconsumed = false, pass = PointerEventPass.Main)
                        // Latch ownership for the WHOLE touch, including after UP
                        // releases the public lock. Do not use delayed DragInteraction
                        // events plus the then-current (possibly released) lock.
                        var candidate = currentHasConversation && !gestureLock.locked && down.type != PointerType.Mouse
                        do {
                            val event = awaitPointerEvent(PointerEventPass.Main)
                            val change = event.changes.firstOrNull { it.id == down.id }
                            if (change == null) break
                            if (candidate) {
                                val delta = change.position - down.position
                                if (gestureLock.locked || event.changes.count { it.pressed } > 1 ||
                                    change.isConsumed || !change.pressed || !currentHasConversation) {
                                    candidate = false
                                } else if (abs(delta.y) > viewConfiguration.touchSlop && abs(delta.y) >= abs(delta.x)) {
                                    // A vertical gesture cannot later turn into an IME-dismiss gesture.
                                    candidate = false
                                } else if (abs(delta.x) > viewConfiguration.touchSlop && abs(delta.x) > abs(delta.y)) {
                                    val backward = (delta.x > 0f) == (currentLayoutDirection == LayoutDirection.Ltr)
                                    if (if (backward) pager.canScrollBackward else pager.canScrollForward) {
                                        // Unclaimed horizontal slop on this page: release native
                                        // focus/pinning before the pager handles this same move.
                                        // No consume(), synthetic scroll or presentation callback.
                                        currentDismissEditor()
                                    }
                                    candidate = false
                                }
                            }
                        } while (event.changes.any { it.pressed })
                    }
                }) {
                if (page == 0) list() else if (hasConversation) chat()
            }
        }
    }
}

@Composable fun SettingsScreen(
    light: Boolean, endpoint: String, status: String, pushStatus: String, busy: Boolean,
    onBack: () -> Unit, onTheme: () -> Unit, onRefresh: () -> Unit,
    onPush: () -> Unit, onForget: () -> Unit,
    setup: (@Composable () -> Unit)? = null,
    showModeHint: Boolean = true,
    onModeHint: (Boolean) -> Unit = {},
    onQueue: (() -> Unit)? = null,
    connectionNotice: @Composable () -> Unit = {},
    voiceSettings: (@Composable () -> Unit)? = null,
    updateSettings: (@Composable () -> Unit)? = null,
    onTestPush: (() -> Unit)? = null,
    pushTestStatus: String? = null,
    pushTesting: Boolean = false,
    diagnosticContent: @Composable () -> Unit = {},
    appearanceContent: (@Composable () -> Unit)? = null,
    aboutContent: (@Composable () -> Unit)? = null,
) {
    var confirmForget by remember { mutableStateOf(false) }
    var diagnosticsExpanded by remember { mutableStateOf(false) }
    var connectionExpanded by remember { mutableStateOf(false) }
    val colors = MaterialTheme.colorScheme
    val labelStyle = MaterialTheme.typography.bodyMedium
    val detailStyle = MaterialTheme.typography.bodySmall
    @Composable fun section(title: String, first: Boolean = false) {
        Text(title.uppercase(java.util.Locale.ROOT), Modifier.padding(top = if (first) 4.dp else 23.dp, bottom = 8.dp),
            color = colors.onSurfaceVariant,
            style = MaterialTheme.typography.labelSmall.copy(fontWeight = FontWeight.Medium, letterSpacing = 1.sp))
    }
    @Composable fun setting(label: String, subtitle: String? = null, enabled: Boolean = true,
        warn: Boolean = false, checked: Boolean? = null, onClick: (() -> Unit)? = null,
        trailing: @Composable () -> Unit = { ReferenceIcon("chevron", modifier = Modifier.size(16.dp), tint = colors.onSurfaceVariant) }) {
        val interaction = if (checked != null && onClick != null) Modifier.toggleable(checked, enabled = enabled, role = Role.Switch) { onClick() }
            else if (onClick != null) Modifier.clickable(enabled = enabled, role = Role.Button, onClick = onClick) else Modifier
        Row(Modifier.fillMaxWidth().then(interaction).heightIn(min = 57.dp).padding(vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
            Column(Modifier.weight(1f)) {
                Text(label, style = labelStyle, color = (if (warn) colors.error else colors.onSurface).copy(alpha = if (enabled) 1f else .4f))
                if (!subtitle.isNullOrBlank()) Text(subtitle, Modifier.padding(top = 4.dp), style = detailStyle, color = colors.onSurfaceVariant)
            }
            trailing()
        }
        HorizontalDivider(color = colors.outline)
    }
    BackHandler { onBack() }
    Column(Modifier.fillMaxSize().background(colors.background).verticalScroll(rememberScrollState())
        .padding(start = 16.dp, end = 16.dp, top = 12.dp, bottom = 20.dp)) {
        Row(
            Modifier.fillMaxWidth().padding(bottom = 6.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            IconButton(
                onClick = onBack,
                modifier = Modifier.size(48.dp).semantics { testTag = "SettingsBackButton"; contentDescription = "Wróć" },
            ) {
                Text("←", style = MaterialTheme.typography.titleLarge, color = colors.onSurface)
            }
            Text("Ustawienia", style = MaterialTheme.typography.headlineSmall)
        }
        Text("Podstawowe ustawienia klienta mobilnego.", Modifier.padding(bottom = 16.dp),
            style = detailStyle, color = colors.onSurfaceVariant)
        section("Wygląd", first = true)
        if (appearanceContent != null) {
            appearanceContent()
        } else {
            setting("Motyw aplikacji", if (light) "Jasny" else "Ciemny", onClick = onTheme,
                trailing = { ReferenceIcon(if (light) "sun" else "moon", modifier = Modifier.size(16.dp), tint = colors.onSurfaceVariant) })
        }
        section("Połączenie z komputerem")
        connectionNotice()
        setting("Hermes na komputerze", endpoint.ifBlank { "Nie skonfigurowano połączenia" }, onClick = { connectionExpanded = !connectionExpanded },
            trailing = { Text("Podgląd", style = detailStyle.copy(fontSize = 10.sp), color = colors.onSurfaceVariant) })
        if (connectionExpanded) {
            Text(endpoint.ifBlank { "Nie skonfigurowano połączenia" }, Modifier.padding(top = 10.dp), style = detailStyle, color = colors.onSurfaceVariant)
            Text(status, Modifier.padding(top = 4.dp, bottom = 10.dp), style = detailStyle, color = colors.onSurfaceVariant)
        }
        setting("Sprawdź połączenie", status, enabled = !busy, onClick = onRefresh)
        setup?.invoke()
        section("Powiadomienia")
        setting("Powiadomienia systemowe", pushStatus, onClick = onPush,
            trailing = { ReferenceIcon("chevron", "Sprawdź powiadomienia", modifier = Modifier.size(16.dp), tint = colors.onSurfaceVariant) })
        if (onTestPush != null) {
            setting("Wyślij testowy push", pushTestStatus ?: "Wyślij testowe powiadomienie z PC (Tailscale)",
                enabled = !pushTesting && !busy, onClick = onTestPush,
                trailing = { Text(if (pushTesting) "Wysyłanie…" else "Test", style = detailStyle.copy(fontSize = 10.sp), color = colors.primary) })
        }
        if (voiceSettings != null) {
            section("Głos (STT / TTS)")
            voiceSettings()
        }
        if (updateSettings != null) {
            section("Aktualizacje aplikacji")
            updateSettings()
        }
        section("Rzadkie operacje")
        if (onQueue != null) setting("Szkice i kolejka", onClick = onQueue)
        setting("Usuń lokalne parowanie i cache", enabled = !busy, warn = true, onClick = { confirmForget = true })
        // Explicit disclosure remains available without subscribing to samples while collapsed.
        TextButton(onClick = { diagnosticsExpanded = !diagnosticsExpanded },
            modifier = Modifier.semantics { stateDescription = if (diagnosticsExpanded) "Rozwinięta" else "Zwinięta" },
            contentPadding = PaddingValues(horizontal = 0.dp)) {
            ReferenceIcon("info", modifier = Modifier.size(14.dp), tint = colors.onSurfaceVariant)
            Spacer(Modifier.width(6.dp))
            Text("Diagnostyka", style = detailStyle.copy(fontSize = 10.sp), color = colors.onSurfaceVariant)
        }
        if (diagnosticsExpanded) {
            diagnosticContent()
            // Observe and compose samples only after explicit disclosure, not merely off-screen.
            val diagnostics by ClientDiagnostics.samples.collectAsStateWithLifecycle()
            Text("Metryki lokalne — maks. 128 próbek, tylko w pamięci", style = MaterialTheme.typography.titleSmall)
            Text("Oddzielne okna obserwacji STT / oczekiwania modelu / odtwarzania TTS nie są pomiarem czasu samego silnika ani inferencji. Brak takich natywnych timestampów nie jest zastępowany zgadywaniem.", style = MaterialTheme.typography.labelSmall)
            if (diagnostics.isEmpty()) Text("Brak zebranych próbek — nie wykonano pomiaru")
            diagnostics.groupBy { it.stage }.forEach { (stage, values) ->
                Text("${stage.name}: ${values.size} próbek, ostatnia ${values.last().elapsedMs} ms", style = MaterialTheme.typography.labelSmall)
            }
            TextButton(onClick = ClientDiagnostics::clear) { Text("Wyczyść metryki lokalne") }
        }
        if (aboutContent != null) {
            section("O aplikacji")
            aboutContent()
        }
    }
    if (confirmForget) AlertDialog(
        onDismissRequest = { confirmForget = false }, title = { Text("Usunąć lokalne dane?") },
        text = { Text("Usunie to lokalne parowanie, szkice i cache. Urządzenie odwołaj oddzielnie na PC.") },
        dismissButton = { TextButton(onClick = { confirmForget = false }) { Text("Zachowaj dane") } },
        confirmButton = { TextButton(onClick = { confirmForget = false; onForget() }, enabled = !busy) { Text("Usuń świadomie") } },
    )
}
