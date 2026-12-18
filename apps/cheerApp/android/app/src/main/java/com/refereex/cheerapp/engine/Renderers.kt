package com.refereex.cheerapp.engine

import android.content.Context
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraManager
import android.os.Handler
import android.os.Looper
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.media3.common.Player
import com.refereex.cheerapp.assets.AssetStore
import com.refereex.cheerapp.model.Cue

/**
 * What the full-screen stage shows right now. Each screen cue takes a token; its own timeout only
 * resets the stage if no later cue has taken over since, so overlapping cues don't clobber
 * each other.
 */
class StageState {
    var background by mutableStateOf(Color.Black)
    var image by mutableStateOf<ImageBitmap?>(null)
    var videoPlayer by mutableStateOf<Player?>(null)
    /** Caption over the stage while an effect with a hint runs; the newest wins. */
    var hint by mutableStateOf<String?>(null)
    private var token = 0L
    private var hintToken = 0L
    private val hintHandler = Handler(Looper.getMainLooper())

    fun showHint(text: String, forMs: Long): Long {
        val mine = ++hintToken
        hint = text
        hintHandler.postDelayed({ clearHint(mine) }, forMs)
        return mine
    }

    fun clearHint(t: Long) {
        if (t == hintToken) hint = null
    }

    fun take(): Long = ++token
    fun resetIf(t: Long) {
        if (t == token) clear()
    }
    fun clear() {
        hint = null
        background = Color.Black
        image = null
        videoPlayer = null
    }
}

/** Builds the per-type renderers for one show. Must be called and used on the main thread. */
class Renderers(
    context: Context,
    private val stage: StageState,
    private val assets: AssetStore,
    /** The fan's Mute switch, read when a sound or video starts. */
    private val isMuted: () -> Boolean = { false },
) {
    private val main = Handler(Looper.getMainLooper())
    private val torch = Torch(context)

    fun all(): Map<String, CueRenderer> = mapOf(
        "flash" to CueRenderer(::flash),
        "screen_paint" to CueRenderer(::color),
        "photo" to CueRenderer(::image),
        "video" to CueRenderer(::video),
        "audio" to CueRenderer(::audio),
    )

    fun release() = torch.off()

    /** Real camera LED where the phone has one (the platform edge over web's screen strobe);
     * falls back to a white/black screen strobe on devices without a flash. */
    private fun flash(cue: Cue): () -> Unit {
        val halfPeriodMs = (1000.0 / cue.frequencyHz / 2).toLong().coerceAtLeast(25)
        val endAt = System.currentTimeMillis() + cue.durationMs
        val useTorch = torch.available
        val t = stage.take()
        var on = false
        var stopped = false
        val tick = object : Runnable {
            override fun run() {
                if (stopped) return
                on = !on
                if (System.currentTimeMillis() >= endAt) on = false
                if (useTorch) torch.set(on) else stage.background = if (on) Color.White else Color.Black
                if (on || System.currentTimeMillis() < endAt) main.postDelayed(this, halfPeriodMs)
                else if (!useTorch) stage.resetIf(t)
            }
        }
        tick.run()
        return {
            stopped = true
            main.removeCallbacks(tick)
            if (useTorch) torch.off() else stage.resetIf(t)
        }
    }

    private fun color(cue: Cue): () -> Unit {
        val t = stage.take()
        stage.clear()
        stage.background = parseHex(cue.hex)
        return resetAfter(cue, t)
    }

    private fun image(cue: Cue): (() -> Unit)? {
        val bitmap = cue.assetId?.let(assets::image) ?: return null
        val t = stage.take()
        stage.clear()
        stage.image = bitmap
        return resetAfter(cue, t)
    }

    private fun video(cue: Cue): (() -> Unit)? {
        val player = cue.assetId?.let(assets::player) ?: return null
        val t = stage.take()
        stage.clear()
        stage.videoPlayer = player
        play(player, cue)
        val stop = Runnable {
            player.pause()
            stage.resetIf(t)
        }
        main.postDelayed(stop, cue.durationMs)
        return {
            main.removeCallbacks(stop)
            stop.run()
        }
    }

    private fun audio(cue: Cue): (() -> Unit)? {
        val player = cue.assetId?.let(assets::player) ?: return null
        play(player, cue)
        val stop = Runnable { player.pause() }
        main.postDelayed(stop, cue.durationMs)
        return {
            main.removeCallbacks(stop)
            player.pause()
        }
    }

    /** Mute switch flipped: silence (or restore) every primed sound and video at once. */
    fun setMuted(on: Boolean) = assets.setVolumeAll(if (on) 0f else 1f)

    private fun play(player: Player, cue: Cue) {
        player.volume = if (isMuted()) 0f else (cue.volume ?: 1f)
        player.seekTo(0)
        player.play()
    }

    private fun resetAfter(cue: Cue, t: Long): () -> Unit {
        val reset = Runnable { stage.resetIf(t) }
        main.postDelayed(reset, cue.durationMs)
        return {
            main.removeCallbacks(reset)
            stage.resetIf(t)
        }
    }

    private fun parseHex(hex: String?): Color =
        runCatching { Color(android.graphics.Color.parseColor(hex)) }.getOrDefault(Color.Black)
}

/** Camera LED via CameraManager.setTorchMode - no CAMERA permission required. */
class Torch(context: Context) {
    private val cm = context.getSystemService(Context.CAMERA_SERVICE) as CameraManager
    private val cameraId: String? = runCatching {
        cm.cameraIdList.firstOrNull { id ->
            val c = cm.getCameraCharacteristics(id)
            c.get(CameraCharacteristics.FLASH_INFO_AVAILABLE) == true &&
                c.get(CameraCharacteristics.LENS_FACING) == CameraCharacteristics.LENS_FACING_BACK
        }
    }.getOrNull()

    val available get() = cameraId != null

    fun set(on: Boolean) {
        val id = cameraId ?: return
        runCatching { cm.setTorchMode(id, on) }
    }

    fun off() = set(false)
}
