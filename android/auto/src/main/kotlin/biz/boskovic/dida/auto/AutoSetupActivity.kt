package biz.boskovic.dida.auto

import android.app.AlertDialog
import android.content.Context
import android.widget.Button
import android.widget.LinearLayout
import android.widget.Toast
import androidx.core.content.edit
import androidx.lifecycle.lifecycleScope
import biz.boskovic.dida.shared.Prefs
import biz.boskovic.dida.shared.SetupActivity
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch
import kotlinx.coroutines.flow.MutableStateFlow

internal object Destinations {
    val changes = MutableStateFlow(0)
    private fun prefs(ctx: Context) = ctx.getSharedPreferences("destinations", Context.MODE_PRIVATE)

    fun filtered(ctx: Context) = prefs(ctx).contains(Prefs.baseUrl(ctx))

    fun selected(ctx: Context, zones: List<Zone>): List<Zone> {
        val ids = prefs(ctx).getString(Prefs.baseUrl(ctx), null) ?: return zones
        val byId = zones.associateBy { it.id }
        return ids.split(',').mapNotNull { byId[it.toLongOrNull()] }
    }

    fun save(ctx: Context, zones: List<Zone>) {
        prefs(ctx).edit { putString(Prefs.baseUrl(ctx), zones.joinToString(",") { it.id.toString() }) }
        changes.value++
    }
}

class AutoSetupActivity : SetupActivity() {
    private val destinations by lazy {
        Button(this).apply {
            setText(R.string.car_destinations)
            setOnClickListener { choose() }
        }
    }

    override fun onConnected() {
        val connect = findViewById<Button>(biz.boskovic.dida.shared.R.id.connect)
        if (destinations.parent == null) {
            (connect.parent as LinearLayout).addView(destinations, 0)
        }
    }

    private fun choose() {
        lifecycleScope.launch {
            destinations.isEnabled = false
            val server = Prefs.baseUrl(this@AutoSetupActivity)
            val zones = try {
                DidaClient.zones(this@AutoSetupActivity)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                Toast.makeText(this@AutoSetupActivity, R.string.car_error, Toast.LENGTH_SHORT).show()
                return@launch
            } finally {
                destinations.isEnabled = true
            }
            if (server != Prefs.baseUrl(this@AutoSetupActivity) || isFinishing) return@launch
            val selection = Destinations.selected(this@AutoSetupActivity, zones).toMutableList()
            AlertDialog.Builder(this@AutoSetupActivity)
                .setTitle(R.string.car_destinations)
                .setMultiChoiceItems(
                    zones.map { it.name }.toTypedArray(),
                    BooleanArray(zones.size) { zones[it] in selection }
                ) { _, index, checked ->
                    if (checked) selection.add(zones[index]) else selection.remove(zones[index])
                }
                .setNegativeButton(R.string.car_cancel, null)
                .setPositiveButton(R.string.car_save) { _, _ ->
                    Destinations.save(this@AutoSetupActivity, selection)
                }
                .show()
        }
    }
}
