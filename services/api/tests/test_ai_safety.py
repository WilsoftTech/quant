"""Phase 08 guarantees: no cloud without explicit choice, a working kill switch, no write tools,
no personal data in prompts."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from app.core.config import AIProviderName
from app.main import create_app
from app.services.ai.factory import build_ai_client, build_text_model
from app.services.ai.facts import build_fact_sheet
from app.services.ai.prompts import INSTRUCTIONS, answer_prompt, commentary_prompt
from app.services.container import build_container
from tests.ai_helpers import market_inputs
from tests.conftest import client_for, make_settings

APP_DIR = Path(__file__).resolve().parents[1] / "app"
AI_FILES = [
    *(APP_DIR / "providers" / "ai").rglob("*.py"),
    *(APP_DIR / "services" / "ai").rglob("*.py"),
    APP_DIR / "domain" / "intelligence.py",
    APP_DIR / "domain" / "anomaly.py",
]
DB = "postgresql://user:pw@localhost:5432/wilsoft_test"


def recording_transport(seen: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(503)

    return httpx.MockTransport(handler)


# --- no data leaves the host unless a cloud provider is chosen explicitly ---------------


def test_the_default_provider_is_local() -> None:
    settings = make_settings()
    assert settings.ai_provider is AIProviderName.OLLAMA
    assert settings.ai_enabled is False


@pytest.mark.parametrize(
    "url",
    ["https://ollama.com", "http://8.8.8.8:11434", "http://example.org:11434", "ftp://localhost"],
)
def test_ollama_must_be_on_a_private_network(url: str) -> None:
    with pytest.raises(ValidationError):
        make_settings(ollama_base_url=url)


@pytest.mark.parametrize(
    "url", ["http://localhost:11434", "http://127.0.0.1:11434", "http://192.168.1.20:11434"]
)
def test_private_ollama_hosts_are_accepted(url: str) -> None:
    assert make_settings(ollama_base_url=url).ollama_base_url == url


def test_ollama_cloud_models_are_refused_at_startup() -> None:
    with pytest.raises(ValidationError, match="cloud"):
        make_settings(ai_model="gpt-oss:120b-cloud")


def test_ai_needs_a_database_a_model_and_for_openai_a_key() -> None:
    with pytest.raises(ValidationError, match="AI_MODEL"):
        make_settings(ai_enabled=True, database_url=DB)
    with pytest.raises(ValidationError, match="DATABASE_URL"):
        make_settings(ai_enabled=True, ai_model="llama3.2")
    with pytest.raises(ValidationError, match="OPENAI_API_KEY"):
        make_settings(ai_enabled=True, ai_model="gpt-6-luna", ai_provider="openai", database_url=DB)
    with pytest.raises(ValidationError):
        make_settings(ai_provider="anthropic")


def test_an_openai_key_alone_sends_nothing_to_openai() -> None:
    """A key in the environment is not a choice: the provider must be set to openai."""

    settings = make_settings(
        ai_enabled=True, ai_model="llama3.2", database_url=DB, openai_api_key="sk-unused"
    )
    client = httpx.AsyncClient()
    model = build_text_model(settings, client)
    assert model is not None
    assert model.provider == "ollama"
    assert model.local
    assert model.destination == "localhost:11434"


def test_openai_is_used_only_when_chosen() -> None:
    settings = make_settings(
        ai_enabled=True,
        ai_model="gpt-6-luna",
        ai_provider="openai",
        database_url=DB,
        openai_api_key="sk-chosen",
    )
    model = build_text_model(settings, httpx.AsyncClient())
    assert model is not None
    assert (model.provider, model.local, model.destination) == ("openai", False, "api.openai.com")


def test_the_ai_adapters_post_to_one_fixed_url_each() -> None:
    sources = {
        p.name: p.read_text(encoding="utf-8") for p in (APP_DIR / "providers" / "ai").rglob("*.py")
    }
    assert sources["openai.py"].count(".post(") == 1
    assert "RESPONSES_URL," in sources["openai.py"]
    assert 'RESPONSES_URL: Final = f"https://{OPENAI_HOST}/v1/responses"' in sources["openai.py"]
    assert sources["ollama.py"].count(".post(") == 1
    assert 'CHAT_PATH: Final = "/api/chat"' in sources["ollama.py"]
    for name in ("base.py", "__init__.py"):
        assert ".post(" not in sources[name]


# --- the kill switch ------------------------------------------------------------------


def test_disabled_ai_builds_no_model_no_client_and_no_listener() -> None:
    settings = make_settings()
    assert build_ai_client(settings) is None
    container = build_container(settings)
    assert container.intelligence is not None
    assert not container.intelligence.enabled
    assert container.intelligence.model is None
    assert container.ai_client is None
    assert container.anomalies is not None
    assert not container.anomalies.enabled
    listeners = container.ingestion._listeners
    owners = {getattr(listener, "__self__", None) for listener in listeners}
    assert container.intelligence not in owners
    assert container.anomalies not in owners


def test_disabling_ai_leaves_every_other_endpoint_unchanged() -> None:
    """Every non-AI GET route answers the same with AI off as with AI settings present but off.

    The AI settings here (provider, model, keys, caps) are all set; only the switch is off.
    """

    seen: list[httpx.Request] = []
    plain = make_settings()
    configured = make_settings(
        ai_enabled=False,
        ai_provider="openai",
        ai_model="gpt-6-luna",
        openai_api_key="sk-off",
        ai_max_requests_per_day=3,
    )
    paths = [
        "/api/v1/system/info",
        "/api/v1/providers",
        "/api/v1/markets/supported",
        "/api/v1/ingestion/status",
        "/api/v1/markets/snapshots/latest",
        "/api/v1/opportunities",
        "/api/v1/notifications/status",
        "/api/v1/simulation/paper",
    ]

    def bodies(settings: object) -> dict[str, object]:
        with client_for(settings, recording_transport(seen)) as client:  # type: ignore[arg-type]
            out: dict[str, object] = {}
            for path in paths:
                response = client.get(path)
                body = response.json()
                if isinstance(body, dict) and "meta" in body:
                    body.pop("meta")
                out[path] = (response.status_code, _drop_volatile(body))
            return out

    assert bodies(plain) == bodies(configured)
    assert not [r for r in seen if r.url.host == "api.openai.com"]


def _drop_volatile(value: object) -> object:
    if isinstance(value, dict):
        return {
            k: _drop_volatile(v)
            for k, v in value.items()
            if k
            not in {
                "generated_at",
                "checked_at",
                "evaluated_at",
                "observed_at",
                "running_since",
                "now",
            }
        }
    if isinstance(value, list):
        return [_drop_volatile(v) for v in value]
    return value


def test_ai_status_reports_disabled_and_where_prompts_would_go() -> None:
    settings = make_settings(ai_provider="openai", ai_model="gpt-6-luna")
    with client_for(settings) as client:
        data = client.get("/api/v1/ai/status").json()["data"]
    assert data["enabled"] is False
    assert data["local"] is False
    assert data["destination"] == "api.openai.com"
    assert "store=false" in data["data_sharing"]
    assert data["label"].startswith("AI-generated")


# --- no write tools; no personal data ---------------------------------------------------


def test_ai_code_cannot_reach_anything_that_acts() -> None:
    """The AI package may read storage and call a model. It imports no alerting, trading,
    simulation, ledger, cost-review or market-data provider code, and has no tools."""

    forbidden_modules = (
        "app.services.notifications",
        "app.services.simulation",
        "app.services.ledger",
        "app.services.costs",
        "app.services.opportunities.service",
        "app.providers.binance",
        "app.providers.binance_account",
        "app.providers.mock",
        "app.services.provider_registry",
    )
    for path in AI_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.ImportFrom) and node.module:
                names = [node.module]
            elif isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            for name in names:
                assert not name.startswith(forbidden_modules), f"{path.name} imports {name}"
        source = path.read_text(encoding="utf-8")
        for word in ('"tools"', "tool_choice", "function_call", ".put(", ".patch(", ".delete("):
            assert word not in source, f"{path.name}: {word}"


def test_prompts_hold_no_advertiser_identity_or_ledger_data() -> None:
    inputs = market_inputs()
    sheet = build_fact_sheet(inputs)
    prompts = [INSTRUCTIONS, commentary_prompt(sheet), answer_prompt(sheet, "MTN price?")]
    text = "\n".join(prompts)
    payload = json.dumps(sheet.model_dump(mode="json"))
    for forbidden in ("advertiser", "nickname", "advertisement_id", "balance", "ledger", "secret"):
        assert forbidden not in text.lower()
        assert forbidden not in payload.lower()
    # Net figures are never restated: only the live gate may show one.
    assert "net profit" not in text.lower()


def test_rendered_prompts_never_contain_the_api_key() -> None:
    key = SecretStr("sk-very-secret")
    settings = make_settings(
        ai_enabled=True,
        ai_provider="openai",
        ai_model="gpt-6-luna",
        openai_api_key=key,
        database_url=DB,
    )
    assert "sk-very-secret" not in repr(settings)
    assert "sk-very-secret" not in commentary_prompt(build_fact_sheet(market_inputs()))


def test_the_api_stays_read_only_with_ai_on() -> None:
    settings = make_settings(ai_enabled=True, ai_model="llama3.2", database_url=DB)
    app = create_app(settings)
    for route in app.routes:
        methods = getattr(route, "methods", None) or set()
        assert methods <= {"GET", "HEAD"}, getattr(route, "path", route)
