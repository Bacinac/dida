package biz.boskovic.dida.tv

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.view.Gravity
import android.view.SurfaceView
import android.view.WindowManager
import android.widget.FrameLayout
import androidx.media3.common.AudioAttributes
import androidx.media3.common.C
import androidx.media3.common.MediaItem
import androidx.media3.common.PlaybackException
import androidx.media3.common.Player
import androidx.media3.common.VideoSize
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.DefaultLoadControl
import androidx.media3.exoplayer.ExoPlayer
import org.json.JSONObject

/**
 * A live camera or a film in a corner, over whatever is playing. A window of
 * its own rather than Android's picture-in-picture: PiP would bring this app to
 * the front and pause the one being watched. It takes no focus and no touch, and
 * never asks for audio focus, so the app underneath keeps its picture, its sound
 * and the remote. One clip at a time: a new one replaces the one in the corner.
 */
// The window is built on the application context and lives as long as the process.
@SuppressLint("StaticFieldLeak")
@androidx.annotation.OptIn(markerClass = [UnstableApi::class])
object Corner {
    private const val KEEPER = "corner"
    private const val BOX_W = 320
    private const val BOX_H = 240

    private val main = Handler(Looper.getMainLooper())
    private var window: FrameLayout? = null
    private var player: ExoPlayer? = null
    private var params: WindowManager.LayoutParams? = null
    private var clip: Clip? = null
    private var state = "idle"
    private var error = ""

    /** Main thread only. Throws when the window is refused. */
    fun play(context: Context, next: Clip) {
        close(context)
        val wm = context.getSystemService(WindowManager::class.java)
        val surface = SurfaceView(context)
        val frame = FrameLayout(context).apply {
            setBackgroundColor(Color.BLACK)
            addView(surface, FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))
        }
        val lp = WindowManager.LayoutParams(
            context.dp(BOX_W), context.dp(BOX_W * 9 / 16),
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
            PixelFormat.OPAQUE,
        ).apply {
            // Bottom right: the notification card takes the top right.
            gravity = Gravity.BOTTOM or Gravity.END
            // Inside the overscan-safe area of a TV.
            x = context.dp(48)
            y = context.dp(27)
        }
        wm.addView(frame, lp)
        window = frame
        params = lp
        clip = next
        state = "buffering"
        error = ""
        Keeper.hold(context, KEEPER)

        val exo = ExoPlayer.Builder(context)
            .setLoadControl(if (next.live) liveLoad() else DefaultLoadControl())
            .build()
        // No audio focus: taking it would pause or duck the app being watched.
        exo.setAudioAttributes(
            AudioAttributes.Builder().setUsage(C.USAGE_MEDIA).setContentType(C.AUDIO_CONTENT_TYPE_MOVIE).build(),
            false,
        )
        exo.volume = if (next.sound) 1f else 0f
        exo.setVideoSurfaceView(surface)
        exo.addListener(object : Player.Listener {
            override fun onPlaybackStateChanged(playbackState: Int) {
                state = when (playbackState) {
                    Player.STATE_BUFFERING -> "buffering"
                    Player.STATE_READY -> "playing"
                    Player.STATE_ENDED -> "ended"
                    else -> state
                }
                if (playbackState == Player.STATE_ENDED) main.post { closeIf(context, exo) }
            }

            override fun onPlayerError(e: PlaybackException) {
                Log.w(NotifyReceiver.TAG, "corner clip failed", e)
                error = "${e.errorCodeName}: ${e.cause?.message ?: e.message}".take(200)
                state = "error"
                main.post { closeIf(context, exo) }
            }

            override fun onVideoSizeChanged(videoSize: VideoSize) {
                fit(context, videoSize)
            }
        })
        exo.setMediaItem(MediaItem.fromUri(next.url))
        exo.playWhenReady = true
        exo.prepare()
        player = exo
    }

    fun sound(on: Boolean) {
        val exo = player ?: return
        exo.volume = if (on) 1f else 0f
        clip = clip?.copy(sound = on)
    }

    fun close(context: Context) = close(context, keepState = false)

    /** A clip that ended or failed takes its own window down, never a newer clip's. */
    private fun closeIf(context: Context, exo: ExoPlayer) {
        if (player === exo) close(context, keepState = true)
    }

    private fun close(context: Context, keepState: Boolean) {
        player?.release()
        player = null
        window?.let { context.getSystemService(WindowManager::class.java).removeView(it) }
        window = null
        params = null
        clip = null
        if (!keepState) {
            state = "idle"
            error = ""
        }
        Keeper.release(context, KEEPER)
    }

    /** What the corner shows now, for the adapter's poll. */
    fun status(): String = JSONObject().apply {
        put("state", state)
        put("error", error)
        clip?.let { put("sound", it.sound) }
    }.toString()

    /** The window takes the clip's shape inside the box, so a doorbell's upright
     *  picture is not letterboxed into a wide one. */
    private fun fit(context: Context, size: VideoSize) {
        val frame = window ?: return
        val lp = params ?: return
        if (size.width <= 0 || size.height <= 0) return
        val aspect = size.width * size.pixelWidthHeightRatio / size.height
        val boxW = context.dp(BOX_W)
        val boxH = context.dp(BOX_H)
        if (boxW / aspect <= boxH) {
            lp.width = boxW
            lp.height = (boxW / aspect).toInt()
        } else {
            lp.height = boxH
            lp.width = (boxH * aspect).toInt()
        }
        context.getSystemService(WindowManager::class.java).updateViewLayout(frame, lp)
    }

    /** A camera is watched as it happens: start on half a second of picture, not
     *  the two and a half a film waits for. */
    private fun liveLoad() = DefaultLoadControl.Builder()
        .setBufferDurationsMs(1_000, 5_000, 500, 500)
        .build()
}

data class Clip(val url: String, val live: Boolean, val sound: Boolean)
