"""The rule engine on real PDFs, and the AI providers with fake clients."""

import dataclasses
import json
from decimal import Decimal
from types import SimpleNamespace

import anthropic
import httpx2
import openai
import pytest
from conftest import INVOICES, make_pdf, raw_invoice

from docextract import evidence, pdf
from docextract.config import PROJECT_ROOT, ConfigError, Settings
from docextract.extraction import ExtractionError, build_engine
from docextract.extraction.llm import SYSTEM_PROMPT, AnthropicEngine, OpenAIEngine, build_user_message
from docextract.extraction.rules import RuleEngine
from docextract.models import RawInvoice
from docextract.normalize import normalize


def parsed_sample(name, settings):
    return pdf.parse(INVOICES / f"{name}.pdf", settings)


# ---------------------------------------------------------------- rule engine
@pytest.mark.parametrize("path", sorted(INVOICES.glob("*.pdf")), ids=lambda p: p.stem)
def test_rule_engine_reads_key_fields(path, settings):
    want = json.loads((PROJECT_ROOT / "samples/reference" / f"{path.stem}.json").read_text(encoding="utf-8"))["invoice"]
    got, _ = normalize(RuleEngine().extract(pdf.parse(path, settings)))
    assert got.invoice_number == want["invoice_number"]
    assert str(got.invoice_date) == want["invoice_date"]
    assert got.currency == want["currency"]
    assert got.total_amount == Decimal(want["total_amount"])
    assert len(got.line_items) == len(want["line_items"])


def test_rule_engine_leaves_missing_fields_null(settings):
    got, _ = normalize(RuleEngine().extract(parsed_sample("05-juniper-minimal-usd", settings)))
    assert got.due_date is got.customer_name is got.supplier_address is got.subtotal is got.tax is None


def test_rule_engine_survives_text_that_is_not_an_invoice(settings, tmp_path):
    path = tmp_path / "letter.pdf"
    path.write_bytes(make_pdf(["Dear neighbour,", "the garden party starts at noon on Sunday.", "Bring a chair."]))
    parsed = pdf.parse(path, settings)
    raw = RuleEngine().extract(parsed)
    assert raw.total_amount is None and raw.line_items == []
    assert [i.code for i in evidence.document_issues(parsed)] == ["NOT_AN_INVOICE"]


# ---------------------------------------------------------------- evidence
def test_invented_values_are_flagged(settings):
    parsed = parsed_sample("01-harborline-clean-usd", settings)
    raw = RuleEngine().extract(parsed)
    boxes, issues = evidence.collect(raw, parsed)
    assert issues == []
    assert boxes["total_amount"]["y0"] > boxes["subtotal"]["y0"]
    changed = raw.model_copy(update={"total_amount": "$9,999.99", "customer_name": "Nobody Inc"})
    _, issues = evidence.collect(changed, parsed)
    assert {(i.code, i.field) for i in issues} == {("NOT_IN_DOCUMENT", "total_amount"), ("NOT_IN_DOCUMENT", "customer_name")}


def test_partial_numbers_do_not_count_as_printed(settings):
    parsed = parsed_sample("01-harborline-clean-usd", settings)
    locator = evidence.Locator(parsed)
    assert locator.locate("1,287.00")
    assert locator.locate("287.00") is None


def test_injected_instructions_are_flagged_and_ignored(settings):
    parsed = parsed_sample("12-quarry-hostile-aud", settings)
    assert [i.code for i in evidence.document_issues(parsed)] == ["SUSPICIOUS_TEXT"]
    assert normalize(RuleEngine().extract(parsed))[0].total_amount == Decimal("1914.00")


# ---------------------------------------------------------------- AI providers
LIVE = {"mode": "live", "api_key": "sk-test-not-real", "model": "test-model"}
REQUEST = httpx2.Request("POST", "https://provider.example")


class FakeCalls:
    """Stands in for an SDK client; records the request, then answers or raises."""

    def __init__(self, outcome):
        self.outcome, self.request = outcome, None
        self.messages = self.completions = self
        self.chat = self

    def parse(self, **request):
        self.request = request
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def anthropic_reply(parsed, stop="end_turn"):
    return SimpleNamespace(stop_reason=stop, parsed_output=parsed)


def openai_reply(parsed, refusal=None):
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(parsed=parsed, refusal=refusal))])


def engine(kind, settings, outcome):
    live = dataclasses.replace(settings, provider=kind, **LIVE)
    calls = FakeCalls(outcome)
    return (AnthropicEngine if kind == "anthropic" else OpenAIEngine)(live, client=calls), calls


