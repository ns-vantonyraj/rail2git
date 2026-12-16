"""Talk to TestRail's API v2 directly.

``capture`` was built around a JSON file because the first captures came from a
throwaway script. This module removes the middleman: it pages through
``get_cases`` / ``get_sections`` at a rate TestRail tolerates, backs off when
asked to, and hands raw dicts to the same normaliser the file path uses — so a
live capture and a replayed file produce the same snapshot.

Two deliberate properties:

* **The token never leaves the process.** Errors name the environment
  variables, never their values; request headers never appear in messages; and
  ``Credentials`` masks itself in ``repr`` so a traceback cannot leak it.
* **Throttling is not optional.** TestRail starts answering 429 somewhere above
  180 requests a minute, and a suite of a few thousand cases is a dozen or so
  pages, so the limiter rarely bites — but a suite with a thousand sections
  would.
"""

from __future__ import annotations

import base64
import json
import os
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PAGE_SIZE = 250  # TestRail's maximum page for get_cases; get_sections accepts it too
DEFAULT_RPM = 180
MAX_RETRIES = 5
MAX_PAGES = 10_000
DEFAULT_CREDENTIALS = Path("~/.rail2git/testrail.json")


class TestRailError(RuntimeError):
    """A TestRail request or credential problem the operator can act on."""


@dataclass(frozen=True)
class Credentials:
    url: str
    email: str
    token: str

    def __repr__(self) -> str:  # a token must never reach a log or a traceback
        return f"Credentials(url={self.url!r}, email={self.email!r}, token='***')"


