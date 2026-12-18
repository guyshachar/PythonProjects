package com.refereex.cheerapp.ui

import androidx.appcompat.app.AppCompatDelegate
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.safeDrawingPadding
import androidx.compose.foundation.layout.statusBarsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.Switch
import androidx.compose.material3.TextButton
import androidx.compose.material3.darkColorScheme
import android.Manifest
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.foundation.horizontalScroll
import com.refereex.cheerapp.model.CatalogPlay
import com.refereex.cheerapp.net.ApiClient
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalUriHandler
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalView
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.os.LocaleListCompat
import androidx.media3.ui.AspectRatioFrameLayout
import androidx.media3.ui.PlayerView
import com.google.mlkit.vision.codescanner.GmsBarcodeScanning
import com.refereex.cheerapp.R
import com.refereex.cheerapp.net.JoinLink
import com.refereex.cheerapp.net.JoinTarget
import com.refereex.cheerapp.model.SeatReport
import kotlinx.coroutines.launch
import kotlinx.coroutines.tasks.await

private val Accent = Color(0xFF2EE66B)

@Composable
fun CheerTheme(content: @Composable () -> Unit) {
    MaterialTheme(
        colorScheme = darkColorScheme(
            primary = Accent,
            onPrimary = Color(0xFF04140A),
            background = Color(0xFF0B0D10),
            surface = Color(0xFF14181D),
        ),
        content = content,
    )
}

@Composable
fun Root(vm: ShowViewModel) {
    if (vm.target == null) JoinScreen(vm) else ShowScreen(vm)
}

/** EN / עב - sets the per-app locale (also changeable from Android's own per-app language
 * setting, see res/xml/locales_config.xml). The activity recreates; the show keeps running. */
@Composable
fun LanguageSwitch(tint: Color = Color.White) {
    val current = AppCompatDelegate.getApplicationLocales().toLanguageTags()
        .ifEmpty { LocalContext.current.resources.configuration.locales[0].language }
    Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
        listOf("en" to "EN", "he" to "עב").forEach { (tag, label) ->
            val selected = current.startsWith(tag) || (tag == "he" && current.startsWith("iw"))
            TextButton(onClick = { AppCompatDelegate.setApplicationLocales(LocaleListCompat.forLanguageTags(tag)) }) {
                Text(label, color = if (selected) tint else tint.copy(alpha = 0.45f), fontWeight = if (selected) FontWeight.Bold else FontWeight.Normal)
            }
        }
    }
}

