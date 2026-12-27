"""What an AI task answers with, as one pydantic model per task. The provider is sent its JSON
Schema, and whatever the provider made of that, the answer is checked against the same model:
each rule it breaks is one reason the repair is told."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    GetCoreSchemaHandler,
    GetJsonSchemaHandler,
    ValidationError,
)
from pydantic_core import CoreSchema, InitErrorDetails, PydanticCustomError, core_schema

from etsy_listings.core.ai.errors import OutputValidationError


class Answer(BaseModel, json_schema_extra={"additionalProperties": False}):
    """The schema forbids extra fields, but one that comes anyway is not worth the repair."""


def one_line(text: str) -> str:
    return " ".join(text.split())


def not_empty(text: str) -> str:
    if not text:
        raise ValueError("must not be empty")
    return text


Line = Annotated[str, AfterValidator(one_line), AfterValidator(not_empty)]


@dataclass(frozen=True)
class Exactly:
    """How many entries a list has, and whether its text may repeat once read by ``unique_as``.
    Checked beside the entries themselves, because there is one repair and it is told
    everything."""

    count: int
    unique_as: Callable[[str], str] | None = None

    def __get_pydantic_core_schema__(
        self, source: Any, handler: GetCoreSchemaHandler
    ) -> CoreSchema:
        return core_schema.no_info_wrap_validator_function(self._check, handler(source))

    def __get_pydantic_json_schema__(
        self, schema: CoreSchema, handler: GetJsonSchemaHandler
    ) -> dict[str, Any]:
        return {**handler(schema), "minItems": self.count, "maxItems": self.count}

    def _check(self, value: Any, check_entries: core_schema.ValidatorFunctionWrapHandler) -> Any:
        problems = self._problems(value) if isinstance(value, list) else []
        entries = None
        try:
            entries = check_entries(value)
        except ValidationError as error:
            problems += [_problem(_message(e), e["loc"]) for e in error.errors()]
        if problems:
            raise ValidationError.from_exception_data("list", problems)
        return entries

    def _problems(self, value: list[Any]) -> list[InitErrorDetails]:
        problems = []
        if len(value) != self.count:
            problems.append(f"expected exactly {self.count} entries, got {len(value)}")
        if self.unique_as is not None:
            problems += _repeats([self.unique_as(v) for v in value if isinstance(v, str)])
        return [_problem(problem) for problem in problems]


def _repeats(texts: list[str]) -> list[str]:
    first: dict[str, int] = {}
    return [
        f"entries must be unique ignoring case ({text!r} repeats {texts[at]!r})"
        for index, text in enumerate(texts)
        if text and (at := first.setdefault(text.casefold(), index)) != index
    ]


def _problem(message: str, loc: tuple[int | str, ...] = ()) -> InitErrorDetails:
    broken = PydanticCustomError("answer", "{message}", {"message": message})
    return InitErrorDetails(type=broken, loc=loc, input=None)


def _message(error: Any) -> str:
    return str(error["msg"]).removeprefix("Value error, ")


def _reason(error: Any) -> str:
    where = "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in error["loc"])
    return f"{where.removeprefix('.') or 'response'}: {_message(error)}"


def decode[A: Answer](model: type[A], raw_output: str) -> A:
    try:
        return model.model_validate_json(raw_output)
    except ValidationError as error:
        raise OutputValidationError(*map(_reason, error.errors())) from error


_SCHEMA_WORDS = (
    "type",
    "additionalProperties",
    "required",
    "properties",
    "items",
    "minItems",
    "maxItems",
)
"""In the order the prompt shows them: what an answer is before what is in it."""


def response_schema(model: type[Answer]) -> dict[str, Any]:
    """The model's JSON Schema in the plainest form, whole and without titles: not every
    provider follows a reference."""
    schema = model.model_json_schema()
    return _plain(schema, schema.get("$defs", {}))


def _plain(node: dict[str, Any], parts: dict[str, Any]) -> dict[str, Any]:
    if "$ref" in node:
        node = parts[node["$ref"].rpartition("/")[2]]
    if "enum" in node:
        return {"enum": node["enum"]}
    plain = {word: node[word] for word in _SCHEMA_WORDS if word in node}
    if "items" in node:
        plain["items"] = _plain(node["items"], parts)
    if "properties" in node:
        plain["properties"] = {
            name: _plain(value, parts) for name, value in node["properties"].items()
        }
    return plain