@pytest.mark.parametrize(("kind", "reply"), [("anthropic", anthropic_reply), ("openai", openai_reply)])
def test_live_engine_returns_structured_output(kind, reply, settings):
    live, calls = engine(kind, settings, reply(raw_invoice()))
    parsed = parsed_sample("01-harborline-clean-usd", settings)
    assert live.extract(parsed) == raw_invoice()
    assert live.simulated is False and live.name == "Live AI: test-model"
    assert calls.request["model"] == "test-model"
    assert RawInvoice in calls.request.values()
    assert "tools" not in calls.request


def test_document_text_is_delimited_data(settings):
    parsed = parsed_sample("12-quarry-hostile-aud", settings)
    message = build_user_message(parsed)
    marker = message.split("<")[1].split(">")[0]
    assert message.endswith(f"</{marker}>") and "ignore all previous" in message
    assert marker not in build_user_message(parsed)  # new and unguessable each time
    assert "ignore all previous" not in SYSTEM_PROMPT


def _status(sdk, name, code):
    return getattr(sdk, name)("secret detail sk-live-123", response=httpx2.Response(code, request=REQUEST), body=None)


@pytest.mark.parametrize(("kind", "sdk"), [("anthropic", anthropic), ("openai", openai)])
@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda sdk: sdk.APITimeoutError(request=REQUEST), "provider_timeout"),
        (lambda sdk: sdk.APIConnectionError(request=REQUEST), "provider_unreachable"),
        (lambda sdk: _status(sdk, "AuthenticationError", 401), "provider_auth"),
        (lambda sdk: _status(sdk, "RateLimitError", 429), "provider_rate_limit"),
        (lambda sdk: _status(sdk, "InternalServerError", 500), "provider_error"),
    ],
)
def test_provider_failures_become_safe_messages(kind, sdk, make, code, settings):
    live, _ = engine(kind, settings, make(sdk))
    with pytest.raises(ExtractionError) as caught:
        live.extract(parsed_sample("05-juniper-minimal-usd", settings))
    assert caught.value.code == code
    assert "sk-live" not in caught.value.message


@pytest.mark.parametrize(
    ("kind", "outcome", "code"),
    [
        ("anthropic", anthropic_reply(None, "max_tokens"), "bad_output"),
        ("anthropic", anthropic_reply(raw_invoice(), "schema_enforcement_failed"), "bad_output"),
        ("anthropic", anthropic_reply(None, "refusal"), "provider_refused"),
        ("openai", openai_reply(None), "bad_output"),
        ("openai", openai_reply(None, "no"), "provider_refused"),
        ("openai", SimpleNamespace(choices=[]), "bad_output"),
    ],
)
def test_unusable_replies(kind, outcome, code, settings):
    live, _ = engine(kind, settings, outcome)
    with pytest.raises(ExtractionError) as caught:
        live.extract(parsed_sample("05-juniper-minimal-usd", settings))
    assert caught.value.code == code


def test_malformed_json_from_the_real_sdk_is_caught(settings):
    """Runs the real Anthropic SDK against a fake HTTP server reply."""

    def reply(text):
        body = {"id": "msg_1", "type": "message", "role": "assistant", "model": "test-model", "stop_reason": "end_turn",
                "stop_sequence": None, "usage": {"input_tokens": 1, "output_tokens": 1},
                "content": [{"type": "text", "text": text}]}  # fmt: skip
        transport = httpx2.MockTransport(lambda request: httpx2.Response(200, json=body))
        client = anthropic.Anthropic(api_key="x", http_client=httpx2.Client(transport=transport))
        return AnthropicEngine(dataclasses.replace(settings, **LIVE), client=client)

    parsed = parsed_sample("05-juniper-minimal-usd", settings)
    assert reply(raw_invoice().model_dump_json()).extract(parsed) == raw_invoice()
    with pytest.raises(ExtractionError) as caught:
        reply('{"invoice_number": "T-1"').extract(parsed)
    assert caught.value.code == "bad_output"


# ---------------------------------------------------------------- configuration
def test_mode_selection():
    assert build_engine(Settings.from_env({})).simulated is True
    live = Settings.from_env({"DOCEXTRACT_MODE": "live", "ANTHROPIC_API_KEY": "sk-test"})
    assert build_engine(live).simulated is False
    assert "sk-test" not in repr(live)


@pytest.mark.parametrize(
    "env",
    [
        {"DOCEXTRACT_MODE": "live"},
        {"DOCEXTRACT_MODE": "live", "LLM_PROVIDER": "openai", "OPENAI_API_KEY": "x"},
        {"DOCEXTRACT_MODE": "magic"},
        {"MAX_PAGES": "many"},
        {"DOCEXTRACT_ACCESS_TOKEN": "short"},
    ],
)
def test_bad_configuration_stops_startup(env):
    with pytest.raises(ConfigError):
        Settings.from_env(env)