@Composable
fun JoinScreen(vm: ShowViewModel) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var eventId by rememberSaveable { mutableStateOf("") }
    var showServer by rememberSaveable { mutableStateOf(false) }
    var server by rememberSaveable { mutableStateOf(vm.serverUrl) }
    var error by remember { mutableStateOf<String?>(null) }
    val notCheerApp = stringResource(R.string.qr_not_cheerapp)
    val scanFailedFmt = stringResource(R.string.scan_failed, "%s")

    Column(
        Modifier
            .fillMaxSize()
            .background(MaterialTheme.colorScheme.background)
            .safeDrawingPadding()
            .verticalScroll(rememberScrollState())
            .padding(horizontal = 24.dp),
    ) {
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            AccountRow(vm, Modifier.weight(1f))
            LanguageSwitch()
        }
        Spacer(Modifier.height(32.dp))
        Text("●", color = Accent, fontSize = 40.sp)
        Text(stringResource(R.string.join_title), fontSize = 30.sp, fontWeight = FontWeight.Bold, color = Color.White)
        Spacer(Modifier.height(8.dp))
        Text(stringResource(R.string.join_subtitle), color = Color(0xFF8B95A3))
        Spacer(Modifier.height(28.dp))

        Button(
            onClick = {
                error = null
                scope.launch {
                    runCatching { GmsBarcodeScanning.getClient(context).startScan().await() }
                        .onSuccess { code ->
                            val parsed = code.rawValue?.let(JoinLink::parse)
                            if (parsed != null) vm.join(parsed) else error = notCheerApp
                        }
                        .onFailure { e ->
                            // Back-press out of the scanner surfaces as a cancellation; not an error.
                            if (e !is kotlinx.coroutines.CancellationException && e.message?.contains("cancel", true) != true) {
                                error = scanFailedFmt.format(e.message ?: "")
                            }
                        }
                }
            },
            modifier = Modifier.fillMaxWidth().height(56.dp),
        ) { Text(stringResource(R.string.scan_qr), fontSize = 17.sp, fontWeight = FontWeight.SemiBold) }

        Text(
            stringResource(R.string.or),
            color = Color(0xFF8B95A3),
            modifier = Modifier.fillMaxWidth().padding(vertical = 16.dp),
            textAlign = androidx.compose.ui.text.style.TextAlign.Center,
        )

        OutlinedTextField(
            value = eventId,
            onValueChange = { eventId = it },
            label = { Text(stringResource(R.string.event_id)) },
            singleLine = true,
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Ascii, imeAction = ImeAction.Go),
            modifier = Modifier.fillMaxWidth(),
        )
        Spacer(Modifier.height(10.dp))
        OutlinedButton(
            onClick = {
                // Accept a pasted full join link as well as a bare event id.
                val target = JoinLink.parse(eventId.trim()) ?: eventId.trim().takeIf { it.isNotEmpty() }?.let { JoinTarget(it, null) }
                target?.let(vm::join)
            },
            enabled = eventId.isNotBlank(),
            modifier = Modifier.fillMaxWidth().height(50.dp),
        ) { Text(stringResource(R.string.join_without_zone)) }

        error?.let {
            Spacer(Modifier.height(12.dp))
            Text(it, color = Color(0xFFFF6B6B))
        }

        Spacer(Modifier.height(16.dp))
        var showCatalog by rememberSaveable { mutableStateOf(false) }
        OutlinedButton(onClick = { showCatalog = true }, modifier = Modifier.fillMaxWidth().height(50.dp)) {
            Text(stringResource(R.string.play_on_phone))
        }
        if (showCatalog) PlayCatalogDialog(vm.serverUrl, onPick = { showCatalog = false; vm.playSolo(it) }) { showCatalog = false }

        Spacer(Modifier.height(32.dp))
        var showPerms by rememberSaveable { mutableStateOf(false) }
        TextButton(onClick = { showPerms = true }) { Text(stringResource(R.string.perm_title), color = Color(0xFF8B95A3)) }
        if (showPerms) ActionPermissionsDialog(vm) { showPerms = false }
        TextButton(onClick = { showServer = !showServer }) { Text(stringResource(R.string.advanced), color = Color(0xFF8B95A3)) }
        if (showServer) {
            OutlinedTextField(
                value = server,
                onValueChange = {
                    server = it
                    vm.updateServerUrl(it)
                },
                label = { Text(stringResource(R.string.server_url)) },
                singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
                modifier = Modifier.fillMaxWidth(),
            )
        }
        Spacer(Modifier.height(24.dp))
    }
}

