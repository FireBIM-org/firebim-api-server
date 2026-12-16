"""GET /demo/approved: the demonstration of the approval-tier scope."""

from app.main import app
from tests.auth_helpers import as_principal, make_principal


def test_approved_demo_needs_the_approval_scope(client, test_user):
    as_principal(app, make_principal(test_user, client_id="app-approved", scopes={"demo:approved"}))
    response = client.get("/demo/approved")
    assert response.status_code == 200
    assert response.json() == {"message": "This token holds demo:approved.", "client_id": "app-approved"}

    as_principal(app, make_principal(test_user, client_id="app-unapproved", scopes={"models:read"}))
    response = client.get("/demo/approved")
    assert response.status_code == 403
    assert response.json()["code"] == "INSUFFICIENT_SCOPE"
    assert 'scope="demo:approved"' in response.headers["www-authenticate"]
