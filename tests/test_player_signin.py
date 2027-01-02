"""Account handoff with a disposable HTTPS provider and real signed test responses."""

import asyncio
from urllib.parse import parse_qs, urlsplit

import pytest

from tools.launcher.accounts import Accounts, SessionEnded
from tools.launcher.accounts_fixture import Browser, closed, frame, stack
from tools.launcher.oidc import Provider


async def test_each_explicit_sign_in_requests_fresh_authentication_at_the_provider():
    async with stack(native_pairing=True) as s, Browser(s) as browser:
        invite = s.invite()

        async def check(body, prompt):
            reply = await browser.post("/account/start", body)
            assert reply.status == 200
            url = (await reply.json())["url"]
            assert invite not in url
            query = parse_qs(urlsplit(url).query)
            assert query.get("max_age") == ["0"]
            assert query.get("prompt") == [prompt]
            assert query["code_challenge_method"] == ["S256"] and query["nonce"]

        await check({"invite": invite, "remember": True}, "select_account")
        await check({"remember": False}, "login")
        await browser.sign_in("alice", invite=invite)
        await check({"reauth": True}, "login")
        await check({"choose": True, "account": True}, "select_account")


@pytest.mark.parametrize("age", [None, 86400, 30, -3600])
async def test_missing_or_stale_authentication_cannot_redeem_an_invite_or_resume_a_login(age):
    async with stack() as s, Browser(s) as browser:
        invite = s.invite(["slipstream"], name="Alice")
        s.provider.authentication_age = age
        assert await browser.sign_in("alice", invite=invite) == (302, "/signin?error=provider")
        assert not s.accounts.users() and not browser.cookie()
        assert s.accounts.invites()[0]["state"] == "open"
        s.provider.authentication_age = 0
        assert await browser.sign_in("alice", invite=invite) == (302, "/")
        assert (await browser.post("/account/signout", {})).status == 200
        s.provider.authentication_age = age
        assert await browser.sign_in("alice") == (302, "/signin?error=provider")
        assert not browser.cookie() and (await browser.library())[0] == 401


async def test_an_enrolled_identity_does_not_open_its_library_with_someone_elses_invite():
    async with stack(b"card") as s, Browser(s) as alice, Browser(s) as bob:
        await alice.sign_in("alice", invite=s.invite(["range"], name="Alice"))
        _, _, stream = await alice.launch("range")
        try:
            assert await frame(stream)
            invite = s.invite(["slipstream"], name="Bob")
            assert await bob.sign_in("alice", invite=invite) == (302, "/signin?error=enrolled")
            assert not bob.cookie() and (await bob.library())[0] == 401
            assert await bob.sign_in("bob", invite=invite) == (302, "/")
            assert set((await bob.library())[1]["standby"]) == {"slipstream"}
            assert len(s.accounts.users()) == 2 and await frame(stream)
        finally:
            await stream.close()


@pytest.mark.parametrize("reauth", [False, True])
async def test_a_late_provider_reply_cannot_undo_browser_sign_out(monkeypatch, reauth):
    async with stack() as s, Browser(s) as browser:
        await browser.sign_in("alice", invite=s.invite())
        invite = s.invite()
        entered, release = asyncio.Event(), asyncio.Event()
        finish = Provider.finish

        async def delayed(*args):
            result = await finish(*args)
            entered.set()
            await release.wait()
            return result

        monkeypatch.setattr(Provider, "finish", delayed)
        async with asyncio.timeout(5):
            request = (
                browser.sign_in("alice", reauth=True) if reauth else browser.sign_in("bob", invite=invite)
            )
            callback = asyncio.create_task(request)
            await entered.wait()
            assert (await browser.post("/account/signout", {})).status == 200
            release.set()
            assert await callback == (302, "/signin?error=expired")
        assert (await browser.library())[0] == 401
        assert len(s.accounts.users()) == 1 and s.accounts.check_invite(invite)


async def test_provider_discovery_failure_preserves_invite_and_reports_a_retryable_error():
    async with stack() as s, Browser(s) as browser:
        invite = s.invite()
        s.provider.unavailable = "metadata"
        reply = await browser.post("/account/start", {"invite": invite})
        assert reply.status == 503
        assert (await reply.json()) == {"error": "The sign-in provider is unavailable. Try again later."}
        assert not browser.cookie() and not browser.cookie("__Host-virtax-login")
        assert s.accounts.check_invite(invite)
        s.provider.unavailable = None
        assert await browser.sign_in("alice", invite=invite) == (302, "/")


@pytest.mark.parametrize("endpoint", ["token", "jwks"])
async def test_failed_provider_callback_preserves_invite_and_an_existing_game(endpoint):
    async with stack(b"card") as s, Browser(s) as alice, Browser(s) as bob:
        await bob.sign_in("bob", invite=s.invite(["range"], name="Bob"))
        # Forget the cached provider keys and retain the trusted browser.
        await s.stop()
        await s.start()
        _, _, stream = await bob.launch("range")
        try:
            assert await frame(stream)
            invite = s.invite(["slipstream"], name="Alice")
            s.provider.unavailable = endpoint
            assert await alice.sign_in("alice", invite=invite) == (302, "/signin?error=provider")
            assert not alice.cookie() and not alice.cookie("__Host-virtax-login")
            assert len(s.accounts.users()) == 1 and s.accounts.check_invite(invite)
            assert await frame(stream)
            s.provider.unavailable = None
            assert await alice.sign_in("alice", invite=invite) == (302, "/")
            assert set((await alice.library())[1]["standby"]) == {"slipstream"}
            assert await frame(stream)
        finally:
            await stream.close()


