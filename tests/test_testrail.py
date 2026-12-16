"""The live TestRail path: pagination, throttling, backoff, and secrets.

Every test runs against a fake transport — no network, no credentials — so the
suite stays runnable in CI and on a laptop with no TestRail access.
"""

import json
from collections import deque
from urllib.error import URLError

import pytest

from rail2git.cli import main
from rail2git.testrail import Credentials, RateLimiter, load_credentials
from rail2git.testrail import TestRailClient as RailClient
from rail2git.testrail import TestRailError as RailError

CREDS = Credentials(url="https://example.testrail.net", email="qa@example.com", token="s3cret")


def transport_for(pages, *, log=None, headers=None):
    """A transport that answers from a list of (status, body) in order.

    Pages are keyed by the ``offset`` in the request URL when the page is a
    mapping of offset -> payload; otherwise they are served in order.
    """
    log = log if log is not None else []
    queue = deque(pages) if not isinstance(pages, dict) else None

    def transport(request):
        log.append(request.full_url)
        if isinstance(pages, dict):
            offset = int(request.full_url.split("offset=")[-1].split("&")[0])
            entry = pages[offset]
        else:
            # Repeating one body is how "the server keeps saying 429" is written;
            # running out is a bug in the test, not a state to report.
            entry = queue.popleft() if len(queue) > 1 else queue[0]
        status, body = entry
        hdrs = headers or {}
        if callable(hdrs):
            hdrs = hdrs()
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        return status, hdrs, raw

    return transport


def client(pages, *, page_size=2, sleeps=None, retries=5, headers=None):
    log = []
    slept = sleeps if sleeps is not None else []
    return (
        RailClient(
            CREDS,
            transport=transport_for(pages, log=log, headers=headers),
            limiter=RateLimiter(calls=1000),
            sleep=slept.append,
            retries=retries,
            page_size=page_size,
        ),
        log,
        slept,
    )


def case(number):
    return {
        "id": number,
        "section_id": 1,
        "title": f"Case {number}",
        "custom_automatable": 1,
        "custom_automated": 1,
        "custom_automation_type": 1,
    }


class TestPagination:
    def test_follows_offsets_until_a_short_page(self):
        pages = {0: (200, [case(1), case(2)]), 2: (200, [case(3), case(4)]), 4: (200, [case(5)])}
        rail, log, _ = client(pages)
        cases = rail.get_cases(17, 929)
        assert [c["id"] for c in cases] == [1, 2, 3, 4, 5]
        assert len(log) == 3
        assert "offset=0" in log[0] and "offset=2" in log[1] and "offset=4" in log[2]

    def test_accepts_the_wrapped_shape(self):
        rail, _, _ = client({0: (200, {"cases": [case(1)]})})
        assert rail.get_cases(17, 929) == [case(1)]

    def test_sections_use_their_own_key(self):
        rail, log, _ = client({0: (200, {"sections": [{"id": 1, "name": "S"}]})})
        sections = rail.get_sections(17, 929)
        assert sections == [{"id": 1, "name": "S"}]
        assert "get_sections/17&suite_id=929" in log[0]

    def test_a_full_last_page_costs_one_extra_empty_request(self):
        # TestRail cannot say "that was the end", so a full page forces a probe.
        pages = {0: (200, [case(1), case(2)]), 2: (200, [])}
        rail, log, _ = client(pages)
        assert [c["id"] for c in rail.get_cases(17, 929)] == [1, 2]
        assert len(log) == 2

    def test_rejects_a_payload_of_the_wrong_shape(self):
        rail, _, _ = client([(200, {"unexpected": []})])
        with pytest.raises(RailError, match="expected a list"):
            rail.get_cases(17, 929)


class TestBackoff:
    def test_429_waits_what_testrail_asks_for(self):
        pages = [(429, {}), (200, [case(1)])]
        rail, log, sleeps = client(pages, page_size=5, headers={"Retry-After": "7"})
        assert rail.get_cases(17, 929) == [case(1)]
        assert sleeps == [7.0]
        assert len(log) == 2

    def test_429_without_retry_after_backs_off_exponentially(self):
        pages = [(429, {}), (429, {}), (200, [case(1)])]
        rail, _, sleeps = client(pages, page_size=5)
        rail.get_cases(17, 929)
        assert sleeps == [1.0, 2.0]

    def test_gives_up_after_the_retry_budget(self):
        pages = [(429, {})]
        rail, _, sleeps = client(pages, page_size=5, retries=2)
        with pytest.raises(RailError, match="kept returning 429"):
            rail.get_cases(17, 929)
        assert len(sleeps) == 2  # three attempts, two waits

    def test_server_error_is_retried(self):
        pages = [(502, {}), (200, [case(1)])]
        rail, _, _ = client(pages, page_size=5)
        assert rail.get_cases(17, 929) == [case(1)]


