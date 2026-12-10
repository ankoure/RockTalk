"""extract.py's llm backend (nlp/llm_extract.py). Offline: a fake backend
callable stands in for the model, as in harmonize/llm.py's tests."""

from __future__ import annotations

import pytest

import llm_backends as B
from harmonize.geomaterial import vocabulary
from nlp import extract as X
from nlp import llm_extract as L
from nlp import record as REC

TEXT = (
    "Silt, clay, and minor sand deposited in shallow lakes. Thickness about "
    "12 m (40 ft). Not flood prone."
)
INPUT = X.UnitInput(TEXT, "Qlf", "Lacustrine fines", "Holocene")


class FakeBackend:
    def __init__(self, *payloads):
        self.payloads = list(payloads)
        self.seen = []
        self.calls = self.failures = 0
        self.usd = 0.0

    def __call__(self, system, user, schema, *, label=None):
        self.calls += 1
        self.seen.append((system, user, schema, label))
        return self.payloads.pop(0)


def _payload(**over):
    p = {
        "geomaterial": "",
        "age": [],
        "thickness": [],
        "deposition": [],
        "lithology": [],
        "clast": [],
        "consolidation": [],
        "hazard": [],
    }
    p.update(over)
    return p


def test_extract_sends_context_and_returns_records():
    be = FakeBackend(
        _payload(
            thickness=[{"quote": "about 12 m", "kind": "typical", "part": ""}],
            deposition=[
                {
                    "quote": "deposited in shallow lakes",
                    "environment": ["lacustrine"],
                    "basis": "stated",
                }
            ],
        ),
        None,  # a refusal or failure
    )
    ex = L.LlmExtractor(be, "claude-haiku-5-5", git_sha="abcdef0123")
    assert (ex.name, ex.version) == ("llm", "llm-claude-haiku-5-5-p3-abcdef0")
    rec, none = ex.extract([INPUT, X.UnitInput("other")])
    assert none is None
    system, user, schema, label = be.seen[0]
    assert label == "Qlf"
    assert user == (
        "Unit code: Qlf\nName: Lacustrine fines\nAge field: Holocene\n\n"
        "Description:\n" + TEXT
    )
    assert be.seen[1][1] == "Description:\nother"
    assert rec["scheme_version"] == REC.SCHEME_VERSION
    assert rec["thickness"] == [{"quote": "about 12 m", "kind": "typical"}]  # no part
    s = REC.summarise(rec, TEXT)
    assert (s.thickness_min_m, s.thickness_max_m) == (12.0, 12.0)
    assert s.environments == ["lacustrine"]
    assert not s.dropped


def test_clean_drops_items_no_reading_could_give():
    rec = L.clean(
        _payload(
            geomaterial="",
            hazard=[
                {"quote": "", "type": "other"},
                {"quote": "  ", "type": "flooding"},
                "not an item",
            ],
            deposition=[
                {
                    "quote": "deposited in shallow lakes",
                    "environment": sorted(REC.ENVIRONMENTS),  # the whole list
                    "basis": "stated",
                },
                {
                    "quote": "shallow lakes",
                    "environment": ["lacustrine", "paludal"],
                    "basis": "stated",
                },
            ],
            age="Holocene",  # not a list
        )
    )
    assert rec["hazard"] == []
    assert [d["quote"] for d in rec["deposition"]] == ["shallow lakes"]
    assert rec["age"] == []
    assert rec["geomaterial"] is None
    assert set(REC.FIELDS) <= set(rec)


def test_schema_fits_structured_outputs():
    sch = L.schema()

    def objects(node):
        if isinstance(node, dict):
            if node.get("type") == "object":
                yield node
            for v in node.values():
                yield from objects(v)
        elif isinstance(node, list):
            for v in node:
                yield from objects(v)

    for o in objects(sch):  # the API wants every object closed and fully required
        assert o["additionalProperties"] is False
        assert set(o["required"]) == set(o["properties"])
    props = sch["properties"]
    assert set(props) == {"geomaterial", *REC.FIELDS} - {"part"}
    assert props["geomaterial"]["enum"] == ["", *vocabulary()]
    env = props["deposition"]["items"]["properties"]["environment"]["items"]
    assert set(env["enum"]) == set(REC.ENVIRONMENTS)
    hz = props["hazard"]["items"]["properties"]["type"]
    assert set(hz["enum"]) == set(REC.HAZARD_TYPES)


def test_prompt_names_the_vocabularies_and_hard_cases():
    p = L.system_prompt()
    for term in [*REC.ENVIRONMENTS, *REC.HAZARD_TYPES]:
        assert term in p
    assert "not flood prone" in p
    assert "NOT width" in p


def test_from_spec_routes_to_a_backend(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    ex = L.from_spec("")
    assert isinstance(ex.backend, B.ApiBackend)
    assert ex.backend.model == L.DEFAULT_MODEL
    assert ex.backend.cache_system
    ex = L.from_spec("claude-code/claude-haiku-5-5")
    assert isinstance(ex.backend, B.ClaudeCodeBackend)
    # the same model through either route has the same version
    assert ex.version == L.from_spec("claude-haiku-5-5").version
    ex = X.load_backend("llm:ollama/qwen3:30b-a3b")
    assert isinstance(ex.backend, B.OllamaBackend)
    assert ex.backend.model == "qwen3:30b-a3b"
    assert not ex.context  # a local model reads the description alone
    assert L.unit_message(INPUT, context=False) == "Description:\n" + TEXT
    assert ex.version.startswith("llm-qwen3-30b-a3b-p3-")
    for bad in ("ollama/", "gguf/x"):
        with pytest.raises(SystemExit):
            L.from_spec(bad)