@Composable
fun ShowScreen(vm: ShowViewModel) {
    val view = LocalView.current
    DisposableEffect(Unit) {
        view.keepScreenOn = true
        onDispose { view.keepScreenOn = false }
    }
    val stage = vm.stage
    // Show reminders need notification permission (Android 13+); ask once when joining.
    val notifPermission = androidx.activity.compose.rememberLauncherForActivityResult(
        androidx.activity.result.contract.ActivityResultContracts.RequestPermission()
    ) { }
    LaunchedEffect(Unit) {
        if (android.os.Build.VERSION.SDK_INT >= 33) notifPermission.launch(android.Manifest.permission.POST_NOTIFICATIONS)
    }
    var showSeatDialog by rememberSaveable { mutableStateOf(false) }
    if (showSeatDialog) SeatDialog(vm) { showSeatDialog = false }

    // Location + Bluetooth scanning for zone positioning. Optional: whatever the fan answers,
    // the show goes on (QR / whole-venue fallback).
    val permissionLauncher = rememberLauncherForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        vm.onLocationPermissionsResult()
    }
    LaunchedEffect(Unit) {
        val perms = buildList {
            add(Manifest.permission.ACCESS_FINE_LOCATION)
            add(Manifest.permission.ACCESS_COARSE_LOCATION)
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.S) add(Manifest.permission.BLUETOOTH_SCAN)
        }
        permissionLauncher.launch(perms.toTypedArray())
    }

    Box(Modifier.fillMaxSize().background(stage.background)) {
        stage.image?.let {
            Image(it, contentDescription = null, contentScale = ContentScale.Fit, modifier = Modifier.fillMaxSize())
        }
        stage.videoPlayer?.let { player ->
            AndroidView(
                factory = { ctx ->
                    PlayerView(ctx).apply {
                        useController = false
                        resizeMode = AspectRatioFrameLayout.RESIZE_MODE_ZOOM
                    }
                },
                update = { it.player = player },
                onRelease = { it.player = null },
                modifier = Modifier.fillMaxSize(),
            )
        }
        stage.hint?.let { hint ->
            Text(
                hint,
                color = Color.White,
                fontSize = 30.sp,
                fontWeight = androidx.compose.ui.text.font.FontWeight.Bold,
                textAlign = androidx.compose.ui.text.style.TextAlign.Center,
                lineHeight = 36.sp,
                modifier = Modifier
                    .align(Alignment.BottomCenter)
                    .padding(start = 20.dp, end = 20.dp, bottom = 90.dp)
                    .background(Color.Black.copy(alpha = 0.72f), androidx.compose.foundation.shape.RoundedCornerShape(18.dp))
                    .padding(horizontal = 22.dp, vertical = 14.dp),
            )
        }

        if (vm.isSolo && vm.phase is Phase.Ended) {
            Button(
                onClick = vm::playAgain,
                modifier = Modifier.align(Alignment.BottomCenter).padding(bottom = 60.dp),
            ) { Text(stringResource(R.string.solo_again), fontSize = 18.sp) }
        }
        Column(
            Modifier
                .fillMaxWidth()
                .background(Color.Black.copy(alpha = 0.6f))
                .statusBarsPadding()
                .padding(start = 14.dp, end = 4.dp, top = 4.dp, bottom = 6.dp),
        ) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Text(if (vm.isSolo) soloStatusText(vm.phase) else statusText(vm.phase), color = Accent, fontSize = 14.sp, modifier = Modifier.weight(1f))
                LanguageSwitch(tint = Accent)
            }
            vm.location?.let { loc ->
                val zoneLabel = loc.zoneId ?: stringResource(R.string.location_no_zone)
                val via = when (loc.source) {
                    "seat" -> stringResource(R.string.location_src_seat)
                    "beacon" -> stringResource(R.string.location_src_beacon)
                    "qr" -> stringResource(R.string.location_src_qr)
                    "gps" -> stringResource(R.string.location_src_gps)
                    else -> null
                }
                Text(
                    if (via != null) stringResource(R.string.location_line, zoneLabel, via) else stringResource(R.string.location_line_unknown),
                    color = Color.White.copy(alpha = 0.75f),
                    fontSize = 12.sp,
                )
            }
            if (vm.qrNotRecognized) Text(stringResource(R.string.qr_not_recognized), color = Color(0xFFFFC857), fontSize = 13.sp)
            if (vm.backgroundedWarning) Text(stringResource(R.string.backgrounded_warning), color = Color(0xFFFFC857), fontSize = 13.sp)
            Row(Modifier.horizontalScroll(rememberScrollState())) {
                if (!vm.isSolo) TextButton(onClick = { showSeatDialog = true }) {
                    val s = vm.seat
                    Text(
                        if (s != null) stringResource(R.string.seat_button_set, s.section, s.row, s.seat) else stringResource(R.string.seat_button),
                        color = Accent,
                    )
                }
                var showPerms by rememberSaveable { mutableStateOf(false) }
                TextButton(onClick = { showPerms = true }) { Text(stringResource(R.string.perm_short), color = Accent) }
                if (showPerms) ActionPermissionsDialog(vm) { showPerms = false }
                TextButton(onClick = vm::toggleMute) {
                    Text(stringResource(if (vm.muted) R.string.muted_button else R.string.mute_button),
                        color = if (vm.muted) Color(0xFFFFC857) else Accent)
                }
                TextButton(onClick = vm::toggleScreenOff) {
                    Text(stringResource(if (vm.screenOff) R.string.screen_off_button else R.string.screen_button),
                        color = if (vm.screenOff) Color(0xFFFFC857) else Accent)
                }
                TextButton(onClick = vm::leave) { Text(stringResource(R.string.leave), color = Color.White.copy(alpha = 0.7f)) }
                if (vm.phase is Phase.Failed) {
                    TextButton(onClick = { vm.retry() }) { Text(stringResource(R.string.retry), color = Accent) }
                }
            }
        }
    }
}

