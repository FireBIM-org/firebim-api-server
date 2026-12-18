"""Schema names in the OpenAPI document stay usable as type names in generated clients.

firebim-webapp generates TypeScript types from openapi.json, one type per schema, named after it. Two problems can
only be fixed here, in the Python models the schemas come from:

- Two models with the same class name in different modules: FastAPI keeps them apart by naming both after their
  module (``app__api__admin__App``), which the client turns into ``AppApiAdminApp``.
- Two schema names that become the same type name once punctuation is dropped (``Foo-Input``, which Pydantic writes
  for the input form of ``Foo``, and a model called ``FooInput``): the client generator then calls one of them
  ``FooInput2``, after whichever it sees second.

The fix for either is to rename one of the Python classes.
"""

from __future__ import annotations

import re
from collections import defaultdict

from fastapi import FastAPI
from pydantic import BaseModel, computed_field, create_model

from app.main import app


def _type_name(schema_name: str) -> str:
    """The name a client generator gives the schema's type, compared case-insensitively: punctuation dropped."""
    return re.sub(r"[^A-Za-z0-9]", "", schema_name).lower()


def _schema_names(api: FastAPI) -> list[str]:
    return list(api.openapi().get("components", {}).get("schemas", {}))


def module_qualified(names: list[str]) -> list[str]:
    return sorted(name for name in names if "__" in name)


def same_type_name(names: list[str]) -> list[list[str]]:
    by_type_name: dict[str, list[str]] = defaultdict(list)
    for name in names:
        by_type_name[_type_name(name)].append(name)
    return sorted(group for group in by_type_name.values() if len(group) > 1)


def test_no_schema_is_named_after_its_module():
    qualified = module_qualified(_schema_names(app))
    assert not qualified, (
        f"FastAPI named these schemas after their module because two models share a class name: {qualified}. "
        "Rename one of the classes."
    )


def test_no_two_schemas_get_the_same_type_name():
    clashes = same_type_name(_schema_names(app))
    assert not clashes, (
        f"These schemas would get the same type name in generated clients: {clashes}. Rename one of the classes."
    )


class Foo(BaseModel):
    """Its output has a field its input lacks, so Pydantic writes two schemas, Foo-Input and Foo-Output."""

    name: str

    @computed_field
    @property
    def label(self) -> str:
        return self.name


def _model(name: str, module: str, field: str) -> type[BaseModel]:
    return create_model(name, __module__=module, **{field: (str, ...)})


def test_the_checks_catch_what_fastapi_and_pydantic_produce():
    admin_app = _model("App", "app.api.admin", "approved_by")
    developer_app = _model("App", "app.api.developer", "client_secret")
    foo = Foo
    foo_input = _model("FooInput", "app.schemas.foo_input", "other")
    demo = FastAPI()

    @demo.get("/admin/apps", response_model=admin_app)
    def admin_apps(): ...

    @demo.get("/developer/apps", response_model=developer_app)
    def developer_apps(): ...

    # Foo as a request body and a response: Pydantic writes Foo-Input and Foo-Output
    def post_foo(body): ...

    post_foo.__annotations__ = {"body": foo}  # a local class, so not as a (postponed) annotation
    demo.post("/foo", response_model=foo)(post_foo)

    @demo.get("/foo-input", response_model=foo_input)
    def get_foo_input(): ...

    names = _schema_names(demo)
    assert module_qualified(names) == ["app__api__admin__App", "app__api__developer__App"]
    assert ["Foo-Input", "FooInput"] in same_type_name(names)
