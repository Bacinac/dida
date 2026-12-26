import ast
from pathlib import Path
from typing import Any


def _unanswered():
    source = ast.parse((Path(__file__).parents[1] / "scripts/record-demo-api.py").read_text())
    function = next(
        node
        for node in source.body
        if isinstance(node, ast.FunctionDef) and node.name == "unanswered"
    )
    namespace: dict[str, Any] = {}
    exec(compile(ast.Module(body=[function], type_ignores=[]), "unanswered", "exec"), namespace)
    return namespace["unanswered"]


def test_a_call_that_only_failed_is_replayed_as_its_failure():
    unanswered = _unanswered()
    survey = {"status": 409, "body": {"detail": "read-only grant"}}
    errors = {
        "/contacts/upkeep/survey": survey,
        "/auth/me": {"status": 401, "body": None},
        "/harmony/hub/status": {"status": 401, "body": {"detail": "hub refused"}},
    }
    fixtures = {"/auth/me": {"username": "admin"}, "/contacts/status": {"source": "google"}}
    assert unanswered(errors, fixtures) == {"/contacts/upkeep/survey": survey}


def test_nothing_failed_records_no_errors():
    assert _unanswered()({}, {"/floors": []}) == {}
