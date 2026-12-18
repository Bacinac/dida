package biz.boskovic.dida.tv

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.os.Build
import android.os.IBinder

/**
 * Holds the process in the foreground while a card or the corner player is on
 * screen. An overlay window alone does not: the box reaps the process as a cached
 * one within a second of the receiver returning, and the window goes with it.
 */
class OverlayService : Service() {

    override fun onBind(intent: Intent?): IBinder? = null

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        val manager = getSystemService(NotificationManager::class.java)
        manager.createNotificationChannel(
            NotificationChannel(CHANNEL, getString(R.string.app_name), NotificationManager.IMPORTANCE_MIN)
        )
        val notification = Notification.Builder(this, CHANNEL)
            .setSmallIcon(R.drawable.ic_app)
            .setContentTitle(getString(R.string.app_name))
            .build()
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.UPSIDE_DOWN_CAKE) {
            startForeground(1, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE)
        } else {
            startForeground(1, notification)
        }
        return START_NOT_STICKY
    }

    private companion object {
        const val CHANNEL = "card"
    }
}

/** Who keeps [OverlayService] running; it stops when the last window lets go. Main thread only. */
object Keeper {
    private val holders = mutableSetOf<String>()

    fun hold(context: Context, who: String) {
        if (holders.add(who) && holders.size == 1) {
            context.startForegroundService(Intent(context, OverlayService::class.java))
        }
    }

    fun release(context: Context, who: String) {
        if (holders.remove(who) && holders.isEmpty()) {
            context.stopService(Intent(context, OverlayService::class.java))
        }
    }
}
