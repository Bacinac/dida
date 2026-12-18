package biz.boskovic.dida.tv

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.provider.Settings
import android.util.Base64
import android.util.Log
import org.json.JSONObject

/**
 * One order from DIDA, sent by its androidtv adapter as an ordered broadcast over
 * ADB: a notification card, or the corner player. The result code is the
 * adapter's only evidence of what happened, so every outcome sets one; 0 is what
 * `am broadcast` reports when nothing received it.
 */
class NotifyReceiver : BroadcastReceiver() {

    override fun onReceive(context: Context, intent: Intent) {
        val app = context.applicationContext
        if (!Settings.canDrawOverlays(app)) {
            answer(NO_OVERLAY, "overlay permission not granted")
            return
        }
        val json = try {
            decode(intent.getStringExtra(EXTRA_PAYLOAD))
        } catch (e: Exception) {
            Log.w(TAG, "bad payload", e)
            answer(BAD_PAYLOAD, e.toString())
            return
        }
        when (intent.action) {
            ACTION_CORNER -> corner(app, json)
            else -> notify(app, json)
        }
    }

    private fun notify(app: Context, json: JSONObject) {
        val note = try {
            note(json)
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

    private fun corner(app: Context, json: JSONObject) {
        try {
            when (val op = json.getString("op")) {
                "play" -> Corner.play(app, clip(json))
                "sound" -> Corner.sound(json.getBoolean("on"))
                "close" -> Corner.close(app)
                "status" -> Unit
                else -> throw IllegalArgumentException("unknown op $op")
            }
        } catch (e: IllegalArgumentException) {
            answer(BAD_PAYLOAD, e.toString())
            return
        } catch (e: org.json.JSONException) {
            answer(BAD_PAYLOAD, e.toString())
            return
        } catch (e: RuntimeException) {
            Log.e(TAG, "corner refused", e)
            answer(FAILED, e.toString())
            return
        }
        answer(SHOWN, Corner.status())
    }

    private fun answer(code: Int, data: String) {
        if (isOrderedBroadcast) {
            resultCode = code
            resultData = data
        }
    }

    private fun decode(payload: String?): JSONObject {
        requireNotNull(payload) { "no payload" }
        return JSONObject(String(Base64.decode(payload, Base64.URL_SAFE), Charsets.UTF_8))
    }

    private fun clip(json: JSONObject): Clip {
        val url = json.getString("url")
        require(url.startsWith("http://") || url.startsWith("https://")) { "not a web address" }
        return Clip(
            url = url,
            live = json.getBoolean("live"),
            sound = json.optBoolean("sound", false),
        )
    }

    private fun note(json: JSONObject): Note {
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
        const val ACTION_CORNER = "biz.boskovic.dida.tv.CORNER"
        const val SHOWN = 1
        const val NO_OVERLAY = 2
        const val BAD_PAYLOAD = 3
        const val FAILED = 4
    }
}

data class Note(val title: String, val message: String, val image: String?, val seconds: Int)
