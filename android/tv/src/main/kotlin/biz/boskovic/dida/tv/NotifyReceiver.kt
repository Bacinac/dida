package biz.boskovic.dida.tv

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.util.Base64
import android.util.Log
import org.json.JSONObject

/**
 * One notification from DIDA, sent by its androidtv adapter as an ordered
 * broadcast over ADB. The result code is the adapter's only evidence of what
 * happened, so every outcome sets one; 0 is what `am broadcast` reports when
 * nothing received it.
 */
class NotifyReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        if (!Settings.canDrawOverlays(app)) {
            answer(NO_OVERLAY, "overlay permission not granted")
            return
        }
        val note = try {
            parse(intent.getStringExtra(EXTRA_PAYLOAD))
        } catch (e: Exception) {
            Log.w(TAG, "bad payload", e)
            answer(BAD_PAYLOAD, e.toString())
            return
        }
        try {
            Overlay.show(app, note)
            answer(SHOWN, "shown")
        } catch (e: RuntimeException) {
            Log.e(TAG, "overlay refused", e)
            answer(FAILED, e.toString())
        }
    }

    private fun answer(code: Int, data: String) {
        if (isOrderedBroadcast) {
            resultCode = code
            resultData = data
        }
    }

    private fun parse(payload: String?): Note {
        requireNotNull(payload) { "no payload" }
        val json = JSONObject(String(Base64.decode(payload, Base64.URL_SAFE), Charsets.UTF_8))
        val message = json.getString("message")
        require(message.isNotBlank()) { "empty message" }
        return Note(
            title = json.optString("title"),
            message = message,
            image = json.optString("image").takeIf { it.startsWith("http://") || it.startsWith("https://") },
            seconds = json.optInt("seconds", 10).coerceIn(3, 60),
        )
    }

    companion object {
        const val TAG = "DidaTv"
        const val EXTRA_PAYLOAD = "payload"
        const val SHOWN = 1
        const val NO_OVERLAY = 2
        const val BAD_PAYLOAD = 3
        const val FAILED = 4
    }
}

data class Note(val title: String, val message: String, val image: String?, val seconds: Int)
