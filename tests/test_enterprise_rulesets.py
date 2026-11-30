"""Keep the shared CI scope and publisher binding explicit and minimal."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROPERTIES = json.loads((ROOT / "policy/enterprise-properties.json").read_text())


def test_promoted_definitions_preserve_values_and_new_repo_default():
    definitions = {p["property_name"]: p for p in PROPERTIES["properties"]}
    assert set(definitions) == {"sylphx_ci_gate", "sylphx_delivery"}
    ci, delivery = definitions["sylphx_ci_gate"], definitions["sylphx_delivery"]
    assert ci["required"] is True
    assert ci["default_value"] == "required"
    assert ci["allowed_values"] == ["required", "none"]
    assert delivery["required"] is False
    assert "default_value" not in delivery
    assert delivery["allowed_values"] == ["managed", "delivered"]
    for definition in definitions.values():
        assert definition["value_type"] == "single_select"
        assert definition["values_editable_by"] == "org_actors"
        assert definition["require_explicit_values"] is False