def load_credentials(
    *, env: Mapping[str, str] | None = None, path: str | Path | None = None
) -> Credentials:
    """Resolve credentials: environment first, then a JSON file.

    Environment wins so CI can override a developer's checked-out file without
    editing it. The file is ``~/.rail2git/testrail.json`` (``url``, ``email``,
    ``token``) unless ``RAIL2GIT_CREDENTIALS`` or ``path`` names another.
    """
    env = os.environ if env is None else env
    file_path = Path(
        path or env.get("RAIL2GIT_CREDENTIALS") or DEFAULT_CREDENTIALS
    ).expanduser()

    from_file: dict[str, Any] = {}
    if file_path.is_file():
        try:
            from_file = json.loads(file_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise TestRailError(f"{file_path}: not valid JSON ({exc.msg})") from None
        if not isinstance(from_file, dict):
            raise TestRailError(f"{file_path}: expected a JSON object")

    url = env.get("TESTRAIL_URL") or str(from_file.get("url") or "")
    email = env.get("TESTRAIL_EMAIL") or str(from_file.get("email") or "")
    token = env.get("TESTRAIL_API_KEY") or str(from_file.get("token") or "")

    missing = [
        name
        for name, value in (("url", url), ("email", email), ("token", token))
        if not value.strip()
    ]
    if missing:
        raise TestRailError(
            "TestRail credentials are missing "
            f"({', '.join(missing)}). Set TESTRAIL_URL / TESTRAIL_EMAIL / "
            "TESTRAIL_API_KEY, or write {url, email, token} to "
            f"{file_path}."
        )
    return Credentials(url=url.rstrip("/"), email=email, token=token)


class RateLimiter:
    """Sliding-window limiter: at most ``calls`` requests per ``window`` seconds."""

    def __init__(
        self,
        calls: int = DEFAULT_RPM,
        window: float = 60.0,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if calls < 1:
            raise ValueError(f"calls must be at least 1, not {calls}")
        self.calls = calls
        self.window = window
        self._clock = clock
        self._sleep = sleep
        self._sent: deque[float] = deque()

    def acquire(self) -> None:
        while True:
            now = self._clock()
            while self._sent and now - self._sent[0] >= self.window:
                self._sent.popleft()
            if len(self._sent) < self.calls:
                self._sent.append(now)
                return
            self._sleep(self._sent[0] + self.window - now)


# A transport takes a prepared request and returns (status, headers, body).
Transport = Callable[[Request], tuple[int, Mapping[str, str], bytes]]


def urllib_transport(request: Request) -> tuple[int, Mapping[str, str], bytes]:
    """The default transport. HTTP errors are returned, not raised, so the
    client can decide whether to retry or explain."""
    try:
        with urlopen(request, timeout=60) as response:  # noqa: S310 - fixed https base
            return int(response.status), dict(response.headers), response.read()
    except HTTPError as exc:
        return int(exc.code), dict(exc.headers or {}), exc.read() or b""


def _retry_after(headers: Mapping[str, str]) -> float | None:
    raw = headers.get("Retry-After") or headers.get("retry-after")
    try:
        return max(0.0, float(raw)) if raw is not None else None
    except ValueError:
        return None


class TestRailClient:
    """Minimal, polite API v2 client — pagination, throttling and backoff."""

    def __init__(
        self,
        credentials: Credentials,
        *,
        transport: Transport | None = None,
        limiter: RateLimiter | None = None,
        sleep: Callable[[float], None] = time.sleep,
        retries: int = MAX_RETRIES,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self.credentials = credentials
        self.transport = transport or urllib_transport
        self.limiter = limiter or RateLimiter()
        self.sleep = sleep
        self.retries = retries
        self.page_size = page_size

    # -- transport ---------------------------------------------------------

    def _request(self, path: str) -> Any:
        url = f"{self.credentials.url}/index.php?/api/v2/{path}"
        token = base64.b64encode(
            f"{self.credentials.email}:{self.credentials.token}".encode()
        ).decode()
        delay = 1.0
        for attempt in range(self.retries + 1):
            self.limiter.acquire()
            request = Request(
                url,
                headers={
                    "Authorization": f"Basic {token}",
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                },
                method="GET",
            )
            try:
                status, headers, body = self.transport(request)
            except URLError as exc:
                raise TestRailError(
                    f"could not reach {self.credentials.url} "
                    f"({exc.reason}) — check TESTRAIL_URL and your network"
                ) from None

            if status == 429 or 500 <= status < 600:
                if attempt >= self.retries:
                    raise TestRailError(
                        f"TestRail kept returning {status} for {path} "
                        f"after {self.retries} retries"
                    )
                # 429 asks us to slow down; a 5xx is usually transient.
                wait = _retry_after(headers) if status == 429 else None
                self.sleep(wait if wait is not None else delay)
                delay = min(delay * 2, 60.0)
                continue

            if status in (401, 403):
                raise TestRailError(
                    f"TestRail rejected the credentials ({status}). Check "
                    "TESTRAIL_EMAIL and TESTRAIL_API_KEY — the token itself is "
                    "never printed; enabling API access in TestRail is a "
                    "per-user setting."
                )
            if status == 404:
                raise TestRailError(
                    f"TestRail says {path} does not exist (404) — check the "
                    "project and suite ids"
                )
            if status >= 400:
                raise TestRailError(f"TestRail returned {status} for {path}")

            try:
                return json.loads(body)
            except json.JSONDecodeError:
                raise TestRailError(
                    f"{path}: TestRail returned something that is not JSON "
                    "(a login page usually means the URL is wrong)"
                ) from None

        raise TestRailError(f"gave up on {path}")  # pragma: no cover - loop always returns

    def _paginated(self, path: str, key: str) -> list[dict]:
        rows: list[dict] = []
        offset = 0
        for _ in range(MAX_PAGES):
            page = self._request(f"{path}&limit={self.page_size}&offset={offset}")
            if isinstance(page, list):
                chunk = page
            elif isinstance(page, dict) and isinstance(page.get(key), list):
                chunk = page[key]
            else:
                raise TestRailError(f"{path}: expected a list of {key!r}")
            rows.extend(chunk)
            if len(chunk) < self.page_size:
                return rows
            offset += self.page_size
        raise TestRailError(
            f"{path}: stopped after {MAX_PAGES} pages — is the suite really that large?"
        )

    # -- API ---------------------------------------------------------------

    def get_cases(
        self, project_id: int, suite_id: int, *, section_id: int | None = None
    ) -> list[dict]:
        """Every case in a suite (or one section), following pagination."""
        endpoint = f"get_cases/{int(project_id)}&suite_id={int(suite_id)}"
        if section_id is not None:
            endpoint += f"&section_id={int(section_id)}"
        return self._paginated(endpoint, "cases")

    def get_sections(self, project_id: int, suite_id: int) -> list[dict]:
        """Every section in a suite, following pagination."""
        return self._paginated(
            f"get_sections/{int(project_id)}&suite_id={int(suite_id)}", "sections"
        )


def fetch_suite(
    project_id: int,
    suite_id: int,
    *,
    credentials: Credentials | None = None,
    client: TestRailClient | None = None,
    rpm: int = DEFAULT_RPM,
) -> tuple[list[dict], list[dict]]:
    """Cases and sections for one suite, ready for ``capture.build``."""
    client = client or TestRailClient(
        credentials or load_credentials(), limiter=RateLimiter(calls=rpm)
    )
    return client.get_cases(project_id, suite_id), client.get_sections(project_id, suite_id)