@Composable
private fun soloStatusText(phase: Phase): String = when (phase) {
    is Phase.Countdown -> stringResource(R.string.solo_starts_in, phase.playName, phase.seconds)
    is Phase.Live -> stringResource(R.string.solo_live, phase.playName)
    is Phase.Ended -> stringResource(R.string.solo_ended)
    is Phase.Downloading -> stringResource(R.string.solo_downloading, phase.done, phase.total)
    else -> statusText(phase)
}

/** Plays anyone may run on their own phone: tap one and it plays here, now. */
@Composable
fun PlayCatalogDialog(serverUrl: String, onPick: (String) -> Unit, onClose: () -> Unit) {
    var plays by remember { mutableStateOf<List<CatalogPlay>?>(null) }
    var failed by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(serverUrl) {
        runCatching { ApiClient(serverUrl).catalogPlays() }.onSuccess { plays = it }.onFailure { failed = it.message ?: "error" }
    }
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(stringResource(R.string.play_on_phone)) },
        text = {
            val list = plays
            when {
                failed != null -> Text(failed!!)
                list == null -> CircularProgressIndicator()
                list.isEmpty() -> Text(stringResource(R.string.catalog_empty))
                else -> Column(Modifier.verticalScroll(rememberScrollState()), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    list.forEach { p ->
                        OutlinedButton(onClick = { onPick(p.playId) }, modifier = Modifier.fillMaxWidth()) {
                            Text("▶ " + p.name, modifier = Modifier.weight(1f))
                            Text(stringResource(R.string.catalog_length, maxOf(1L, Math.round(p.durationMs / 1000.0))), color = Color.Gray, fontSize = 12.sp)
                        }
                    }
                }
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text(stringResource(R.string.seat_close)) } },
    )
}

@Composable
private fun statusText(phase: Phase): String = when (phase) {
    Phase.Joining -> stringResource(R.string.joining_event)
    is Phase.Syncing -> stringResource(R.string.joined, phase.eventName)
    is Phase.WaitingForShow ->
        if (phase.confidenceMs != null) stringResource(R.string.synced_waiting_show, phase.zoneId, phase.confidenceMs)
        else stringResource(R.string.waiting_for_publish, phase.zoneId)
    is Phase.Downloading -> stringResource(R.string.downloading_assets, phase.zoneId, phase.done, phase.total)
    is Phase.Countdown -> stringResource(R.string.play_starts_in, phase.zoneId, phase.playName, phase.seconds)
    is Phase.Live -> stringResource(R.string.play_live, phase.zoneId, phase.playName)
    is Phase.Ended -> stringResource(R.string.show_ended, phase.zoneId)
    is Phase.Failed -> stringResource(R.string.error_prefix, phase.message)
}


