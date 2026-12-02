"""The pieces that only matter when the API is deployed behind a proxy:
path prefix, client address, shared state and the model credential."""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from rkp.api import create_app
from rkp.config import LimitsConfig
from rkp.policy import DynamoStateStore
from rkp.providers import AnthropicApiProvider, ApiKeySource, ProviderError

REAL_LOOKING_KEY = "sk-ant-" + "x" * 60


# -- path prefix ---------------------------------------------------------------


def test_api_can_be_served_under_a_path_prefix(workspace):
    workspace.settings.base_path = "/assistant"
    client = TestClient(create_app(workspace))
    assert client.get("/assistant/healthz").json() == {"status": "ok"}
    assert client.get("/healthz").status_code == 404
    info = client.get("/assistant/v1/projects/demo")
    assert info.json()["name"] == "Demo Project" and "max-age=60" in info.headers["cache-control"]
    asked = client.post("/assistant/v1/projects/demo/ask", json={"question": "What happens when the NAT fails?"})
    assert asked.json()["status"] == "answered" and asked.headers["cache-control"] == "no-store"
    page = client.get("/assistant/playground/demo").text
    assert 'src="/assistant/widget.js"' in page and 'api="/assistant"' in page
    # CORS decisions still find the project when the path has a prefix.
    denied = client.post(
        "/assistant/v1/projects/demo/ask", json={"question": "hello there"}, headers={"Origin": "http://evil.test"}
    )
    assert denied.status_code == 403


# -- client address ------------------------------------------------------------


def test_rate_limit_uses_the_address_the_trusted_proxy_saw(workspace):
    workspace.settings.forwarded_hops = 1
    client = TestClient(create_app(workspace))

    def ask(forwarded: str) -> int:
        return client.post(
            "/v1/projects/demo/ask", json={"question": "how does it work?"}, headers={"X-Forwarded-For": forwarded}
        ).status_code

    # The limit is 3 per minute per address. The proxy appends the real address
    # last; whatever the client puts in front of it must not buy a fresh quota.
    assert [ask(f"10.9.9.{i}, 203.0.113.7") for i in range(4)] == [200, 200, 200, 429]
    assert ask("198.51.100.4") == 200  # a different client is unaffected


def test_rate_limit_can_use_a_header_the_proxy_sets(workspace):
    workspace.settings.client_address_header = "cloudfront-viewer-address"
    client = TestClient(create_app(workspace))

    def ask(viewer: str, forwarded: str = "") -> int:
        headers = {"CloudFront-Viewer-Address": viewer}
        if forwarded:
            headers["X-Forwarded-For"] = forwarded
        return client.post("/v1/projects/demo/ask", json={"question": "how does it work?"}, headers=headers).status_code

    # Same visitor, a new source port each time, and a forwarded header of the
    # visitor's own making: still one quota of 3 per minute.
    assert [ask(f"203.0.113.7:{40000 + i}", f"10.9.9.{i}") for i in range(4)] == [200, 200, 200, 429]
    assert ask("198.51.100.4:51000") == 200
    # An IPv6 visitor owns a whole /64 and can pick a new address in it per
    # request, with or without brackets around it: that is still one visitor.
    assert [ask(f"[2001:db8:0:1::{i}]:4660") for i in range(1, 5)] == [200, 200, 200, 429]
    assert ask("2001:db8:0:1::9:4661") == 429
    assert ask("2001:db8:0:2::1:51000") == 200


def test_requests_without_the_proxy_header_share_one_quota(workspace):
    workspace.settings.client_address_header = "cloudfront-viewer-address"
    client = TestClient(create_app(workspace))
    codes = [
        client.post(
            "/v1/projects/demo/ask", json={"question": "how does it work?"}, headers={"X-Forwarded-For": f"10.0.0.{i}"}
        ).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 200, 429]


def test_forwarded_header_is_ignored_unless_a_proxy_is_trusted(workspace):
    client = TestClient(create_app(workspace))
    codes = [
        client.post(
            "/v1/projects/demo/ask", json={"question": "how does it work?"}, headers={"X-Forwarded-For": f"10.0.0.{i}"}
        ).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 200, 429]


# -- availability --------------------------------------------------------------


class NotReady:
    name = "not-ready"

    def ready(self) -> bool:
        return False

    def complete(self, **kwargs):  # pragma: no cover - must never be reached
        raise AssertionError("a model call was made without a credential")


def test_without_a_credential_the_assistant_reports_unavailable_and_calls_nothing(workspace):
    workspace._provider = NotReady()
    client = TestClient(create_app(workspace))
    assert client.get("/v1/projects/demo").json()["available"] is False
    asked = client.post("/v1/projects/demo/ask", json={"question": "What happens when the NAT fails?"})
    assert asked.status_code == 503 and asked.json()["status"] == "unavailable"
    # Nothing was charged to the budget either.
    assert workspace.state.usage_today("demo") == (0, 0.0)


def test_project_reports_available_with_a_working_provider(workspace):
    assert TestClient(create_app(workspace)).get("/v1/projects/demo").json()["available"] is True


