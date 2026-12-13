"""Write canonical-model.schema.json from the Pydantic classes.

Run: ``python3 -I export_schema.py``. ``build_schema()`` is also used by the
integration tests, which check that the file on disk is current.

Post-processing (D-INT-SCHEMA):
- every place that takes a ``types.DataType`` also admits the canonical type
  text (``"decimal(18,2)"``, ``"array<int64>"``), because the model accepts it
  (contract matches code, F-SCHEMA);
- every class definition gets ``x-ai-guidance`` from its docstring's
  "AI fill-in guidance" line (``knowledge.annotate_schema``), over all modules.
"""
from __future__ import annotations

import json
import pathlib
import sys
from typing import Any

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from canonical_model import MODEL_VERSION, CanonicalDocument  # noqa: E402
from canonical_model.knowledge import _concrete_classes, annotate_schema  # noqa: E402

_TYPE_TEXT = {"type": "string", "description": "Canonical type text, e.g. decimal(18,2), array<int64> (types.parse_type)."}


def _all_modules() -> list[Any]:
    import importlib
    names = ["core", "types", "formats", "engines", "sql", "functions", "stewardship", "governance", "physical",
             "dimensional", "engineering", "semantic", "knowledge", "document"]
    return [importlib.import_module(f"canonical_model.{n}") for n in names]


def _admit_type_text(node: Any) -> Any:
    """Wrap each DataType union (a discriminator whose mapping has the type shapes) in anyOf [text, union]."""
    if isinstance(node, dict):
        node = {k: _admit_type_text(v) for k, v in node.items()}
        mapping = (node.get("discriminator") or {}).get("mapping") or {}
        if "integer_type" in mapping and "decimal_type" in mapping:
            return {"anyOf": [_TYPE_TEXT, node]}
        return node
    if isinstance(node, list):
        return [_admit_type_text(v) for v in node]
    return node


def build_schema() -> dict[str, Any]:
    schema = CanonicalDocument.model_json_schema(by_alias=True)
    schema = _admit_type_text(schema)
    classes = []
    for mod in _all_modules():
        classes += _concrete_classes([mod])
    schema = annotate_schema(schema, classes)
    schema["$schema"] = "https://json-schema.org/draft/2020-12/schema"
    schema["$id"] = f"https://example.invalid/canonical-model/{MODEL_VERSION}/schema.json"
    schema["title"] = f"Canonical analytics model {MODEL_VERSION}"
    return schema


def main() -> None:
    schema = build_schema()
    out = ROOT / "canonical-model.schema.json"
    out.write_text(json.dumps(schema, indent=1))
    guided = sum(1 for d in schema["$defs"].values() if "x-ai-guidance" in d)
    print(out, len(schema["$defs"]), "definitions,", guided, "with x-ai-guidance")


if __name__ == "__main__":
    main()
