"""The graphs of IFC models are model data: /graphs lists and serves them only with models:read as well."""

import pytest

from app.api import graphs as graphs_api
from app.main import app
from app.models.models import IfcModel
from tests.auth_helpers import as_principal, make_principal


class Repo:
    """The TTL graph repository: one ordinary graph."""

    def list_graphs(self):
        return [{"graph_uri": "urn:graph:rules-demo", "triple_count": 3, "label": "rules-demo"}]

    def fetch_graph(self, graph_id):
        return f"urn:graph:{graph_id}", "@prefix ex: <http://example.org/> . ex:a ex:b ex:c ."


@pytest.fixture
def model(session, test_user, monkeypatch):
    monkeypatch.setattr(graphs_api, "repo", Repo())
    monkeypatch.setattr(
        graphs_api.SamplingService, "get_sampled_graph", lambda self, graph_id: {"nodes": [{"id": "wall"}], "edges": []}
    )
    ifc = IfcModel(id="model-1", filename="house.ifc", s3_key="models/model-1/house.ifc", user_id=test_user.id)
    session.add(ifc)
    session.commit()
    return ifc


@pytest.mark.parametrize(
    ("scopes", "listed", "lookup"),
    [
        ({"rules:read"}, ["urn:graph:rules-demo"], 403),
        ({"rules:read", "models:read"}, ["urn:graph:rules-demo", "ifc://model-1"], 200),
    ],
    ids=["rules-only", "rules-and-models"],
)
def test_ifc_graphs_need_models_read(client, test_user, model, scopes, listed, lookup):
    as_principal(app, make_principal(test_user, scopes=scopes))
    response = client.get("/graphs")
    assert response.status_code == 200
    assert response.json()["graph_uris"] == listed
    ifc = client.get("/graphs/model-1")
    assert ifc.status_code == lookup
    if lookup == 403:
        assert ifc.json()["code"] == "INSUFFICIENT_SCOPE"
        assert ifc.headers["www-authenticate"] == 'Bearer error="insufficient_scope", scope="models:read"'
    else:
        assert ifc.json()["nodes"] == [{"id": "wall"}]
    # Ordinary graphs work with rules:read alone.
    assert client.get("/graphs/rules-demo").status_code == 200


@pytest.mark.parametrize("scopes", [{"models:read"}, set()], ids=["models-only", "none"])
def test_graphs_need_rules_read_whatever_else(client, test_user, model, scopes):
    as_principal(app, make_principal(test_user, scopes=scopes))
    assert client.get("/graphs").status_code == 403
    assert client.get("/graphs/model-1").status_code == 403
    assert client.get("/graphs/rules-demo").status_code == 403
