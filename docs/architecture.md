# Architecture

This document describes how the code in `app/` is organised and which dependencies between packages are allowed.
The rules are checked in CI by the [Architecture workflow](../.github/workflows/architecture.yml).

## Layers

The app follows ports and adapters (hexagonal architecture). Domain code sits at the centre and knows nothing about
HTTP, databases, S3 or Celery. Infrastructure implements what the domain needs, and entrypoints wire the two together.

```
  entrypoints      app.main, app.api, app.auth, app.workers, app.schemas
       │
       ▼
  infrastructure   app.storage, app.models, app.core
       │
       ▼
  domain           app.rules, app.checks, app.lexicon, app.ontologies, app.rulebuilder, app.graphs_and_checks
       │
       ▼
  shared           app.core.config
```

A package may import any package in a lower layer. It may import a package in its own layer only if `tach.toml` lists
that dependency. It may never import a package in a higher layer.

| Layer | Holds | Must not |
|---|---|---|
| entrypoints | FastAPI routers, auth, Celery tasks, request and response DTOs (`app.schemas`) | Contain business rules |
| infrastructure | Repositories, S3 stores, SQLModel tables, mail, telemetry | Import DTOs from `app.schemas`; return domain types instead |
| domain | Rules, checks, lexicon mapping, ontology handling: the reason the product exists | Import `fastapi`, `sqlmodel`, `boto3`, `celery`, `httpx` or anything from a higher layer |
| shared | Settings | Import anything from `app` |

### How the domain uses infrastructure without importing it

When domain code needs storage, a remote fetch or a background job, it declares a port: a `typing.Protocol` in the
domain package describing what it needs. Infrastructure implements the protocol, and the entrypoint passes the
implementation in. Domain code raises its own exceptions (for example `OntologyNotFound`), which the API layer
translates into HTTP responses.

```python
# app/ontologies/ports.py
class OntologyStore(Protocol):
    def get_manifest(self, ontology_id: str) -> OntologyManifest: ...


# app/storage/ontology_repository.py imports OntologyStore and OntologyManifest from app.ontologies.
# app/api/ontologies.py builds the repository and hands it to the domain service.
```

## Bounded contexts

Each domain package is a bounded context. The allowed dependencies between them form the context map:

- `rules` is upstream of everything: rule DSL, paths, expressions, SHACL generation.
- `checks` runs rules against building graphs and depends on `rules`.
- `graphs_and_checks` publishes rule graphs and depends on `rules`.
- `lexicon` maps source vocabularies onto rules and depends on `rules`, `checks` and `graphs_and_checks`.
- `ontologies` and `rulebuilder` stand alone.

A new dependency between contexts is a design decision. Add it to `depends_on` in `tach.toml` in its own PR and give
the reason in the PR description.

## Checks

| Check | Where it runs | Tool and config | Enforces |
|---|---|---|---|
| Import boundaries | Architecture workflow | tach, `tach.toml` | The layers and the context map above, and no cycles between packages |
| Domain types | Architecture workflow | pyright (standard mode), `.pyright/domain.json` | Type correctness in the domain packages |
| Relative imports | Lint job | ruff (`TID252`), `pyproject.toml` | Imports across packages are absolute, so tach and readers see where they come from |
| Domain purity | Lint job | ruff (`TID251`), `pyproject.toml` | No framework, persistence or transport libraries in domain packages. The ban applies everywhere in `app/` except the packages exempted in `per-file-ignores`, so a new package is domain until listed there |
| Design rules | Lint job | ruff (`C90`, `PLR09`, `SLF001`, `PLC0415`, `ERA001`), `pyproject.toml` | Complexity, argument counts, private member access, imports hidden inside functions, commented-out code |

Run the Architecture workflow's checks locally with `make architecture`, and the Ruff rules with `make lint`.

When a check fails, fix the code rather than the config. Adding a `depends_on` entry or a `# noqa` to make a
violation go away needs the same justification as any other design change.

## What the tools do not check

Tools can check where code lives and what it imports. They cannot check whether the model is right. Review still
covers:

- Names in code that match the terms used by fire safety engineers and in the rules themselves.
- Aggregates that protect their own invariants, instead of services reaching in and changing their fields.
- Domain types that carry meaning (`RuleId`, `OntologyVersion`) where a bare `str` would allow mix-ups.
