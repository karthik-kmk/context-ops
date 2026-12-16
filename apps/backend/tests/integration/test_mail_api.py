from base64 import b64encode, urlsafe_b64encode
from concurrent.futures import ThreadPoolExecutor
from secrets import token_bytes, token_urlsafe
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from test_auth_api import AUTH, ORIGIN, csrf_headers, login, seed_user
from test_database import pytestmark as database_mark
from test_gmail_lifecycle import Provider
from test_gmail_oauth import BASE, CALLBACK

from contextops.bootstrap.api import create_app
from contextops.modules.identity.domain import Role
from contextops.shared.config import Settings

pytestmark = database_mark
MESSAGES = "/api/v1/mail/messages"
THREAD = "/api/v1/mail/threads/t1"
PAGE = "provider-private+/="
QUERY = 'from:me subject:"a  b" +important'


def item(i: int) -> dict:
    return dict(
        id=f"m{i}",
        threadId="t1",
        internalDate=str(i * 1000),
        labelIds=["INBOX", "UNREAD"],
        snippet="Preview",
        payload=dict(
            mimeType="multipart/mixed",
            headers=[
                dict(name="From", value="Test <test@example.invalid>"),
                dict(name="Subject", value="Hello"),
                dict(name="To", value="owner@example.invalid"),
            ],
            parts=[
                dict(
                    mimeType="text/html",
                    body=dict(
                        data=urlsafe_b64encode(
                            b'<p>Body</p><img src="https://private"><script>bad</script>'
                        ).decode()
                    ),
                ),
                dict(
                    mimeType="application/pdf",
                    filename="test.pdf",
                    body=dict(attachmentId="private-attachment", size=120),
                ),
            ],
        ),
    )


class MailProvider(Provider):
    def __init__(self) -> None:
        super().__init__()
        self.queries: list[httpx.QueryParams] = []
        self.requests = 0
        self.error = 0

    async def handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method != "GET" or path.endswith("/profile"):
            return await super().handle(request)
        self.requests += 1
        if self.error:
            return httpx.Response(
                self.error, text="private-upstream", headers={"Retry-After": "60"}
            )
        if self.mode in ("hold-mail", "revoked"):
            return await super().handle(request)
        if path.endswith("/messages"):
            self.queries.append(request.url.params)
            if "pageToken" in request.url.params:
                assert request.url.params["pageToken"] == PAGE
                return httpx.Response(200, json={})
            return httpx.Response(
                200,
                json=dict(messages=[dict(id="m1", threadId="t1")], nextPageToken=PAGE),
            )
        if path.endswith("/threads/t1"):
            return httpx.Response(
                200, json=dict(id="t1", messages=[item(i) for i in range(53, 0, -1)])
            )
        assert path.endswith("/messages/m1")
        return httpx.Response(200, json=item(1))


def browser(fake: MailProvider, settings: Settings) -> TestClient:
    return TestClient(
        create_app(settings, gmail_transport=httpx.MockTransport(fake.handle)),
        base_url=ORIGIN,
        client=("198.51.100.98", 50000),
    )


@pytest.fixture
def settings() -> Settings:
    return Settings(
        auth_tenant_slug="security-a",
        auth_csrf_secret=SecretStr(token_urlsafe(48)),
        auth_allowed_origins=[ORIGIN],
        gmail_client_id="synthetic",
        gmail_client_secret=SecretStr("synthetic"),
        gmail_master_key=SecretStr(b64encode(token_bytes(32)).decode()),
        gmail_redirect_uri=CALLBACK,
    )


def connect(client: TestClient) -> None:
    response = client.post(BASE + "/connect", headers=csrf_headers(client))
    state = parse_qs(urlsplit(response.json()["authorization_url"]).query)["state"][0]
    redirect = client.get(
        CALLBACK, params={"state": state, "code": "synthetic"}, follow_redirects=False
    )
    assert redirect.headers["location"].endswith("result=connected")


