"""
frontend/src/api/generated.ts, the frontend's API types, is what backend/tools/api_types.py writes
from the models today, so a changed model cannot leave the frontend's types behind.
"""

import ast
from pathlib import Path

import pytest

from tools import api_types

API_DIR = Path(__file__).resolve().parents[1] / "app" / "api"


def test_generated_types_match_the_models():
    expected = api_types.generate(api_types.openapi_schema())
    current = api_types.OUTPUT.read_text(encoding="utf-8")
    assert current == expected, (
        "frontend/src/api/generated.ts is out of date: run `.venv/bin/python backend/tools/api_types.py` "
        "and commit the result (then fix what `npm run build` reports)"
    )


def _routes_leaving_fields_out() -> set[str]:
    """Response models of routes that send them with exclude_unset, exclude_none or exclude_defaults."""
    names: set[str] = set()
    for path in API_DIR.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.Call):
                continue
            keywords = {kw.arg: kw.value for kw in node.keywords}
            leaves_out = any(
                isinstance(keywords.get(flag), ast.Constant) and keywords[flag].value is True
                for flag in ("response_model_exclude_unset", "response_model_exclude_none", "response_model_exclude_defaults")
            )
            if leaves_out and isinstance(keywords.get("response_model"), ast.Name):
                names.add(keywords["response_model"].id)
    return names


def test_sparse_response_models_are_the_routes_that_leave_fields_out():
    assert _routes_leaving_fields_out() == api_types.SPARSE_RESPONSE_MODELS


def test_every_field_of_a_whole_response_is_required_and_request_defaults_stay_optional():
    schema = {
        "paths": {
            "/a": {"get": {"responses": {"200": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/Out"}}}}}}},
            "/b": {"post": {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/components/schemas/In"}}}}}},
        },
        "components": {"schemas": {
            "Out": {"type": "object", "properties": {"n": {"type": "integer", "default": 0}}, "required": []},
            "In": {"type": "object", "properties": {"n": {"type": "integer", "default": 0}}, "required": []},
        }},
    }
    text = api_types.generate(schema)
    assert "export interface Out {\n  n: number;\n}" in text
    assert "export interface In {\n  n?: number;\n}" in text


@pytest.mark.parametrize(
    "node, expected",
    [
        ({"anyOf": [{"type": "string"}, {"type": "null"}]}, "string | null"),
        ({"type": "array", "items": {"anyOf": [{"type": "integer"}, {"type": "string"}]}}, "(number | string)[]"),
        ({"type": "object", "additionalProperties": {"type": "array", "items": {"type": "string"}}}, "Record<string, string[]>"),
        ({"enum": ["a", "it's"]}, "'a' | 'it\\'s'"),
        ({"const": "rows"}, "'rows'"),
        ({"$ref": "#/components/schemas/LogEntry"}, "LogEntry"),
        ({}, "unknown"),
    ],
)
def test_schema_nodes_become_typescript_types(node, expected):
    assert api_types.ts_type(node, "Model") == expected


def test_an_unsupported_schema_names_its_model():
    with pytest.raises(api_types.UnsupportedSchema, match="Model"):
        api_types.ts_type({"not": {"type": "string"}}, "Model")
