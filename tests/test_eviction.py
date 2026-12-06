"""Caches that must not grow without limit, and the start-up check on an unknown workspace host."""
from types import SimpleNamespace

import pytest

from portal import auth, data, settings


@pytest.fixture()
def clock(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(auth.time, "time", lambda: now[0])
    monkeypatch.setattr(auth.time, "monotonic", lambda: now[0])  # auth.time is the real module, shared with data
    return now


@pytest.fixture()
def identities(monkeypatch):
    monkeypatch.setattr(auth, "_identities", {})


@pytest.fixture()
def caches(monkeypatch):
    monkeypatch.setattr(data, "_cache", {})
    monkeypatch.setattr(data, "_locks", {})


def sign_in(monkeypatch, token):
    me = SimpleNamespace(id=token, user_name=token, groups=[])
    monkeypatch.setattr(auth, "WorkspaceClient", lambda **kw: SimpleNamespace(current_user=SimpleNamespace(me=lambda: me)))
    return auth.current_user(SimpleNamespace(headers={"x-forwarded-access-token": token}))


def test_identities_stay_bounded_as_time_advances(monkeypatch, clock, identities):
    for i in range(50):
        sign_in(monkeypatch, f"token-{i}")
        clock[0] += auth._IDENTITY_TTL + 1
    assert len(auth._identities) == 1


def test_expired_identity_is_evicted_by_another_users_request(monkeypatch, clock, identities):
    sign_in(monkeypatch, "alice")
    clock[0] += auth._IDENTITY_TTL + 1
    sign_in(monkeypatch, "bob")
    assert [u.email for _, u in auth._identities.values()] == ["bob"]


def test_unexpired_identities_are_kept(monkeypatch, clock, identities):
    sign_in(monkeypatch, "alice")
    sign_in(monkeypatch, "bob")
    assert {u.email for _, u in auth._identities.values()} == {"alice", "bob"}


def test_identity_that_expires_while_waiting_for_the_lock_is_not_served(monkeypatch, clock, identities):
    # Revoked group access must not be served if the entry expires after the
    # pre-lock clock read and before the guard is held.
    me = SimpleNamespace(id="alice", user_name="alice", groups=[SimpleNamespace(display="editors")])
    monkeypatch.setattr(auth, "WorkspaceClient", lambda **kw: SimpleNamespace(current_user=SimpleNamespace(me=lambda: me)))
    req = SimpleNamespace(headers={"x-forwarded-access-token": "alice"})
    assert "editors" in auth.current_user(req).groups
    me.groups = []
    monkeypatch.setattr(
        auth.time,
        "monotonic",
        lambda: clock[0] + (auth._IDENTITY_TTL + 1 if auth._identities_guard.locked() else 0),
    )
    assert auth.current_user(req).groups == frozenset()


def test_concurrent_eviction_of_one_expired_identity_does_not_raise(monkeypatch, clock, identities):
    from concurrent.futures import ThreadPoolExecutor
    sign_in(monkeypatch, "alice")
    clock[0] += auth._IDENTITY_TTL + 1
    req = SimpleNamespace(headers={"x-forwarded-access-token": "alice"})
    with ThreadPoolExecutor(16) as pool:
        for f in [pool.submit(auth.current_user, req) for _ in range(64)]:
            f.result()  # re-raises a KeyError from a double delete


def test_concurrent_inserts_and_evictions_do_not_raise(monkeypatch, clock, identities):
    import sys
    from concurrent.futures import ThreadPoolExecutor

    def workspace(**kw):
        me = SimpleNamespace(id=kw["token"], user_name=kw["token"], groups=[])
        return SimpleNamespace(current_user=SimpleNamespace(me=lambda: me))

    monkeypatch.setattr(auth, "WorkspaceClient", workspace)
    for i in range(2000):  # expired, so every request has plenty to evict
        auth._identities[f"old-{i}"] = (clock[0] - 1, None)
    reqs = [SimpleNamespace(headers={"x-forwarded-access-token": f"new-{i}"}) for i in range(400)]
    switch = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)  # switch threads often so the race is likely
    try:
        with ThreadPoolExecutor(32) as pool:
            for f in [pool.submit(auth.current_user, r) for r in reqs]:
                f.result()  # re-raises "dictionary changed size during iteration"
    finally:
        sys.setswitchinterval(switch)


def test_locks_stay_bounded_as_cache_keys_expire(clock, caches):
    for i in range(50):
        data._cache[f"k{i}"] = (clock[0], clock[0], {})
        data._lock(f"k{i}")
    clock[0] += 3601
    data.prune()
    assert not data._cache and not data._locks


