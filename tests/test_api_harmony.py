"""Integration test — the Harmony custom-button webhook (dida_api.harmony) end
to end against a real Postgres: the shared `harmony_hook_token` (X-Harmony-Token,
compared with secrets.compare_digest), a button press announcing one `button`
entity grouped under the hub and publishing a momentary event, the non-press
phase carried in the value, and the auth-reject paths (missing / wrong token).

Like the OwnTracks receiver this endpoint bypasses the login/JWT stack — it is
driven straight off the shared token — so only app.state.pool/.bus need wiring.
Runs in the api image; the runner supplies the ephemeral Postgres (tests/run.sh).
"""
import dida_api.app as appmod
import dida_api.harmony as harmony
from dida_core import apply_migrations, ensure_app_setting, jsonb_init, pg_pool, slug
from httpx import ASGITransport, AsyncClient


class StubBus:
    """Records publish_entity / publish_state so the test can assert what a press
    announced and emitted without a real NATS/engine round trip."""

    def __init__(self):
        self.entities = []
        self.states = []
        self.nc = self

    async def flush(self):
        pass

    async def publish_entity(self, info):
        self.entities.append(info)

    async def publish_state(self, update):
        self.states.append(update)


async def _cleanup(pool):
    await pool.execute("DELETE FROM app_settings WHERE key = 'harmony_hook_token'")


async def test_harmony_custom_button_webhook():
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await _cleanup(pool)
    token = "zzhm-test-token-0123456789abcdef"
    await ensure_app_setting(pool, "harmony_hook_token", token)
    harmony._announced.clear()  # module-global; keep the "announced once" assertion deterministic

    bus = StubBus()
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "harmony-test-secret-0123456789abcdef"
    appmod.app.state.bus = bus

    eid = f"harmony:hub_{slug('BigScreen')}"
    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as c:
        # no token header -> 401, nothing published
        r = await c.post("/harmony/button", json={"button": "BigScreen"})
        assert r.status_code == 401, "a missing token is rejected"
        assert bus.states == [] and bus.entities == [], "a rejected press never reaches the bus"

        # wrong token -> 401
        r = await c.post("/harmony/button", json={"button": "BigScreen"},
                         headers={"X-Harmony-Token": "wrong"})
        assert r.status_code == 401, "a bad token is rejected"
        assert bus.states == [], "nothing published on a bad token"

        # valid token -> accepted, entity announced, button event emitted
        r = await c.post("/harmony/button", json={"button": "BigScreen"},
                         headers={"X-Harmony-Token": token})
        assert r.status_code == 200, "a valid press is accepted"
        assert r.json()["entity_id"] == eid

        ents = [e for e in bus.entities if e.entity_id == eid]
        assert len(ents) == 1, "the custom button is announced once"
        assert ents[0].capabilities == ["button"], "it is a BUTTON event source"
        assert ents[0].device == "harmony:hub", "grouped under the hub device card"
        assert ents[0].device_name == "Harmony Hub", "falls back before the adapter's first announce"

        assert len(bus.states) == 1
        assert (bus.states[0].entity_id, bus.states[0].capability, bus.states[0].value) == (
            eid, "button", "BigScreen"
        ), "press fires the key name as a momentary event"

        # a second press fires again but does NOT re-announce the entity
        r = await c.post("/harmony/button", json={"button": "BigScreen"},
                         headers={"X-Harmony-Token": token})
        assert r.status_code == 200
        assert len([e for e in bus.entities if e.entity_id == eid]) == 1, "no re-announce within a process"
        assert len(bus.states) == 2, "every press is an event — never deduped"

        # a non-press phase is carried in the value
        r = await c.post("/harmony/button", json={"button": "BigScreen", "action": "hold"},
                         headers={"X-Harmony-Token": token})
        assert r.status_code == 200
        assert bus.states[-1].value == "BigScreen:hold", "the phase is suffixed onto the value"

    await _cleanup(pool)
    await pool.close()
