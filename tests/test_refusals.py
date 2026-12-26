"""The api refuses with a code, never with a sentence (dida_api/errors.py).

Read from the source, no Postgres and no bus: every `HTTPException(…)` in the api
is a refusal worded in the api itself and fails here, and every `Refusal(…)` must
name a literal code whose words stand in both UI catalogues with exactly the
placeholders the call passes. Runs in the api image.
"""

import ast
import re
from pathlib import Path

from dida_api.errors import Refusal, install
from fastapi import FastAPI
from fastapi.testclient import TestClient

API = Path("services/api/src/dida_api")
I18N = Path("ui/src/lib/i18n")
CODE = re.compile(r"[a-z0-9_]+(\.[a-z0-9_]+)*")
_ROW = re.compile(r"^\t'err\.([^']+)': '((?:[^'\\]|\\.)*)',$", re.M)


def catalogue(lang: str) -> dict[str, str]:
    return dict(_ROW.findall((I18N / f"{lang}.ts").read_text()))


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{(\w+)\}", text))


def _name(call: ast.Call) -> str:
    return str(getattr(call.func, "id", getattr(call.func, "attr", "")))


def worded(source: str) -> list[int]:
    """Lines that build an HTTPException: a refusal with words instead of a code."""
    return sorted(
        n.lineno
        for n in ast.walk(ast.parse(source))
        if isinstance(n, ast.Call) and _name(n) == "HTTPException"
    )


def refusals(source: str) -> list[tuple[int, str | None, set[str] | None]]:
    """(line, code, params) of every Refusal built; the code is None when it is not
    a literal, the params None when they cannot be read from the call."""
    out: list[tuple[int, str | None, set[str] | None]] = []
    for n in ast.walk(ast.parse(source)):
        if not (isinstance(n, ast.Call) and _name(n) == "Refusal"):
            continue
        code = n.args[1] if len(n.args) == 2 else None
        literal = (
            code.value if isinstance(code, ast.Constant) and isinstance(code.value, str) else None
        )
        names = (
            None
            if any(k.arg is None for k in n.keywords)
            else {k.arg for k in n.keywords if k.arg is not None} - {"headers"}
        )
        out.append((n.lineno, literal, names))
    return out


def _sources() -> list[tuple[Path, str]]:
    found = [(p, p.read_text()) for p in sorted(API.rglob("*.py")) if p.name != "errors.py"]
    assert len(found) > 40, "the api's source is not where this test looks for it"
    return found


def test_the_reader_of_the_source_sees_a_sentence_and_a_code():
    # the check below can only fail if this does: a sentence in any of its shapes
    assert worded('raise HTTPException(404, "entity not found")') == [1]
    assert worded("x = HTTPException(status_code=400, detail=str(exc))") == [1]
    assert worded('raise fastapi.HTTPException(404, f"no {x}")') == [1]
    assert (
        worded(
            'raise Refusal(404, "entity.not_found")\nexcept HTTPException:\n  pass'.replace(
                "\nexcept", "\ntry:\n  pass\nexcept"
            )
        )
        == []
    )
    assert refusals('raise Refusal(404, "a.b", headers=h, name=n)') == [(1, "a.b", {"name"})]
    assert refusals("raise Refusal(404, code)")[0][1] is None
    assert refusals('raise Refusal(404, "a.b", **params)')[0][2] is None


def test_no_refusal_is_worded_in_the_api():
    found = [f"{p}:{line}" for p, src in _sources() for line in worded(src)]
    assert not found, (
        "an HTTPException carries a sentence; raise Refusal(status, code, **params): "
        + ", ".join(found)
    )


def test_every_refusal_has_its_words_in_both_languages_with_the_same_placeholders():
    en, hr = catalogue("en"), catalogue("hr")
    assert len(en) > 200 and len(hr) > 200, "the err.* block was not read from the catalogues"
    wrong, used = [], set()
    for p, src in _sources():
        for line, code, names in refusals(src):
            at = f"{p}:{line}"
            if code is None or not CODE.fullmatch(code):
                wrong.append(f"{at}: the code is not a literal like area.reason")
            elif names is None:
                wrong.append(f"{at}: the params are not named in the call")
            elif code not in en or code not in hr:
                wrong.append(
                    f"{at}: err.{code} is missing from {'en' if code not in en else 'hr'}.ts"
                )
            elif not (placeholders(en[code]) == placeholders(hr[code]) == names):
                wrong.append(
                    f"{at}: err.{code} en {sorted(placeholders(en[code]))}, "
                    f"hr {sorted(placeholders(hr[code]))}, call {sorted(names)}"
                )
            else:
                used.add(code)
    assert len(used) > 200, "the refusals were not read from the api's source"
    assert not wrong, "\n".join(wrong)
    unused = (set(en) | set(hr)) - used
    assert not unused, f"err.* words no refusal uses: {sorted(unused)}"


def test_a_refusal_answers_with_its_code_and_values():
    app = FastAPI()
    install(app)

    @app.get("/x")
    async def x():
        raise Refusal(429, "rate.limited", headers={"Retry-After": "15"}, status=502, net=Path("x"))

    r = TestClient(app).get("/x")
    assert r.status_code == 429 and r.headers["retry-after"] == "15"
    assert r.json() == {"detail": "rate.limited", "params": {"status": 502, "net": "x"}}
