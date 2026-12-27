"""The create-mockup-template-cc1717 skill's `kie.py`: which colours it generates, how it
survives API failures, and how it reports running out of credits."""

from __future__ import annotations

import argparse
import io
import json
import urllib.error
import urllib.request
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from PIL import Image

from tests.support.scripts import SKILLS, load_script

KEY = "secret-key"
RESULT = "https://cdn/result.png"
PROMPT = "Draw it"


@pytest.fixture(scope="module")
def kie() -> ModuleType:
    return load_script(SKILLS / "create-mockup-template-cc1717/kie.py")


def body(data: object, code: int = 200, msg: str = "success") -> bytes:
    return json.dumps({"code": code, "msg": msg, "data": data}).encode()


def finished(result: str) -> bytes:
    return body({"state": "success", "resultJson": result})


LIMITED = body(None, 429, "slow down")
SUCCESS = finished(json.dumps({"resultUrls": [RESULT]}))


def png() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGBA", (8, 8), "red").save(buffer, "PNG")
    return buffer.getvalue()


class FakeApi:
    """Answers each endpoint from its own script of bodies or exceptions; the last entry
    repeats."""

    def __init__(self) -> None:
        self.create: list[bytes | Exception] = [body({"taskId": "t1"})]
        self.record: list[bytes | Exception] = [SUCCESS]
        self.download: list[bytes | Exception] = [png()]
        self.credit: list[bytes | Exception] = [body(1000.0)]
        self.upload: list[bytes | Exception] = [body({"downloadUrl": "https://files/a.png"})]
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request) -> bytes:
        self.requests.append(request)
        routes = {
            "createTask": self.create,
            "recordInfo": self.record,
            "cdn/result": self.download,
            "chat/credit": self.credit,
            "file-stream-upload": self.upload,
        }
        answers = next(found for name, found in routes.items() if name in request.full_url)
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, Exception):
            raise answer
        return answer

    def urls(self, name: str = "") -> list[str]:
        return [r.full_url for r in self.requests if name in r.full_url]


@pytest.fixture(autouse=True)
def api(kie: ModuleType, monkeypatch: pytest.MonkeyPatch) -> FakeApi:
    api = FakeApi()
    monkeypatch.setattr(kie, "fetch", api)
    monkeypatch.setattr(kie, "RETRY_SECONDS", (0, 0))
    monkeypatch.setattr(kie, "POLL_SECONDS", 0)
    monkeypatch.setenv("KIE_API_KEY", KEY)
    return api


@pytest.fixture
def colours(kie: ModuleType, tmp_path: Path) -> Callable[..., None]:
    """``colours`` over a run with briefs for three colours, of which white has its photo."""
    (tmp_path / "briefs").mkdir()
    (tmp_path / "out").mkdir()
    (tmp_path / "source.png").write_bytes(b"source")
    for slug in ("white", "pepper", "red"):
        (tmp_path / "briefs" / f"{slug}.md").write_text(slug, encoding="utf-8")
    (tmp_path / "out" / "white.png").write_bytes(b"done")
    return lambda *slugs: kie.colours(argparse.Namespace(run_dir=str(tmp_path), slugs=list(slugs)))


