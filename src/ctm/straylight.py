"""Read manual patient results from straylight over its PostgREST API (beta).

straylight (a separate repo) keeps every lab's reports in Postgres behind
Supabase. ``ctm-load-patients --source straylight`` reads two of its tables,
``report_metadata`` and ``interop_matchminer``, for ``lab = 'manual'``.

Two ``.env`` keys:

  STRAYLIGHT_URL      the Supabase gateway, e.g. http://localhost:8000
                      (``/rest/v1/<table>`` is appended here)
  STRAYLIGHT_API_KEY  the **service_role** key. ``report_metadata`` holds names,
                      MRNs and dates of birth; keep this key on the server.

The key travels in two headers (``apikey`` and ``Authorization: Bearer``) and
nowhere else: not in the URL, not in any error message.

PostgREST caps each response (Supabase's default is 1000 rows, and
``PGRST_DB_MAX_ROWS`` can lower it), so every read pages with ``limit``/``offset``
over a stable ``order`` until a page comes back empty. Stopping early would load
part of the cohort and look fine.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable

from ctm.logging_config import fail

PAGE_SIZE = 1000

REPORT_SELECT = (
    "report_uuid,lab_report_id,lab_report_id_field,source_patient_id,company,test_name,"
    "ordering_physician,report_date,ingested_at,mrn,first_name,last_name,dob,gender,"
    "trb_date,entity,oncotree_primary_diagnosis,primary_dx,metastasis_sites,"
    "referring_clinician,report_patient_link(pt_uuid)"
)
FINDING_SELECT = (
    "id,report_uuid,biomarker,variant_category,protein_change,nucleotide_change,"
    "cnv_call,signature_level,wildtype"
)

HttpGet = Callable[[str, dict[str, str]], list[dict]]


class StraylightError(RuntimeError):
    """A failed straylight request. The message is safe to log: it never holds the key."""


def straylight_config() -> tuple[str, str]:
    """``(base_url, api_key)`` from the environment; fails naming whichever is missing."""
    for name in ("STRAYLIGHT_URL", "STRAYLIGHT_API_KEY"):
        if not os.environ.get(name, "").strip():
            fail("set %s in .env to read patients from straylight", name)
    return os.environ["STRAYLIGHT_URL"].strip().rstrip("/"), os.environ["STRAYLIGHT_API_KEY"].strip()


def safe_url(url: str) -> str:
    """The URL without any user:password@, for log lines and error messages."""
    parts = urllib.parse.urlsplit(url)
    host = parts.netloc.rpartition("@")[2]
    return urllib.parse.urlunsplit(parts._replace(netloc=host))


def _origin(url: str) -> str:
    parts = urllib.parse.urlsplit(safe_url(url))
    return f"{parts.scheme}://{parts.netloc}"


def http_get(url: str, headers: dict[str, str], timeout: int = 60) -> list[dict]:
    """GET one PostgREST page and return its JSON array."""
    request = urllib.request.Request(url, headers={**headers, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as exc:
        path = urllib.parse.urlsplit(url).path
        try:
            message = json.loads(exc.read()).get("message") or exc.reason
        except (ValueError, AttributeError):
            message = exc.reason
        raise StraylightError(f"{path} → HTTP {exc.code}: {message}") from None
    except urllib.error.URLError as exc:
        raise StraylightError(f"cannot reach straylight at {_origin(url)}: {exc.reason}") from None


def fetch_rows(table: str, select: str, *, base_url: str, api_key: str, order: str,
               page_size: int = PAGE_SIZE, get: HttpGet = http_get) -> list[dict]:
    """Every ``lab = 'manual'`` row of ``table``, read page by page."""
    headers = {"apikey": api_key, "Authorization": f"Bearer {api_key}"}
    rows: list[dict] = []
    offset = 0
    while True:
        query = urllib.parse.urlencode(
            {"select": select, "lab": "eq.manual", "order": order,
             "limit": page_size, "offset": offset},
            safe="(),.")
        page = get(f"{base_url}/rest/v1/{table}?{query}", headers)
        # Stop only on an empty page: the server's own cap (PGRST_DB_MAX_ROWS) may
        # be below page_size, so a short page doesn't mean the end.
        if not page:
            return rows
        rows.extend(page)
        offset += len(page)


def fetch_manual(*, get: HttpGet = http_get) -> tuple[list[dict], list[dict]]:
    """``(report_rows, finding_rows)`` for every manual report in straylight."""
    base_url, api_key = straylight_config()
    reports = fetch_rows("report_metadata", REPORT_SELECT, base_url=base_url,
                         api_key=api_key, order="report_uuid", get=get)
    findings = fetch_rows("interop_matchminer", FINDING_SELECT, base_url=base_url,
                          api_key=api_key, order="id", get=get)
    return reports, findings