@pytest.mark.parametrize("action", ["invite", "switch", "return", "confirm"])
async def test_browser_session_storage_failure_leaves_invite_and_other_sessions_usable(action):
    async with stack(b"card") as s, Browser(s) as visitor, Browser(s) as bob:
        await bob.sign_in("bob", invite=s.invite(["range"], name="Bob"))
        _, game, peer = await bob.launch("range")
        try:
            assert await frame(peer)
            if action == "return":
                await visitor.sign_in("alice", invite=s.invite(["slipstream"], name="Alice"))
                assert (await visitor.post("/account/signout", {})).status == 200
            if action in ("switch", "confirm"):
                await visitor.sign_in("carol", invite=s.invite(["range"], name="Carol"))
            if action == "switch":
                _, original, session = await visitor.launch("range")
                assert await frame(session)
            invite = s.invite(["slipstream"], name="Alice") if action in ("invite", "switch") else None
            before = s.accounts.users()
            folders = set(s.accounts.players.iterdir())
            operation = "UPDATE OF auth_time" if action == "confirm" else "INSERT"
            with s.accounts.connect() as db:
                db.execute(
                    f"CREATE TRIGGER fail_session BEFORE {operation} ON sessions BEGIN "
                    "SELECT RAISE(ABORT, 'private storage failure'); END"
                )

            async def login():
                if action == "confirm":
                    return await visitor.sign_in("carol", reauth=True)
                return await visitor.sign_in("alice", invite=invite)

            assert await login() == (302, "/signin?error=storage")
            assert not visitor.cookie("__Host-virtax-login")
            assert s.accounts.users() == before
            assert set(s.accounts.players.iterdir()) == folders
            if invite:
                assert s.accounts.check_invite(invite)
            if action in ("switch", "confirm"):
                assert (await (await visitor.refresh()).json())["name"] == "Carol"
            else:
                assert not visitor.cookie()
            if action == "switch":
                assert (await visitor.library())[1]["session"]["sid"] == original["session"]["sid"]
                assert await frame(session)
            assert await frame(peer)
            with s.accounts.connect() as db:
                db.execute("DROP TRIGGER fail_session")
            assert await login() == (302, "/account?confirmed=1" if action == "confirm" else "/")
            current = (await (await visitor.refresh()).json())["name"]
            assert current == ("Carol" if action == "confirm" else "Alice")
            if action == "switch":
                assert await closed(session) == 4401
                assert next(u for u in s.accounts.users() if u["label"] == "Carol")["devices"] == 0
            assert (await bob.library())[1]["session"]["sid"] == game["session"]["sid"]
            assert await frame(peer)
        finally:
            await peer.close()


async def test_failed_database_commit_discards_only_the_new_registration_and_retries_after_restart():
    async with stack() as s, Browser(s) as visitor, Browser(s) as bob:
        await bob.sign_in("bob", invite=s.invite(["range"], name="Bob"))
        assert (await bob.api("shelf", {"favorite": "range", "enabled": True}))[0] == 200
        before = set(s.accounts.players.iterdir())
        invite = s.invite(["slipstream"], name="Alice")
        # This constraint fails at COMMIT, after the new directory and
        # session have been created. It touches only this disposable store.
        with s.accounts.connect() as db:
            db.executescript(
                "CREATE TABLE delayed (id TEXT REFERENCES sessions(id) DEFERRABLE INITIALLY DEFERRED);"
                "CREATE TRIGGER fail_commit AFTER INSERT ON sessions BEGIN "
                "INSERT INTO delayed VALUES ('unassigned'); END;"
            )
        assert await visitor.sign_in("alice", invite=invite) == (302, "/signin?error=storage")
        assert not visitor.cookie() and s.accounts.check_invite(invite)
        assert set(s.accounts.players.iterdir()) == before
        with s.accounts.connect() as db:
            db.executescript("DROP TRIGGER fail_commit; DROP TABLE delayed;")
        await s.stop()
        await s.start()
        assert (await bob.library())[1]["favorites"] == ["range"]
        assert await visitor.sign_in("alice", invite=invite) == (302, "/")
        assert not (await visitor.library())[1]["favorites"]
        assert len(s.accounts.users()) == len(list(s.accounts.players.iterdir())) == 2


def test_switch_rechecks_the_original_browser_inside_the_registration_transaction(tmp_path):
    store = Accounts(tmp_path / "test.db", players=tmp_path / "players")
    carol = store.sign_in("issuer", "C", invite=store.invite(["range"], name="Carol"))
    _, previous = store.start_session(carol, remember=False, auth_time=store.now())
    ticket = store.invite(["slipstream"], name="Alice")
    assert store.end_session(previous.id)
    with pytest.raises(SessionEnded):
        store.browser_sign_in(
            "issuer", "A", invite=ticket, previous=previous, remember=True, auth_time=store.now(), agent=""
        )
    assert store.check_invite(ticket)
    assert [u["id"] for u in store.users()] == [carol.id]
    assert list(store.players.iterdir()) == [store.storage(carol.id)]