class TestErrors:
    def test_bad_credentials_never_echo_the_token(self):
        rail, _, _ = client([(401, {})])
        with pytest.raises(RailError) as caught:
            rail.get_cases(17, 929)
        message = str(caught.value)
        assert "TESTRAIL_API_KEY" in message
        assert "s3cret" not in message

    def test_unknown_suite_points_at_the_ids(self):
        rail, _, _ = client([(404, {})])
        with pytest.raises(RailError, match="project and suite ids"):
            rail.get_cases(17, 999)

    def test_login_page_instead_of_json(self):
        rail, _, _ = client([(200, b"<html>sign in</html>")])
        with pytest.raises(RailError, match="not JSON"):
            rail.get_cases(17, 929)

    def test_unreachable_host(self):
        rail = RailClient(
            CREDS,
            transport=lambda request: (_ for _ in ()).throw(URLError("dns failure")),
            limiter=RateLimiter(calls=1000),
        )
        with pytest.raises(RailError, match="could not reach"):
            rail.get_cases(17, 929)


class TestRateLimiter:
    def test_the_third_request_in_a_window_waits_for_the_first_to_age_out(self):
        now = [0.0]
        slept = []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        limiter = RateLimiter(calls=2, window=60.0, clock=lambda: now[0], sleep=sleep)
        limiter.acquire()
        limiter.acquire()
        assert slept == []
        limiter.acquire()
        assert slept == [60.0]


class TestCredentials:
    def test_environment_beats_the_file(self, tmp_path):
        path = tmp_path / "creds.json"
        path.write_text(json.dumps({"url": "https://file.example", "email": "f@x", "token": "ft"}))
        creds = load_credentials(
            env={"TESTRAIL_URL": "https://env.example", "TESTRAIL_EMAIL": "e@x",
                 "TESTRAIL_API_KEY": "et"},
            path=path,
        )
        assert creds.url == "https://env.example"
        assert creds.token == "et"

    def test_file_is_the_fallback(self, tmp_path):
        path = tmp_path / "creds.json"
        path.write_text(json.dumps({"url": "https://file.example/", "email": "f@x", "token": "ft"}))
        creds = load_credentials(env={}, path=path)
        assert creds.url == "https://file.example"  # trailing slash dropped
        assert creds.email == "f@x"

    def test_missing_values_are_named(self, tmp_path):
        with pytest.raises(RailError, match="email, token"):
            load_credentials(env={"TESTRAIL_URL": "https://x"}, path=tmp_path / "absent.json")

    def test_repr_masks_the_token(self):
        assert "s3cret" not in repr(CREDS)
        assert "***" in repr(CREDS)


class TestCaptureCli:
    def test_live_capture_writes_a_snapshot(self, tmp_path, monkeypatch):
        import rail2git.cli as cli

        class FakeClient:
            def __init__(self, credentials, **_):
                self.credentials = credentials

            def get_cases(self, project_id, suite_id):
                return [case(11), case(12)]

            def get_sections(self, project_id, suite_id):
                return [{"id": 1, "name": "Page events"}]

        monkeypatch.setattr(cli, "TestRailClient", FakeClient)
        monkeypatch.setattr(cli, "load_credentials", lambda path=None: CREDS)
        out = tmp_path / "snap.json"

        code = main(["capture", "--project", "17", "--suite", "929", "--out", str(out)])

        assert code == 0
        snapshot = json.loads(out.read_text())
        assert [c["id"] for c in snapshot["cases"]] == [11, 12]
        assert snapshot["source"]["host"] == "https://example.testrail.net"
        assert snapshot["source"]["captured_at"]

    def test_half_the_json_inputs_is_refused(self, tmp_path, capsys):
        out = tmp_path / "snap.json"
        code = main(
            ["capture", "--cases", str(tmp_path / "c.json"), "--project", "17",
             "--suite", "929", "--out", str(out)]
        )
        assert code == 2
        assert "pass both --cases and --sections" in capsys.readouterr().err

    def test_saved_json_still_works(self, tmp_path):
        cases = tmp_path / "c.json"
        sections = tmp_path / "s.json"
        cases.write_text(json.dumps([case(1)]))
        sections.write_text(json.dumps({"sections": [{"id": 1, "name": "S"}]}))
        out = tmp_path / "snap.json"

        code = main(
            ["capture", "--cases", str(cases), "--sections", str(sections),
             "--project", "17", "--suite", "929", "--out", str(out)]
        )
        assert code == 0
        assert json.loads(out.read_text())["source"]["host"] == "https://example.testrail.net"
