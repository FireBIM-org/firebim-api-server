"""The generated OpenAPI spec is self-consistent: firebim-webapp generates its API client from it."""

import json
import re

from app.main import app

REF = re.compile(r'"\$ref": "#/components/schemas/([^"]+)"')


def test_every_schema_reference_resolves():
    spec = app.openapi()
    schemas = spec["components"]["schemas"]
    missing = sorted({name for name in REF.findall(json.dumps(spec)) if name not in schemas})
    assert missing == []


def test_lexicon_profile_routes_document_their_request_body():
    paths = app.openapi()["paths"]
    for path, method, title in [
        ("/lexicon/profiles", "post", "LexiconProfileCreateRequest"),
        ("/lexicon/profiles/{profile_id}", "put", "LexiconProfileUpdateRequest"),
    ]:
        body = paths[path][method]["requestBody"]
        assert body["content"]["application/json"]["schema"]["title"] == title
