"""Canonical analytics model (CAM) v4: one object model for SQL, physical
catalogs, data engineering, governance, knowledge and semantic layers, with
adapters for vendor formats.

Stable entry points: ``CanonicalDocument`` (the file), ``load_document`` /
``dump_document`` / ``migrate`` (versioning), ``Catalog`` (the facade; its
stable tier takes plain values and the ``QueryRequest`` DTO and returns frozen DTOs, ``Catalog.unstable`` returns model objects),
``analysis`` (derived facts about SQL trees) and ``parse_sql`` (SQL text to
CAM, needs sqlglot). ``Catalog.check_all`` runs every cross-layer check.
Design decisions: DECISIONS.md at the package root."""
from .document import MODEL_VERSION, ROLES, CanonicalDocument
from .facade import API_VERSION, Catalog, QueryRequest
from .versioning import MigrationError, dump_document, load_document, migrate
from . import analysis, engines, formats, stewardship, types  # noqa: E402  (modules reachable from the package)

__all__ = ["MODEL_VERSION", "API_VERSION", "ROLES", "CanonicalDocument", "Catalog", "QueryRequest", "MigrationError",
           "load_document", "dump_document", "migrate", "analysis", "engines", "formats", "stewardship", "types"]