/** Gate / section / row / seat entry. Gate is optional; the backend maps the seat to a zone. */
@Composable
private fun SeatDialog(vm: ShowViewModel, onDismiss: () -> Unit) {
    val current = vm.seat
    var gate by rememberSaveable { mutableStateOf(current?.gate ?: "") }
    var section by rememberSaveable { mutableStateOf(current?.section ?: "") }
    var row by rememberSaveable { mutableStateOf(current?.row ?: "") }
    var seat by rememberSaveable { mutableStateOf(current?.seat ?: "") }
    val feedback = vm.seatFeedback
    LaunchedEffect(feedback) {
        if (feedback == SeatFeedback.Recognized) {
            kotlinx.coroutines.delay(1000)
            onDismiss()
        }
    }
    AlertDialog(
        onDismissRequest = onDismiss,
        title = { Text(stringResource(R.string.seat_title)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
                Text(stringResource(R.string.seat_hint), fontSize = 13.sp, color = Color(0xFF8B95A3))
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    SeatField(stringResource(R.string.seat_gate), gate, Modifier.weight(1f)) { gate = it }
                    SeatField(stringResource(R.string.seat_section), section, Modifier.weight(1f)) { section = it }
                }
                Row(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    SeatField(stringResource(R.string.seat_row), row, Modifier.weight(1f)) { row = it }
                    SeatField(stringResource(R.string.seat_seat), seat, Modifier.weight(1f)) { seat = it }
                }
                when (feedback) {
                    SeatFeedback.Saving -> Text(stringResource(R.string.seat_saving), fontSize = 13.sp)
                    SeatFeedback.Recognized -> Text(stringResource(R.string.seat_recognized), fontSize = 13.sp, color = Accent)
                    SeatFeedback.NotRecognized -> Text(stringResource(R.string.seat_not_recognized), fontSize = 13.sp, color = Color(0xFFFFC857))
                    SeatFeedback.Offline -> Text(stringResource(R.string.seat_offline), fontSize = 13.sp, color = Color(0xFFFFC857))
                    null -> {}
                }
            }
        },
        confirmButton = {
            TextButton(
                enabled = section.isNotBlank() && row.isNotBlank() && seat.isNotBlank(),
                onClick = { vm.saveSeat(SeatReport(section.trim(), row.trim(), seat.trim(), gate.trim().ifEmpty { null })) },
            ) { Text(stringResource(R.string.seat_save)) }
        },
        dismissButton = {
            Row {
                if (current != null) {
                    TextButton(onClick = {
                        vm.saveSeat(null)
                        onDismiss()
                    }) { Text(stringResource(R.string.seat_clear)) }
                }
                TextButton(onClick = onDismiss) { Text(stringResource(R.string.seat_close)) }
            }
        },
    )
}

@Composable
private fun SeatField(label: String, value: String, modifier: Modifier, onChange: (String) -> Unit) {
    OutlinedTextField(
        value = value,
        onValueChange = { if (it.length <= 20) onChange(it) },
        label = { Text(label) },
        singleLine = true,
        modifier = modifier,
    )
}


// --- Optional fan sign-in ------------------------------------------------------------------

/** "Sign in (optional)" on the Join screen, or who is signed in with a Sign out link. */
@Composable
fun AccountRow(vm: ShowViewModel, modifier: Modifier = Modifier) {
    var open by remember { mutableStateOf(false) }
    Row(modifier, verticalAlignment = Alignment.CenterVertically) {
        val a = vm.account
        if (a != null) {
            Text(
                stringResource(R.string.signed_in_as, a.name ?: "+${a.mobileNo}"),
                fontSize = 13.sp, color = Color.White.copy(alpha = 0.75f),
                modifier = Modifier.weight(1f, fill = false),
            )
            if (a.role == "admin") {
                val uri = LocalUriHandler.current
                TextButton(onClick = { uri.openUri(vm.serverUrl.trimEnd('/') + "/web/admin.html") }) {
                    Text(stringResource(R.string.admin_screen), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = Accent)
                }
            }
            TextButton(onClick = { vm.signOut() }) {
                Text(stringResource(R.string.sign_out), fontSize = 13.sp, color = Color.White.copy(alpha = 0.6f))
            }
        } else {
            TextButton(onClick = { open = true }, contentPadding = PaddingValues(0.dp)) {
                Text(stringResource(R.string.sign_in_optional), fontSize = 13.sp, fontWeight = FontWeight.SemiBold, color = Accent)
            }
        }
    }
    if (open) SignInDialog(vm) { open = false; vm.cancelSignIn() }
}

