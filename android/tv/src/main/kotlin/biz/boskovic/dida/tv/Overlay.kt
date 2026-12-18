package biz.boskovic.dida.tv

import android.annotation.SuppressLint
import android.content.Context
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Handler
import android.os.Looper
import android.util.Log
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowManager
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.TextView
import java.io.ByteArrayOutputStream
import java.net.HttpURLConnection
import java.net.URL
import kotlin.concurrent.thread

/**
 * The card in the top right corner, over whatever is playing. It takes no focus
 * and no touch, so the remote keeps driving the app underneath. One card at a
 * time: a new notification replaces the one on screen.
 */
// The card is built on the application context and lives as long as the process.
@SuppressLint("StaticFieldLeak")
object Overlay {
    private const val MAX_IMAGE_BYTES = 4 * 1024 * 1024
    private const val KEEPER = "card"
    private val main = Handler(Looper.getMainLooper())
    private var shown: View? = null
    private var generation = 0

    /** Main thread only (a receiver's onReceive is). Throws when the window is refused. */
    fun show(context: Context, note: Note) {
        val wm = context.getSystemService(WindowManager::class.java)
        remove(wm)
        val mine = ++generation

        val picture = ImageView(context).apply {
            adjustViewBounds = true
            scaleType = ImageView.ScaleType.FIT_CENTER
            visibility = View.GONE
        }
        val card = LinearLayout(context).apply {
            orientation = LinearLayout.VERTICAL
            val pad = context.dp(16)
            setPadding(pad, pad, pad, pad)
            background = GradientDrawable().apply {
                setColor(Color.argb(235, 11, 19, 22))
                cornerRadius = context.dp(12).toFloat()
            }
            if (note.title.isNotBlank()) {
                addView(TextView(context).apply {
                    text = note.title
                    setTextColor(Color.WHITE)
                    setTextSize(TypedValue.COMPLEX_UNIT_SP, 16f)
                    typeface = Typeface.DEFAULT_BOLD
                })
            }
            addView(TextView(context).apply {
                text = note.message
                setTextColor(Color.argb(230, 255, 255, 255))
                setTextSize(TypedValue.COMPLEX_UNIT_SP, 14f)
            })
            addView(picture, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply {
                topMargin = context.dp(12)
            })
        }

        val params = WindowManager.LayoutParams(
            context.dp(340), WRAP_CONTENT,
            WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
            WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE,
            PixelFormat.TRANSLUCENT,
        ).apply {
            gravity = Gravity.TOP or Gravity.END
            // Inside the overscan-safe area of a TV.
            x = context.dp(48)
            y = context.dp(27)
        }
        wm.addView(card, params)
        shown = card
        Keeper.hold(context, KEEPER)
        // Released only by the card that is still the current one: a replaced
        // card's hold is the new card's too.
        main.postDelayed({
            if (mine == generation) {
                remove(wm)
                Keeper.release(context, KEEPER)
            }
        }, note.seconds * 1000L)

        note.image?.let { url ->
            thread(name = "dida-tv-picture") {
                val bitmap = fetch(url) ?: return@thread
                main.post {
                    if (mine == generation) {
                        picture.setImageBitmap(bitmap)
                        picture.visibility = View.VISIBLE
                    }
                }
            }
        }
    }

    private fun remove(wm: WindowManager) {
        shown?.let { wm.removeView(it) }
        shown = null
    }

    private fun fetch(url: String): Bitmap? = try {
        val conn = URL(url).openConnection() as HttpURLConnection
        conn.connectTimeout = 5000
        conn.readTimeout = 5000
        try {
            check(conn.responseCode == 200) { "HTTP ${conn.responseCode}" }
            val bytes = conn.inputStream.use { input ->
                val out = ByteArrayOutputStream()
                val chunk = ByteArray(16 * 1024)
                while (true) {
                    val n = input.read(chunk)
                    if (n < 0) break
                    out.write(chunk, 0, n)
                    check(out.size() <= MAX_IMAGE_BYTES) { "picture over $MAX_IMAGE_BYTES bytes" }
                }
                out.toByteArray()
            }
            checkNotNull(BitmapFactory.decodeByteArray(bytes, 0, bytes.size)) { "not a picture" }
        } finally {
            conn.disconnect()
        }
    } catch (e: Exception) {
        Log.w(NotifyReceiver.TAG, "picture not shown", e)
        null
    }

}

internal fun Context.dp(value: Int): Int =
    TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), resources.displayMetrics).toInt()
