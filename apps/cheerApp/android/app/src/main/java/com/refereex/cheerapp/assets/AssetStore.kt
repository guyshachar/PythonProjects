package com.refereex.cheerapp.assets

import android.content.Context
import android.graphics.BitmapFactory
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.media3.common.MediaItem
import androidx.media3.common.Player
import androidx.media3.exoplayer.ExoPlayer
import com.refereex.cheerapp.model.Asset
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.sync.withPermit
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull
import okhttp3.OkHttpClient
import okhttp3.Request
import java.io.File
import java.security.MessageDigest
import kotlin.coroutines.resume

class AssetIntegrityException(message: String) : Exception(message)

/**
 * Downloads every show asset before the CueEngine starts, verifies sha256, decodes images and
 * prepares one ExoPlayer per video/audio asset - so no cue touches the network or a cold decoder
 * at fire time (docs/ARCHITECTURE.md §5, docs/SYNC_DESIGN.md §5). Same contract as
 * web/src/assetStore.js: any asset that fails after retries fails the whole preload.
 */
class AssetStore(
    private val context: Context,
    private val http: OkHttpClient,
    private val resolveUrl: (String) -> String,
) {
    private val images = mutableMapOf<String, ImageBitmap>()
    private val players = mutableMapOf<String, ExoPlayer>()
    private val dir = File(context.cacheDir, "show-assets").apply { mkdirs() }

    fun image(assetId: String): ImageBitmap? = images[assetId]
    fun player(assetId: String): Player? = players[assetId]

    fun setVolumeAll(volume: Float) = players.values.forEach { it.volume = volume }

    /** Downloads, verifies and primes [assets]. Safe to call again as the program changes: an
     * asset id loaded before is replaced (its old player released). */
    suspend fun preload(assets: List<Asset>, onProgress: (done: Int, total: Int) -> Unit = { _, _ -> }) = coroutineScope {
        val total = assets.size
        var done = 0
        val lock = Mutex()
        onProgress(0, total)
        val permits = Semaphore(CONCURRENCY)
        for (asset in assets) {
            launch {
                permits.withPermit {
                    val file = withRetry { download(asset) }
                    prime(asset, file)
                }
                lock.withLock { onProgress(++done, total) }
            }
        }
    }

    /** Main thread: players must be released on their own looper. */
    fun release() {
        players.values.forEach { it.release() }
        players.clear()
        images.clear()
    }

    private suspend fun <T> withRetry(block: suspend () -> T): T {
        var last: Throwable? = null
        repeat(RETRY_ATTEMPTS) { attempt ->
            try {
                return block()
            } catch (e: Exception) {
                last = e
                if (attempt < RETRY_ATTEMPTS - 1) delay(RETRY_BACKOFF_MS * (attempt + 1))
            }
        }
        throw last!!
    }

    private suspend fun download(asset: Asset): File = withContext(Dispatchers.IO) {
        val url = resolveUrl(asset.url)
        val bytes = http.newCall(Request.Builder().url(url).build()).execute().use { res ->
            if (!res.isSuccessful) error("asset ${asset.assetId}: HTTP ${res.code} fetching $url")
            res.body.bytes()
        }
        asset.sha256?.let { expected ->
            val actual = MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { "%02x".format(it) }
            if (actual != expected.lowercase()) throw AssetIntegrityException("asset ${asset.assetId}: sha256 mismatch (got $actual)")
        }
        File(dir, asset.assetId.replace(Regex("[^A-Za-z0-9._-]"), "_")).apply { writeBytes(bytes) }
    }

    private suspend fun prime(asset: Asset, file: File) {
        when (asset.type) {
            "image" -> {
                val bmp = withContext(Dispatchers.IO) { BitmapFactory.decodeFile(file.path) }
                    ?: error("asset ${asset.assetId}: not a decodable image")
                withContext(Dispatchers.Main) { images[asset.assetId] = bmp.asImageBitmap() }
            }
            "video", "audio" -> withContext(Dispatchers.Main) {
                val player = ExoPlayer.Builder(context).build().apply {
                    setMediaItem(MediaItem.fromUri(android.net.Uri.fromFile(file)))
                    playWhenReady = false
                    prepare()
                }
                players.put(asset.assetId, player)?.release()
                // Pre-roll: wait until decoded and ready (or give up waiting after a bound, same
                // as the web's PRIME_TIMEOUT_MS) so play() at fire time has no startup stall.
                withTimeoutOrNull(PRIME_TIMEOUT_MS) { awaitReady(player) }
            }
        }
    }

    private suspend fun awaitReady(player: ExoPlayer) = suspendCancellableCoroutine { cont ->
        if (player.playbackState == Player.STATE_READY) {
            cont.resume(Unit)
            return@suspendCancellableCoroutine
        }
        val listener = object : Player.Listener {
            override fun onPlaybackStateChanged(state: Int) {
                if (state == Player.STATE_READY && cont.isActive) {
                    player.removeListener(this)
                    cont.resume(Unit)
                }
            }
        }
        player.addListener(listener)
        cont.invokeOnCancellation { player.removeListener(listener) }
    }

    private companion object {
        const val RETRY_ATTEMPTS = 3
        const val RETRY_BACKOFF_MS = 500L
        const val CONCURRENCY = 4
        const val PRIME_TIMEOUT_MS = 8000L
    }
}
