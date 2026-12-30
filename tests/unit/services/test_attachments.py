from unittest.mock import Mock

import httpx
import pytest

from gitcode_cli.client import GitCodeClient
from gitcode_cli.errors import APIError, GCError
from gitcode_cli.services import attachments
from gitcode_cli.services.attachments import attach_files

TOKEN = "synthetic-secret"
ROOT = "https://api.atomgit.com/org/demo/attachment/"


def test_live_shape_raw_attachment_is_bound_to_repository():
    from gitcode_cli.services.attachments import _destination

    path = "uploads/11111111-2222-3333-4444-555555555555/smoke.txt"
    url = f"https://raw.gitcode.com/org/demo/attachment/{path}"
    data = {"success": True, "path": path, "full_path": url}
    assert _destination(data, "org", "demo") == url
    with pytest.raises(ValueError):
        _destination(data, "org", "different")


@pytest.fixture
def file_path(tmp_path):
    path = tmp_path / "a[b].txt"
    path.write_bytes(b"example")
    return str(path)


def test_upload_snapshot_and_markdown(file_path, tmp_path, caplog):
    second = tmp_path / "second.txt"
    second.write_bytes(b"original")
    requests = []

    def handle(request):
        requests.append(request)
        assert request.method == "POST"
        assert str(request.url) == f"https://api.gitcode.com/api/v5/repos/org/demo/file/upload?access_token={TOKEN}"
        assert request.headers["content-type"].startswith("multipart/form-data; boundary=")
        assert "cookie" not in request.headers
        assert str(tmp_path).encode() not in request.content
        if len(requests) == 1:
            assert b'name="file"; filename="a[b].txt"' in request.content
            assert b"example" in request.content
            second.write_bytes(b"changed")
            path = "uploads/id/a (1).txt"
            return httpx.Response(200, json={"success": True, "path": path, "full_path": ROOT + path})
        assert b"original" in request.content
        return httpx.Response(200, json={"success": True, "path": "uploads/id/b.txt", "full_path": None})

    caplog.set_level("INFO", logger="httpx")
    client = GitCodeClient(TOKEN, transport=httpx.MockTransport(handle))
    result = attach_files(client, "org", "demo", "body", (file_path, str(second)))
    assert result == (
        "body\n\n"
        rf"[a\[b\].txt]({ROOT}uploads/id/a%20%281%29.txt)"
        "\n\n[second.txt](https://api.gitcode.com/org/demo/attachment/uploads/id/b.txt)"
    )
    assert TOKEN not in caplog.text
    assert len(requests) == 2


def test_preflight_all_files(file_path, tmp_path, monkeypatch):
    client = Mock()
    assert attach_files(client, "org", "demo", "unchanged", ()) == "unchanged"
    empty = tmp_path / "empty"
    empty.touch()
    large = tmp_path / "large"
    with large.open("wb") as stream:
        stream.truncate(20 * 1024 * 1024 + 1)
    for path in (tmp_path, tmp_path / "missing", empty, large):
        with pytest.raises(GCError):
            attach_files(client, "org", "demo", "", (file_path, str(path)))
    with pytest.raises(GCError):
        attach_files(client, "org", "demo", "", (file_path,) * 11)
    monkeypatch.setattr(attachments, "MAX_TOTAL_BYTES", 13)
    with pytest.raises(GCError):
        attach_files(client, "org", "demo", "", (file_path, file_path))
    client.upload_attachment.assert_not_called()


@pytest.mark.parametrize(
    "payload",
    [
        None,
        {"success": 1, "path": "uploads/id/file"},
        {"success": True, "path": None, "full_path": None},
        {"success": True, "path": "uploads/id/a", "full_path": ROOT + "uploads/id/b"},
        *[
            {"success": True, "full_path": url}
            for url in (
                "https://evil.invalid/org/demo/attachment/uploads/id/file",
                "https://user@api.atomgit.com/org/demo/attachment/uploads/id/file",
                ROOT.replace("https:", "http:") + "uploads/id/file",
                ROOT.replace("demo", "other") + "uploads/id/file",
                ROOT + "uploads/%2e%2e/file",
                ROOT + "uploads/id/%252f",
                ROOT + "uploads/id/file?access_token=secret",
                ROOT + "uploads/id/file#fragment",
                ROOT + "uploads/id/file\n",
                ROOT + "uploads/id/synthetic%2Dsecret",
            )
        ],
    ],
)
def test_invalid_second_response_stops_batch(payload, file_path):
    handler = Mock(
        side_effect=[
            httpx.Response(200, json={"success": True, "path": "uploads/a"}),
            httpx.Response(200, json=payload),
        ]
    )
    client = GitCodeClient(TOKEN, transport=httpx.MockTransport(handler))
    with pytest.raises(APIError, match="1/3 uploads confirmed") as error:
        attach_files(client, "org", "demo", "", (file_path,) * 3)
    assert handler.call_count == 2
    assert TOKEN not in str(error.value)


@pytest.mark.parametrize(
    "failure",
    [
        httpx.Response(307, headers={"Location": "https://evil.invalid"}, text=TOKEN),
        httpx.Response(403, text=TOKEN),
        httpx.Response(200, text=TOKEN),
        httpx.Response(200, content=b" " * 65536 + b'{"success":true,"path":"uploads/a"}'),
        httpx.ConnectError(TOKEN),
    ],
)
def test_transport_failure_is_private_and_never_retried(failure, file_path):
    handler = Mock(side_effect=[failure])
    client = GitCodeClient(TOKEN, transport=httpx.MockTransport(handler))
    with pytest.raises(APIError, match="0/1 uploads confirmed") as error:
        attach_files(client, "org", "demo", "", (file_path,))
    assert handler.call_count == 1
    assert TOKEN not in str(error.value)


def test_reject_unsafe_route(file_path):
    handler = Mock()
    client = GitCodeClient(TOKEN, transport=httpx.MockTransport(handler))
    with pytest.raises(GCError):
        attach_files(client, "../org", "demo", "", (file_path,))
    client.base_url = "https://evil.invalid/"
    with pytest.raises(GCError):
        attach_files(client, "org", "demo", "", (file_path,))
    handler.assert_not_called()