def test_api_key_placeholder_counts_as_no_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    values = iter(["REPLACE_WITH_ANTHROPIC_API_KEY"])
    assert ApiKeySource("/rkp/key", fetch=lambda name: next(values)).get() is None
    assert ApiKeySource("/rkp/key", fetch=lambda name: REAL_LOOKING_KEY).get() == REAL_LOOKING_KEY
    assert ApiKeySource("/rkp/key", fetch=lambda name: (_ for _ in ()).throw(RuntimeError("denied"))).get() is None


def test_api_key_is_picked_up_after_it_is_set_without_a_restart(monkeypatch):
    stored = {"value": "REPLACE_WITH_ANTHROPIC_API_KEY"}
    source = ApiKeySource("/rkp/key", fetch=lambda name: stored["value"])
    assert source.get() is None
    stored["value"] = REAL_LOOKING_KEY
    assert source.get() is None  # still inside the refresh window
    monkeypatch.setattr(time, "monotonic", lambda: 10_000_000.0)
    assert source.get() == REAL_LOOKING_KEY


def test_anthropic_provider_is_not_ready_and_refuses_without_a_key():
    pytest.importorskip("anthropic")
    provider = AnthropicApiProvider(ApiKeySource("/rkp/key", fetch=lambda name: "placeholder"))
    assert provider.ready() is False
    with pytest.raises(ProviderError):
        provider.complete(system="s", user="u", model="claude-haiku-5-5", max_tokens=10)


# -- shared state --------------------------------------------------------------


class FakeDynamo:
    """Enough of DynamoDB to check that the store sends atomic, conditional
    writes. The real table is exercised after deployment; this pins the logic."""

    class exceptions:
        class ConditionalCheckFailedException(Exception):
            pass

    def __init__(self) -> None:
        self.items: dict[str, dict] = {}
        self.lock = threading.Lock()

    def update_item(self, *, TableName, Key, UpdateExpression, ExpressionAttributeNames,
                    ExpressionAttributeValues, ConditionExpression=None):
        names, values = ExpressionAttributeNames, ExpressionAttributeValues
        with self.lock:  # one request is atomic, like the real service
            item = dict(self.items.get(Key["pk"]["S"], {}))
            number = lambda attr: int(item[names[attr]]["N"]) if names[attr] in item else None  # noqa: E731
            if ConditionExpression:
                if "#r" in names:  # budget reservation
                    requests, cost = number("#r"), number("#c")
                    ok = (requests is None or requests < int(values[":max_requests"]["N"])) and (
                        cost is None or cost <= int(values[":ceiling"]["N"])
                    )
                else:  # rate limit
                    count = number("#n")
                    ok = count is None or count < int(values[":limit"]["N"])
                if not ok:
                    raise self.exceptions.ConditionalCheckFailedException()
            adds = UpdateExpression.split("SET")[0].replace("ADD", "")
            for part in adds.split(","):
                attr, value = part.split()
                item[names[attr]] = {"N": str(int(item.get(names[attr], {"N": "0"})["N"]) + int(values[value]["N"]))}
            self.items[Key["pk"]["S"]] = item

    def get_item(self, *, TableName, Key, ConsistentRead=False):
        item = self.items.get(Key["pk"]["S"])
        return {"Item": item} if item else {}

    def put_item(self, *, TableName, Item):
        self.items[Item["pk"]["S"]] = Item


@pytest.fixture
def dynamo() -> DynamoStateStore:
    return DynamoStateStore("table", client=FakeDynamo())


def test_dynamo_budget_holds_under_concurrency(dynamo):
    limits = LimitsConfig(daily_requests=5, daily_budget_usd=1.0)
    with ThreadPoolExecutor(max_workers=20) as pool:
        granted = list(pool.map(lambda _: dynamo.reserve("demo", limits, 0.002), range(20)))
    assert granted.count(True) == 5
    assert dynamo.usage_today("demo") == (5, pytest.approx(0.01))


def test_dynamo_spend_cap_counts_requests_in_flight(dynamo):
    limits = LimitsConfig(daily_requests=100, daily_budget_usd=0.01)
    assert dynamo.reserve("demo", limits, 0.004) and dynamo.reserve("demo", limits, 0.004)
    assert not dynamo.reserve("demo", limits, 0.004)
    dynamo.settle("demo", 0.004, 0.0005)
    assert dynamo.reserve("demo", limits, 0.004)
    assert dynamo.usage_today("demo") == (3, pytest.approx(0.0085))
    assert not dynamo.reserve("demo", LimitsConfig(daily_budget_usd=0.001), 0.004)  # estimate above the whole cap


def test_dynamo_rate_limit_and_cache(dynamo):
    assert [dynamo.allow_request("demo:1.2.3.4", 2) for _ in range(3)] == [True, True, False]
    assert dynamo.allow_request("demo:5.6.7.8", 2)
    key = dynamo.cache_key("demo", "a" * 40, "anthropic:haiku", "en", "How does it work?")
    assert dynamo.get_answer(key) is None
    dynamo.put_answer(key, {"status": "answered", "answer": "así", "language": "es", "citations": []})
    assert dynamo.get_answer(key)["answer"] == "así"


def test_pipeline_runs_on_the_dynamo_store(workspace, dynamo):
    workspace.state = dynamo
    client = TestClient(create_app(workspace))
    codes = [
        client.post("/v1/projects/demo/ask", json={"question": f"question number {i} please"}).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 200, 429]  # the per-address limit, now in the shared store
    assert dynamo.usage_today("demo")[0] == 3