@pytest.fixture
def generated(kie: ModuleType, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    done: list[str] = []
    monkeypatch.setattr(
        kie, "generate", lambda _url, _brief, output, _key: done.append(output.stem)
    )
    return done


@pytest.fixture
def output(tmp_path: Path) -> Path:
    return tmp_path / "photos" / "generated.png"


@pytest.fixture
def generate(kie: ModuleType, tmp_path: Path, output: Path) -> Callable[[], None]:
    brief = tmp_path / "brief.md"
    brief.write_text(PROMPT, encoding="utf-8")
    return lambda: kie.generate("url", brief, output, KEY)


@pytest.mark.parametrize(("named", "done"), [((), ["pepper", "red"]), (("white",), ["white"])])
def test_colours_generates_those_missing_a_photo_or_those_named(
    colours: Callable[..., None], generated: list[str], named: tuple[str, ...], done: list[str]
) -> None:
    colours(*named)
    assert sorted(generated) == done


@pytest.mark.usefixtures("generated")
def test_nothing_pending_says_so_and_uploads_nothing(
    colours: Callable[..., None], api: FakeApi, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for slug in ("pepper", "red"):
        (tmp_path / "out" / f"{slug}.png").write_bytes(b"done")
    colours()
    assert "Nothing to generate" in capsys.readouterr().out
    assert api.requests == []


def test_too_few_credits_stops_and_lists_what_was_not_generated(
    kie: ModuleType, colours: Callable[..., None], generated: list[str], api: FakeApi
) -> None:
    api.credit = [body(11.0)]
    with pytest.raises(kie.KieError, match=kie.OUT_OF_CREDITS) as raised:
        colours()
    assert "pepper, red" in str(raised.value)
    assert generated == []


@pytest.mark.parametrize(
    ("credits_after", "message"),
    [
        (body(1000.0), "pepper: no connection"),
        (body(0.0), "Kie.ai is out of credits.\npepper: no connection"),
        (body(None, 500, "outage"), "pepper: no connection"),
    ],
    ids=["credits left", "credits ran out mid-run", "a failed balance check"],
)
def test_one_failure_leaves_the_other_colours_generating_and_lists_it(
    kie: ModuleType,
    colours: Callable[..., None],
    api: FakeApi,
    monkeypatch: pytest.MonkeyPatch,
    *,
    credits_after: bytes,
    message: str,
) -> None:
    api.credit = [body(1000.0), credits_after]
    done: list[str] = []

    def flaky(_url: str, _brief: Path, output: Path, _key: str) -> None:
        if output.stem == "pepper":
            raise kie.KieError("no connection")
        done.append(output.stem)

    monkeypatch.setattr(kie, "generate", flaky)
    with pytest.raises(SystemExit) as stopped:
        colours()
    assert stopped.value.code == message
    assert done == ["red"]


def test_a_402_says_out_of_credits_whatever_the_balance(kie: ModuleType, api: FakeApi) -> None:
    api.credit = [body(None, 402, "Insufficient")]
    with pytest.raises(kie.KieError, match=kie.OUT_OF_CREDITS):
        kie.call(f"{kie.API}/chat/credit", KEY)


@pytest.mark.parametrize(
    "answers", [[b"not json"], [body(None)], [LIMITED, LIMITED]], ids=["unreadable", "empty", "429"]
)
def test_a_bad_response_while_polling_is_ridden_out(
    kie: ModuleType, api: FakeApi, answers: list[bytes | Exception]
) -> None:
    api.record = [*answers, SUCCESS]
    assert kie.finished_url("task", KEY) == RESULT


@pytest.mark.parametrize("result", ["{}", '{"resultUrls": []}', "broken"])
def test_a_success_with_no_image_is_a_failure_not_a_crash(
    kie: ModuleType, api: FakeApi, result: str
) -> None:
    api.record = [finished(result)]
    with pytest.raises(kie.KieError, match="no image"):
        kie.finished_url("task", KEY)


def test_a_rate_limited_task_is_created_once_it_gets_through(
    generate: Callable[[], None], api: FakeApi, output: Path
) -> None:
    api.create.insert(0, LIMITED)
    generate()
    assert len(api.urls("createTask")) == 2
    with Image.open(output) as image:
        assert image.mode == "RGB"


def test_a_timed_out_create_is_not_repeated(
    kie: ModuleType, generate: Callable[[], None], api: FakeApi
) -> None:
    api.create = [kie.TransientError("timed out")]
    with pytest.raises(kie.TransientError):
        generate()
    assert len(api.urls("createTask")) == 1


def test_a_download_that_keeps_failing_is_collected_by_a_rerun_without_a_new_task(
    kie: ModuleType, generate: Callable[[], None], api: FakeApi, output: Path
) -> None:
    down = kie.TransientError("truncated")
    api.download = [down, down, down, png()]
    with pytest.raises(kie.TransientError):
        generate()
    assert output.with_suffix(".task").is_file()

    generate()

    assert len(api.urls("createTask")) == 1
    assert output.is_file()
    assert not output.with_suffix(".task").exists()


def test_a_changed_brief_does_not_collect_the_old_task(
    generate: Callable[[], None], api: FakeApi, output: Path
) -> None:
    output.parent.mkdir()
    output.with_suffix(".task").write_text("olddigest old", encoding="utf-8")
    generate()
    assert [url.partition("taskId=")[2] for url in api.urls("recordInfo")] == ["t1"]


def test_a_failed_task_is_forgotten_so_a_rerun_starts_afresh(
    kie: ModuleType, generate: Callable[[], None], api: FakeApi, output: Path
) -> None:
    api.record = [body({"state": "fail", "failCode": "500", "failMsg": "refused"})]
    with pytest.raises(kie.KieError, match="refused"):
        generate()
    assert not output.with_suffix(".task").exists()


def test_regenerating_keeps_the_previous_rounds(generate: Callable[[], None], output: Path) -> None:
    for _ in range(3):
        generate()
    names = sorted(path.name for path in output.parent.iterdir())
    assert names == ["generated-round1.keep", "generated-round2.keep", "generated.png"]


def test_the_prompt_leaves_out_the_note_headings(kie: ModuleType, tmp_path: Path) -> None:
    brief = tmp_path / "brief.md"
    text = "Recolour it.\n\n## Pilot review\n\nKeep the collar ribbed.\n"
    brief.write_text(text, encoding="utf-8")
    assert kie.prompt_text(brief) == "Recolour it.\n\n\nKeep the collar ribbed."


def test_the_task_asks_for_a_2k_image_in_its_model_s_own_fields(
    kie: ModuleType, tmp_path: Path, api: FakeApi
) -> None:
    def asked(images: str | list[str] | None, *ratio: str, **model: Any) -> tuple[str, Any]:
        ticket = tmp_path / f"{len(api.requests)}.task"
        kie.task_for(images, PROMPT, ticket, KEY, *ratio, **model)
        task = json.loads(api.requests[-1].data)
        assert set(task) == {"model", "input"}
        assert (task["input"].pop("prompt"), task["input"].pop("resolution")) == (PROMPT, "2K")
        return task["model"], task["input"]

    png_at = {"output_format": "png"}
    edit = {"image_input": ["url"], "aspect_ratio": "1:1", **png_at}
    assert asked("url") == ("nano-banana-2-1", edit)
    assert asked(None, "4:5") == ("nano-banana-2-1", {"aspect_ratio": "4:5", **png_at})
    gpt = kie.Model("gpt-image-2-image-to-image", "input_urls", output_format=None)
    several = {"input_urls": ["photo", "reference"], "aspect_ratio": "3:4"}
    assert asked(["photo", "reference"], "3:4", model=gpt) == (gpt.slug, several)


def test_a_waiting_task_for_another_model_is_not_collected(
    kie: ModuleType, tmp_path: Path, api: FakeApi
) -> None:
    api.create = [body({"taskId": "t1"}), body({"taskId": "t2"}), body({"taskId": "t3"})]
    ticket = tmp_path / "x.task"
    gpt = kie.Model("gpt-image-2-image-to-image", "input_urls", output_format=None)

    first = kie.task_for("url", PROMPT, ticket, KEY)
    other_model = kie.task_for("url", PROMPT, ticket, KEY, model=gpt)
    collected = kie.task_for("url", PROMPT, ticket, KEY, model=gpt)

    assert (first, other_model, collected) == ("t1", "t2", "t2")


def test_an_upload_sends_the_file_and_returns_its_url(
    kie: ModuleType, tmp_path: Path, api: FakeApi
) -> None:
    photo = tmp_path / "photo.png"
    photo.write_bytes(b"the-bytes")

    assert kie.upload(photo, KEY) == "https://files/a.png"
    [sent] = api.requests
    assert sent.full_url == kie.UPLOAD
    assert sent.get_header("Content-type").startswith("multipart/form-data; boundary=")
    assert b"the-bytes" in sent.data
    assert b'name="uploadPath"' in sent.data


def test_an_http_error_never_shows_the_key(
    kie: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(request: urllib.request.Request, timeout: int) -> None:
        assert timeout
        raise urllib.error.HTTPError(
            request.full_url, 401, "Unauthorized", Message(), io.BytesIO(b"bad key")
        )

    monkeypatch.undo()  # the real fetch
    monkeypatch.setattr(urllib.request, "urlopen", refuse)
    with pytest.raises(kie.KieError) as raised:
        kie.call(f"{kie.API}/chat/credit", KEY)
    assert KEY not in str(raised.value)
    assert "401" in str(raised.value)
