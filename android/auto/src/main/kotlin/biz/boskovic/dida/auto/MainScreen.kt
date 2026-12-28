package biz.boskovic.dida.auto

import android.content.Intent
import androidx.car.app.CarContext
import androidx.car.app.CarToast
import androidx.car.app.Screen
import androidx.car.app.constraints.ConstraintManager
import androidx.car.app.model.Action
import androidx.car.app.model.CarIcon
import androidx.car.app.model.GridItem
import androidx.car.app.model.GridTemplate
import androidx.car.app.model.Header
import androidx.car.app.model.ItemList
import androidx.car.app.model.MessageTemplate
import androidx.car.app.model.Template
import androidx.core.graphics.drawable.IconCompat
import androidx.core.net.toUri
import androidx.lifecycle.lifecycleScope
import biz.boskovic.dida.shared.Prefs
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.launch

class MainScreen(carContext: CarContext) : Screen(carContext) {
    private var gate: Boolean? = null
    private var zones: List<Zone>? = null
    private var loaded = false
    private var opening = false

    init {
        if (Prefs.configured(carContext)) {
            lifecycleScope.launch {
                gate = load { DidaClient.carGateConfigured(carContext) }
                if (gate == null) toast(R.string.car_error)
                invalidate()
            }
            lifecycleScope.launch {
                Destinations.changes.collect {
                    zones = load { Destinations.selected(carContext, DidaClient.zones(carContext)) }
                    loaded = true
                    invalidate()
                }
            }
        }
    }

    private suspend fun <T> load(fetch: suspend () -> T): T? = try {
        fetch()
    } catch (e: CancellationException) {
        throw e
    } catch (e: Exception) {
        null
    }

    private fun openGate() {
        if (opening || gate != true) return
        opening = true
        invalidate()
        lifecycleScope.launch {
            try {
                DidaClient.openCarGate(carContext)
                toast(R.string.car_gate_opened)
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                toast(R.string.car_command_failed)
            } finally {
                opening = false
                invalidate()
            }
        }
    }

    private fun toast(id: Int) =
        CarToast.makeText(carContext, carContext.getString(id), CarToast.LENGTH_SHORT).show()

    override fun onGetTemplate(): Template {
        if (!Prefs.configured(carContext)) {
            return MessageTemplate.Builder(carContext.getString(R.string.car_not_configured))
                .setTitle(carContext.getString(R.string.app_name))
                .setIcon(CarIcon.APP_ICON)
                .build()
        }
        val header = Header.Builder()
            .setTitle(carContext.getString(R.string.app_name))
            .setStartHeaderAction(Action.APP_ICON)
        if (gate == true) {
            header.addEndHeaderAction(
                Action.Builder()
                    .setTitle(carContext.getString(R.string.car_open_gate))
                    .setEnabled(!opening)
                    .setOnClickListener {
                        if (!opening && screenManager.top === this) {
                            screenManager.pushForResult(ConfirmGateScreen(carContext)) { result ->
                                if (result == true) openGate()
                            }
                        }
                    }
                    .build()
            )
        }
        if (!loaded) return GridTemplate.Builder().setHeader(header.build()).setLoading(true).build()
        val destinations = zones
        if (destinations.isNullOrEmpty()) {
            val message = when {
                destinations == null -> R.string.car_error
                Destinations.filtered(carContext) -> R.string.car_selection_empty
                else -> R.string.car_nav_empty
            }
            return MessageTemplate.Builder(carContext.getString(message))
                .setHeader(header.build())
                .setIcon(if (destinations == null) CarIcon.ERROR else CarIcon.APP_ICON)
                .build()
        }
        return destinationsGrid(header.build(), destinations)
    }
}

private class ConfirmGateScreen(context: CarContext) : Screen(context) {
    private fun choice(label: Int, confirmed: Boolean): Action =
        Action.Builder()
            .setTitle(carContext.getString(label))
            .setOnClickListener {
                if (screenManager.top === this) {
                    setResult(confirmed)
                    screenManager.pop()
                }
            }
            .build()

    override fun onGetTemplate(): Template =
        MessageTemplate.Builder(carContext.getString(R.string.car_confirm_gate))
            .setHeader(Header.Builder().setStartHeaderAction(Action.BACK).build())
            .addAction(choice(R.string.car_cancel, false))
            .addAction(choice(R.string.car_open, true))
            .build()
}

private class MoreDestinations(context: CarContext, private val zones: List<Zone>) : Screen(context) {
    override fun onGetTemplate(): Template = destinationsGrid(
        Header.Builder()
            .setTitle(carContext.getString(R.string.car_nav))
            .setStartHeaderAction(Action.BACK)
            .build(),
        zones
    )
}

private fun Screen.destinationsGrid(header: Header, zones: List<Zone>): Template {
    val limit = if (carContext.carAppApiLevel >= 2) {
        carContext.getCarService(ConstraintManager::class.java)
            .getContentLimit(ConstraintManager.CONTENT_LIMIT_TYPE_GRID)
    } else {
        6
    }
    val list = ItemList.Builder()
    fun item(title: String, icon: Int, onClick: () -> Unit) {
        list.addItem(
            GridItem.Builder()
                .setTitle(title)
                .setImage(CarIcon.Builder(IconCompat.createWithResource(carContext, icon)).build())
                .setOnClickListener { onClick() }
                .build()
        )
    }
    val count = if (zones.size > limit) (limit - 1).coerceAtLeast(1) else zones.size
    zones.take(count).forEach { zone ->
        item(zone.name, if (zone.isHome) R.drawable.ic_home else R.drawable.ic_pin) {
            try {
                carContext.startCarApp(
                    Intent(CarContext.ACTION_NAVIGATE, "geo:${zone.lat},${zone.lon}".toUri())
                )
            } catch (e: Exception) {
                CarToast.makeText(
                    carContext, carContext.getString(R.string.car_command_failed), CarToast.LENGTH_SHORT
                ).show()
            }
        }
    }
    if (count < zones.size) {
        item(carContext.getString(R.string.car_more), R.drawable.ic_more) {
            screenManager.push(MoreDestinations(carContext, zones.drop(count)))
        }
    }
    return GridTemplate.Builder().setHeader(header).setSingleList(list.build()).build()
}
