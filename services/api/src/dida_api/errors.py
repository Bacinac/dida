"""A refusal as data: a stable code and the values of its sentence.

The api never words a refusal. The body is `{"detail": <code>, "params": {…}}`
and the reader's language comes from the UI catalogue, key `err.<code>`
(ui/src/lib/i18n). A sentence somebody else wrote (an adapter, the hub, a
validator in core) travels as the param `detail`, which the UI passes through
the translations table. tests/test_refusals.py fails on a refusal without a
code, and on a code without its words in both languages.
"""

from typing import override

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse


class Refusal(HTTPException):
    def __init__(
        self, status: int, code: str, /, *, headers: dict[str, str] | None = None, **params
    ) -> None:
        super().__init__(status, code, headers)
        self.code = code
        self.params = {
            k: v if isinstance(v, str | int | float | bool) else str(v) for k, v in params.items()
        }

    @override
    def __str__(self) -> str:
        # for a reader with no catalogue: a log line, the assistant's model
        return str(self.params.get("detail") or self.code)


async def _refused(_request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, Refusal):  # the app hands this handler nothing else
        raise exc
    return JSONResponse(
        {"detail": exc.code, "params": exc.params}, status_code=exc.status_code, headers=exc.headers
    )


def install(app: FastAPI) -> None:
    app.add_exception_handler(Refusal, _refused)