@Composable
fun SignInDialog(vm: ShowViewModel, onClose: () -> Unit) {
    val context = LocalContext.current
    val st = vm.signIn
    var mobile by remember { mutableStateOf("") }
    var code by remember { mutableStateOf("") }

    // Close once signed in.
    LaunchedEffect(vm.account) { if (vm.account != null) onClose() }
    // Back from WhatsApp: check right away instead of waiting for the next poll.
    val lifecycle = androidx.lifecycle.compose.LocalLifecycleOwner.current.lifecycle
    DisposableEffect(lifecycle) {
        val obs = androidx.lifecycle.LifecycleEventObserver { _, e ->
            if (e == androidx.lifecycle.Lifecycle.Event.ON_RESUME) vm.pollPairingNow()
        }
        lifecycle.addObserver(obs)
        onDispose { lifecycle.removeObserver(obs) }
    }

    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(stringResource(R.string.sign_in_title)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                Text(stringResource(R.string.sign_in_hint), fontSize = 13.sp)
                Button(
                    onClick = {
                        vm.startWhatsAppSignIn { url ->
                            runCatching {
                                context.startActivity(android.content.Intent(android.content.Intent.ACTION_VIEW, android.net.Uri.parse(url)))
                            }
                        }
                    },
                    enabled = !st.busy,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(stringResource(R.string.sign_in_whatsapp)) }
                if (st.waiting) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                        CircularProgressIndicator(Modifier.size(16.dp), strokeWidth = 2.dp)
                        Text(stringResource(R.string.sign_in_waiting), fontSize = 13.sp)
                    }
                }
                Text(stringResource(R.string.sign_in_or_code), fontSize = 13.sp, fontWeight = FontWeight.SemiBold)
                OutlinedTextField(
                    value = mobile, onValueChange = { mobile = it },
                    label = { Text(stringResource(R.string.sign_in_mobile)) }, singleLine = true,
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Phone),
                    modifier = Modifier.fillMaxWidth(),
                )
                OutlinedButton(
                    onClick = { vm.requestCode(mobile) },
                    enabled = !st.busy && mobile.count { it.isDigit() } >= 9,
                    modifier = Modifier.fillMaxWidth(),
                ) { Text(stringResource(R.string.sign_in_send_code)) }
                if (st.codeSent) {
                    OutlinedTextField(
                        value = code, onValueChange = { code = it.filter(Char::isDigit).take(6) },
                        label = { Text(stringResource(R.string.sign_in_code)) }, singleLine = true,
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.NumberPassword),
                        modifier = Modifier.fillMaxWidth(),
                    )
                    Button(
                        onClick = { vm.verifyCode(mobile, code) },
                        enabled = !st.busy && code.length >= 4,
                        modifier = Modifier.fillMaxWidth(),
                    ) { Text(stringResource(R.string.sign_in_verify)) }
                }
                val err = when {
                    st.error == SignInError.Expired -> stringResource(R.string.sign_in_expired)
                    else -> st.errorText
                }
                if (err != null) Text(err, color = Color(0xFFFF6B6B), fontSize = 13.sp)
            }
        },
        confirmButton = {},
        dismissButton = { TextButton(onClick = onClose) { Text(stringResource(R.string.seat_close)) } },
    )
}


/** "What my phone may do": the fan's own on/off per effect type. */
@Composable
fun ActionPermissionsDialog(vm: ShowViewModel, onClose: () -> Unit) {
    val labels = mapOf(
        "screen_paint" to (R.string.perm_screen_paint to R.string.perm_screen_paint_hint),
        "flash" to (R.string.perm_flash to R.string.perm_flash_hint),
        "photo" to (R.string.perm_photo to R.string.perm_photo_hint),
        "video" to (R.string.perm_video to R.string.perm_video_hint),
        "audio" to (R.string.perm_audio to R.string.perm_audio_hint),
    )
    AlertDialog(
        onDismissRequest = onClose,
        title = { Text(stringResource(R.string.perm_title)) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                ACTION_TYPES.forEach { type ->
                    val (label, hint) = labels.getValue(type)
                    Row(verticalAlignment = Alignment.CenterVertically) {
                        Column(Modifier.weight(1f)) {
                            Text(stringResource(label))
                            Text(stringResource(hint), fontSize = 12.sp, color = Color.Gray)
                        }
                        Switch(checked = type in vm.allowedActionTypes, onCheckedChange = { vm.setActionAllowed(type, it) })
                    }
                }
                Text(stringResource(R.string.perm_footer), fontSize = 12.sp, color = Color.Gray)
            }
        },
        confirmButton = { TextButton(onClick = onClose) { Text(stringResource(R.string.seat_close)) } },
    )
}
