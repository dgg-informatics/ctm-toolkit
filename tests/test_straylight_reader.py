"""The straylight PostgREST reader: paging, headers, and errors that never carry the key."""
import io
import json
import urllib.error
import urllib.parse

import pytest

from ctm.patients.sources.straylight import reader as straylight

KEY = "sekret-service-role-key"
BASE = "http://localhost:8000"


class FakeGet:
    """Serves rows in pages, honouring the limit/offset in each URL."""

    def __init__(self, rows):
        self.rows = rows
        self.calls = []

    def __call__(self, url, headers):
        self.calls.append((url, headers))
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
        offset, limit = int(query["offset"][0]), int(query["limit"][0])
        return self.rows[offset:offset + limit]


def _offsets(fake):
    return [int(urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["offset"][0])
            for u, _ in fake.calls]


def test_fetch_rows_pages_until_empty_page():
    fake = FakeGet([{"id": i} for i in range(2500)])
    rows = straylight.fetch_rows("interop_matchminer", "id", base_url=BASE, api_key=KEY,
                                 order="id", page_size=1000, get=fake)
    assert [r["id"] for r in rows] == list(range(2500))
    assert _offsets(fake) == [0, 1000, 2000, 2500]
    for url, _ in fake.calls:
        assert url.startswith(f"{BASE}/rest/v1/interop_matchminer?")
        assert "lab=eq.manual" in url
        assert "order=id" in url


def test_fetch_rows_exact_multiple_of_page():
    fake = FakeGet([{"id": i} for i in range(1000)])
    rows = straylight.fetch_rows("interop_matchminer", "id", base_url=BASE, api_key=KEY,
                                 order="id", page_size=1000, get=fake)
    assert len(rows) == 1000
    assert _offsets(fake) == [0, 1000]


def test_select_keeps_embed_syntax_readable():
    fake = FakeGet([])
    straylight.fetch_rows("report_metadata", straylight.REPORT_SELECT, base_url=BASE,
                          api_key=KEY, order="report_uuid", get=fake)
    assert "report_patient_link(pt_uuid)" in fake.calls[0][0]


def test_headers_carry_key_both_ways():
    fake = FakeGet([])
    straylight.fetch_rows("report_metadata", "report_uuid", base_url=BASE, api_key=KEY,
                          order="report_uuid", get=fake)
    url, headers = fake.calls[0]
    assert headers["apikey"] == KEY
    assert headers["Authorization"] == f"Bearer {KEY}"
    assert KEY not in url


def test_http_error_message_has_no_key(monkeypatch):
    url = f"{BASE}/rest/v1/report_metadata?select=report_uuid&lab=eq.manual"

    def urlopen(request, timeout=None):
        body = io.BytesIO(json.dumps({"message": "JWT invalid"}).encode())
        raise urllib.error.HTTPError(request.full_url, 401, "Unauthorized", {}, body)

    monkeypatch.setattr(straylight.urllib.request, "urlopen", urlopen)
    with pytest.raises(straylight.StraylightError) as exc:
        straylight.http_get(url, {"apikey": KEY, "Authorization": f"Bearer {KEY}"})
    message = str(exc.value)
    assert "401" in message
    assert "JWT invalid" in message
    assert "/rest/v1/report_metadata" in message
    assert KEY not in message
    assert "apikey" not in message


def test_connection_refused_names_url(monkeypatch):
    def urlopen(request, timeout=None):
        raise urllib.error.URLError(ConnectionRefusedError(61, "Connection refused"))

    monkeypatch.setattr(straylight.urllib.request, "urlopen", urlopen)
    with pytest.raises(straylight.StraylightError) as exc:
        straylight.http_get(f"{BASE}/rest/v1/report_metadata?x=1", {"apikey": KEY})
    assert "http://localhost:8000" in str(exc.value)
    assert KEY not in str(exc.value)


def test_missing_env_key_fails_naming_it(monkeypatch, caplog):
    monkeypatch.setenv("STRAYLIGHT_URL", BASE)
    monkeypatch.delenv("STRAYLIGHT_API_KEY", raising=False)
    with pytest.raises(SystemExit):
        straylight.straylight_config()
    assert "STRAYLIGHT_API_KEY" in caplog.text


def test_missing_url_fails_naming_it(monkeypatch, caplog):
    monkeypatch.delenv("STRAYLIGHT_URL", raising=False)
    monkeypatch.setenv("STRAYLIGHT_API_KEY", KEY)
    with pytest.raises(SystemExit):
        straylight.straylight_config()
    assert "STRAYLIGHT_URL" in caplog.text


def test_config_strips_trailing_slash(monkeypatch):
    monkeypatch.setenv("STRAYLIGHT_URL", BASE + "/")
    monkeypatch.setenv("STRAYLIGHT_API_KEY", KEY)
    assert straylight.straylight_config() == (BASE, KEY)


def test_server_cap_below_page_size_still_reads_everything():
    """PGRST_DB_MAX_ROWS is configurable; a 500-row cap must not truncate at 500."""
    class CappedGet(FakeGet):
        def __call__(self, url, headers):
            return super().__call__(url, headers)[:500]

    fake = CappedGet([{"id": i} for i in range(1200)])
    rows = straylight.fetch_rows("interop_matchminer", "id", base_url=BASE, api_key=KEY,
                                 order="id", page_size=1000, get=fake)
    assert [r["id"] for r in rows] == list(range(1200))


def test_safe_url_drops_credentials():
    from ctm.patients.sources.straylight.reader import safe_url

    assert safe_url("postgresql://user:s3cret@localhost:5432/postgres") == \
        "postgresql://localhost:5432/postgres"
    assert safe_url("http://localhost:8000") == "http://localhost:8000"


def test_unreachable_error_never_shows_credentials(monkeypatch):
    def refuse(*_a, **_k):
        raise urllib.error.URLError("refused")

    monkeypatch.setattr(straylight.urllib.request, "urlopen", refuse)
    with pytest.raises(straylight.StraylightError) as exc:
        straylight.http_get("http://user:s3cret@localhost:8000/rest/v1/x", {})
    assert "s3cret" not in str(exc.value)