def test_prune_keeps_locks_for_cached_and_in_flight_keys(clock, caches):
    data._cache["cached"] = (clock[0] + 60, clock[0], {})
    cached, busy = data._lock("cached"), data._lock("busy")
    data._lock("idle")
    with busy:  # a first fetch still running has a lock but no cache entry yet
        data.prune()
    assert data._locks == {"cached": cached, "busy": busy}


def test_prune_holds_writers_off_while_it_sweeps(clock, caches):
    """prune() used to iterate a lock-free list(_cache.items()) snapshot. On Python 3.11 a garbage collection can run
    while that list is built (3.12 and later only collect between bytecodes); if it runs Python code, another thread
    gets the GIL, and a fetch() inserting then broke the loop with "dictionary changed size during iteration".
    This forces that switch: a gc callback sleeps, releasing the GIL, while a writer thread inserts through the same
    _store() that fetch() uses."""
    import gc
    import threading
    import time

    for i in range(5000):  # expired, so prune has plenty to drop
        data._cache[f"old-{i}"] = (clock[0] - 7200, clock[0] - 7200, {})
    stop, wrote = threading.Event(), []

    def writer():
        while not stop.is_set():
            data._store(f"new-{len(wrote)}", (clock[0] + 60, clock[0], {}))
            wrote.append(1)

    def let_the_writer_run(phase, info):
        if phase == "start":
            time.sleep(0.0005)

    threshold = gc.get_threshold()
    thread = threading.Thread(target=writer)
    thread.start()
    gc.callbacks.append(let_the_writer_run)
    gc.set_threshold(10)
    try:
        for _ in range(20):
            data.prune()
    finally:
        gc.callbacks.remove(let_the_writer_run)
        gc.set_threshold(*threshold)
        stop.set()
        thread.join()
    assert wrote and not any(k.startswith("old-") for k in data._cache)


def test_held_retries_when_prune_drops_the_lock_before_acquire(monkeypatch, clock, caches):
    real, calls = data._lock, []

    def racing(key):
        lock = real(key)
        calls.append(lock)
        if len(calls) == 1:
            data.prune()  # key is uncached and the lock not yet held, so it is dropped
            real(key)  # a second caller registers a new lock
        return lock

    monkeypatch.setattr(data, "_lock", racing)
    with data._held("k"):
        assert data._locks["k"] is calls[1] and data._locks["k"].locked()
        assert not calls[0].locked()
    assert len(calls) == 2


@pytest.fixture()
def hosts(monkeypatch):
    monkeypatch.delenv("PORTAL_ENV", raising=False)
    monkeypatch.delenv("DATABRICKS_HOST", raising=False)
    for var in ("DATABRICKS_APP_NAME", "DATABRICKS_APP_URL", "DATABRICKS_APP_PORT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setattr(settings, "ENVIRONMENTS", {"dev": {"host": "dev.example.net"}, "prod": {"host": "prod.example.net"}})


def test_unmatched_host_without_portal_env_raises(hosts, monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "https://typo.example.net/")
    with pytest.raises(ValueError, match="typo.example.net"):
        settings.current_env()


def test_no_host_and_no_portal_env_is_prod(hosts, monkeypatch):
    assert settings.current_env() == "prod"
    monkeypatch.setenv("DATABRICKS_HOST", "   ")
    assert settings.current_env() == "prod"


@pytest.mark.parametrize("host", [None, "   "])
def test_deployed_with_blank_host_raises(hosts, monkeypatch, host):
    monkeypatch.setenv("DATABRICKS_APP_NAME", "lakedash")
    if host is not None:
        monkeypatch.setenv("DATABRICKS_HOST", host)
    with pytest.raises(ValueError, match="DATABRICKS_HOST is empty in a deployed app"):
        settings.current_env()


def test_portal_env_wins_when_deployed_with_blank_host(hosts, monkeypatch):
    monkeypatch.setenv("DATABRICKS_APP_NAME", "lakedash")
    monkeypatch.setenv("PORTAL_ENV", "dev")
    assert settings.current_env() == "dev"


def test_portal_env_wins_over_unmatched_host(hosts, monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "typo.example.net")
    monkeypatch.setenv("PORTAL_ENV", "dev")
    assert settings.current_env() == "dev"


def test_matching_host_picks_its_environment(hosts, monkeypatch):
    monkeypatch.setenv("DATABRICKS_HOST", "HTTPS://Dev.Example.net//")
    assert settings.current_env() == "dev"