def problem(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["code"] == code
    assert response.json()["request_id"]
    assert all(
        value not in response.text
        for value in ("private", "secret-", "hello", "Body", QUERY)
    )


def test_list_and_cursor(settings: Settings) -> None:
    fake = MailProvider()
    with browser(fake, settings) as first, browser(fake, settings) as admin:
        problem(first.get(MESSAGES), 401, "UNAUTHENTICATED")
        login(first, seed_user().email)
        problem(first.get(MESSAGES), 409, "GMAIL_NOT_CONNECTED")
        connect(first)
        login(admin, seed_user(role=Role.ADMIN).email)
        connect(admin)
        for folder in ("SENT", "UNREAD", "ALL", "INBOX"):
            response = first.get(
                MESSAGES, params={"folder": folder, "q": " " + QUERY + " "}
            )
            assert response.status_code == 200, response.text
            assert response.headers["cache-control"] == "no-store"
            params = fake.queries[-1]
            assert params["q"] == QUERY and params["maxResults"] == "20"
            assert params.get_list("labelIds") == ([] if folder == "ALL" else [folder])
            assert PAGE not in response.text and "secret-" not in response.text
            assert response.json()["has_more"]
            (summary,) = response.json()["items"]
            assert (
                summary["id"] == "m1"
                and summary["sender"]["email"] == "test@example.invalid"
            )
            assert summary["has_attachments"] and "body_text" not in summary
        cursor = response.json()["next_cursor"]
        params2 = {"cursor": cursor, "q": QUERY}
        assert first.get(MESSAGES, params=params2).json() == {
            "items": [],
            "next_cursor": None,
            "has_more": False,
        }
        count = fake.requests
        for change in (
            {"folder": "ALL"},
            {"q": "other"},
            {"limit": 10},
            {"cursor": cursor + "x"},
            {"cursor": ""},
            {"cursor": PAGE},
        ):
            problem(
                first.get(MESSAGES, params=params2 | change), 400, "INVALID_MAIL_CURSOR"
            )
        problem(admin.get(MESSAGES, params=params2), 400, "INVALID_MAIL_CURSOR")
        for change in (
            {"connection_id": "other"},
            {"limit": 0},
            {"limit": 51},
            {"folder": "SPAM"},
            {"q": "bad\x00query"},
            {"limit": [1, 2]},
        ):
            problem(first.get(MESSAGES, params=change), 422, "VALIDATION_ERROR")
        connect(first)
        problem(first.get(MESSAGES, params=params2), 400, "INVALID_MAIL_CURSOR")
        assert fake.requests == count
        assert admin.get(MESSAGES).status_code == 200


def test_detail_thread_and_errors(settings: Settings) -> None:
    fake = MailProvider()
    with browser(fake, settings) as client:
        login(client, seed_user().email)
        connect(client)
        detail = MESSAGES + "/m1"
        response = client.get(detail)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["body_html"] is None and data["body_text"] == "Body"
        assert data["attachments"] == [
            {"filename": "test.pdf", "mime_type": "application/pdf", "size": 120}
        ]
        assert "private" not in response.text and "secret-" not in response.text
        assert data["recipients"]["to"][0]["email"] == "owner@example.invalid"
        assert data["received_at"] == "1970-01-01T00:00:01Z"
        page = client.get(THREAD).json()
        assert page["message_count"] == 53 and page["truncated"]
        assert [m["id"] for m in page["messages"]] == [f"m{i}" for i in range(4, 54)]
        cursor = page["next_cursor"]
        assert cursor != "m4"
        earlier = client.get(THREAD, params={"cursor": cursor}).json()
        assert (
            not earlier["truncated"]
            and earlier["next_cursor"] is None
            and len(earlier["messages"]) == 3
        )
        assert len(client.get(THREAD, params={"limit": 2}).json()["messages"]) == 2
        problem(
            client.get(THREAD, params={"limit": 1, "cursor": cursor}),
            400,
            "INVALID_MAIL_CURSOR",
        )
        problem(
            client.get(THREAD + "x", params={"cursor": cursor}),
            400,
            "INVALID_MAIL_CURSOR",
        )
        problem(
            client.get(MESSAGES, params={"cursor": cursor}), 400, "INVALID_MAIL_CURSOR"
        )
        problem(client.get(detail + "!"), 422, "VALIDATION_ERROR")
        problem(
            client.get(detail, params={"user_id": "other"}), 422, "VALIDATION_ERROR"
        )
        for status, code in [
            (404, "GMAIL_MESSAGE_NOT_FOUND"),
            (429, "GMAIL_RATE_LIMITED"),
            (504, "GMAIL_TIMEOUT"),
            (503, "GMAIL_UNAVAILABLE"),
            (502, "GMAIL_UNAVAILABLE"),
        ]:
            fake.error = status
            problem(client.get(detail), 503 if status == 502 else status, code)
        fake.error = 404
        problem(client.get(THREAD), 404, "GMAIL_THREAD_NOT_FOUND")
        fake.error = 0
        fake.mode = "revoked"
        problem(client.get(detail), 409, "GMAIL_REAUTH_REQUIRED")
        problem(client.get(MESSAGES), 409, "GMAIL_REAUTH_REQUIRED")


@pytest.mark.parametrize("operation", ["disconnect", "replace", "logout"])
def test_race(settings: Settings, operation: str) -> None:
    fake = MailProvider()
    with browser(fake, settings) as client, ThreadPoolExecutor(1) as pool:
        login(client, seed_user().email)
        connect(client)
        headers = csrf_headers(client)
        fake.mode = "hold-mail"
        blocked = pool.submit(client.get, MESSAGES + "/m1")
        try:
            assert fake.started.wait(3)
            if operation == "disconnect":
                assert client.delete(BASE, headers=headers).status_code == 204
                expected = (409, "GMAIL_NOT_CONNECTED")
            elif operation == "replace":
                connect(client)
                expected = (409, "GMAIL_REAUTH_REQUIRED")
            else:
                assert client.post(AUTH + "/logout", headers=headers).status_code == 204
                expected = (401, "UNAUTHENTICATED")
        finally:
            fake.release.set()
        problem(blocked.result(), *expected)


def test_limits_and_auth(settings: Settings) -> None:
    fake = MailProvider()
    with browser(fake, settings) as browser1:
        login(browser1, seed_user(mandatory=True).email)
        problem(browser1.get(MESSAGES), 403, "PASSWORD_CHANGE_REQUIRED")
    with browser(fake, settings) as client:
        actor = seed_user()
        login(client, actor.email)
        connect(client)

        async def consume() -> None:
            for _ in range(119):
                await client.app_state["gmail"].general.check(actor.tenant_id, actor.id)

        client.portal.call(consume)
        assert client.get(MESSAGES).status_code == 200
        count = fake.requests
        response = client.get(THREAD)
        problem(response, 429, "RATE_LIMITED")
        assert response.headers["retry-after"] == "60" and fake.requests == count
        paths = client.get("/openapi.json").json()["paths"]
        for path in (MESSAGES, MESSAGES + "/{id}", "/api/v1/mail/threads/{id}"):
            route = paths[path]["get"]
            assert (
                route["security"]
                and "application/problem+json" in route["responses"]["422"]["content"]
            )
