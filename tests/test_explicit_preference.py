import sync


class _Resp:
    status_code = 200

    def __init__(self, results):
        self._results = results

    def json(self):
        return {"results": self._results}


def _item(album, duration, explicit):
    return {
        "song": "goosebumps",
        "primary_artists": "Travis Scott",
        "singers": "Travis Scott",
        "album": album,
        "duration": duration,
        "year": "2016",
        "320kbps": "true",
        "explicit_content": explicit,
    }


def test_explicit_flag_values():
    assert sync._is_explicit_result({"explicit_content": 1})
    assert sync._is_explicit_result({"explicit_content": "1"})
    assert sync._is_explicit_result({"explicit_content": True})
    assert not sync._is_explicit_result({"explicit_content": 0})
    assert not sync._is_explicit_result({"explicit_content": "0"})
    assert not sync._is_explicit_result({})


def test_explicit_wins_over_clean(monkeypatch):
    clean = _item("Birds In The Trap Sing McKnight", "243", 0)
    explicit = _item("Birds In The Trap Sing McKnight", "245", 1)
    monkeypatch.setattr(sync.requests, "get", lambda *a, **k: _Resp([clean, explicit]))
    monkeypatch.setattr(sync, "PREFER_EXPLICIT", True)

    pick = sync.search_jiosaavn(
        "goosebumps Travis Scott",
        expected_artist="Travis Scott",
        expected_title="goosebumps",
        expected_duration=243,
    )
    assert pick is not None
    assert str(pick.get("explicit_content")) == "1"


def test_clean_used_when_preference_disabled(monkeypatch):
    clean = _item("Birds In The Trap Sing McKnight", "243", 0)
    explicit = _item("Birds In The Trap Sing McKnight", "245", 1)
    monkeypatch.setattr(sync.requests, "get", lambda *a, **k: _Resp([clean, explicit]))
    monkeypatch.setattr(sync, "PREFER_EXPLICIT", False)

    pick = sync.search_jiosaavn(
        "goosebumps Travis Scott",
        expected_artist="Travis Scott",
        expected_title="goosebumps",
        expected_duration=243,
    )
    assert pick is not None
    assert str(pick.get("explicit_content")) == "0"


def test_clean_fallback_when_no_explicit_exists(monkeypatch):
    clean = _item("Birds In The Trap Sing McKnight", "243", 0)
    monkeypatch.setattr(sync.requests, "get", lambda *a, **k: _Resp([clean]))
    monkeypatch.setattr(sync, "PREFER_EXPLICIT", True)

    pick = sync.search_jiosaavn(
        "goosebumps Travis Scott",
        expected_artist="Travis Scott",
        expected_title="goosebumps",
        expected_duration=243,
    )
    assert pick is not None
    assert str(pick.get("explicit_content")) == "0"
