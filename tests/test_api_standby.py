"""Integration test — the standby setting (dida_api.standby routes) against a real
Postgres: any signed-in user reads the mode, only an admin chooses which adapters
stand aside, and an adapter the house does not know is refused.

Runs in the api image; the runner supplies the ephemeral Postgres (tests/run.sh).
"""
import dida_api.app as appmod
from dida_core import apply_migrations, jsonb_init, pg_pool
from home_core.auth import hash_password
from httpx import ASGITransport, AsyncClient


async def test_the_standby_setting_is_read_by_all_and_written_by_admins(enter_standby):
    pool = await pg_pool(min_size=1, max_size=4, init=jsonb_init)
    await apply_migrations(pool, "db/migrations")
    await pool.execute("DELETE FROM app_settings WHERE key = 'standby_offline'")
    await pool.execute("DELETE FROM users WHERE username IN ('sbadmin', 'sbuser')")
    for name, role, pw in (("sbadmin", "admin", "adminpw12"), ("sbuser", "user", "userpw12")):
        await pool.execute("INSERT INTO users (username, password_hash, role) VALUES ($1, $2, $3)",
                           name, await hash_password(pw), role)
    appmod.app.state.pool = pool
    appmod.app.state.secret_key = "standby-test-secret-0123456789abcdef"

    async with AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as admin, \
            AsyncClient(transport=ASGITransport(app=appmod.app), base_url="http://itest") as user:
        assert (await admin.post("/auth/login", json={"username": "sbadmin", "password": "adminpw12"})).status_code == 200
        assert (await user.post("/auth/login", json={"username": "sbuser", "password": "userpw12"})).status_code == 200

        r = await user.get("/standby")
        assert r.status_code == 200
        seen = r.json()
        assert (seen["active"], seen["settled"], seen["offline"]) == (False, False, [])
        assert {"opus", "baba", "unifi"} <= set(seen["adapters"])

        assert (await user.put("/standby", json={"offline": ["opus"]})).status_code == 403
        assert (await admin.put("/standby", json={"offline": ["opus", "nosuch"]})).status_code == 400
        assert await pool.fetchval("SELECT value FROM app_settings WHERE key = 'standby_offline'") is None

        assert (await admin.put("/standby", json={"offline": ["unifi", "opus", "baba"]})).status_code == 204
        assert (await user.get("/standby")).json()["offline"] == ["baba", "opus", "unifi"]

        enter_standby(settled=True)
        seen = (await user.get("/standby")).json()
        assert (seen["active"], seen["settled"]) == (True, True)

    await pool.execute("DELETE FROM app_settings WHERE key = 'standby_offline'")
    await pool.execute("DELETE FROM users WHERE username IN ('sbadmin', 'sbuser')")
    await pool.close()
