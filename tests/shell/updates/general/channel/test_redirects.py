"""Exercise the upgrader's urllib redirect chain without network access."""

import hashlib
import io
import urllib.request
from email.message import Message
from pathlib import Path
from urllib.response import addinfourl

import pytest

from mobe.core.app.updates import channel


@pytest.mark.parametrize("resource", ["SHA256SUMS", "SHA256SUMS.v2", "wheel"])
@pytest.mark.parametrize(
    ("destination", "allowed"),
    [
        ("/final", True),
        ("https://CHANNEL.example:443/final", True),
        ("https://mirror.example/final", False),
        ("https://channel.example:8443/final", False),
        ("http://channel.example/final", False),
    ],
)
def test_channel_redirects(monkeypatch, tmp_path: Path, resource, destination, allowed):
    base = "https://channel.example"
    name = "mobe-1.0-py3-none-win_amd64.whl"
    body = b"wheel bytes"
    digest = hashlib.sha256(body).hexdigest()
    path = name if resource == "wheel" else resource
    initial = f"{base}/wheel/stable/{path}"
    requests = []

    def respond(handler, request):
        url = request.full_url
        requests.append(url)
        headers = Message()
        if url == initial:
            headers["Location"] = "/intermediate"
        elif url == base + "/intermediate":
            headers["Location"] = destination
        data = body if resource == "wheel" else f"{digest}  {name}\n".encode()
        response = addinfourl(io.BytesIO(data), headers, url, 302 if "Location" in headers else 200)
        response.msg = "Found" if response.code == 302 else "OK"
        return response

    monkeypatch.setattr(urllib.request.HTTPHandler, "http_open", respond)
    monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", respond)

    def download():
        if resource == "wheel":
            wheel = channel.ChannelWheel("stable", initial, name, digest, "1.0")
            return channel.download_wheel(wheel, tmp_path).read_bytes()
        system = "Windows" if resource == "SHA256SUMS.v2" else "Linux"
        return channel.fetch_manifest("stable", environ={"MOBE_DL_BASE": base}, system=system)

    if allowed:
        assert download() == (body if resource == "wheel" else f"{digest}  {name}\n")
        assert requests == [initial, base + "/intermediate", urllib.parse.urljoin(base, destination)]
    else:
        with pytest.raises(channel.UpdateProbeError, match="redirect"):
            download()
        assert requests == [initial, base + "/intermediate"]
        assert list(tmp_path.iterdir()) == []
