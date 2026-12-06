"""Canales de entrega: validación, cifrado, anti-SSRF y envíos."""

from __future__ import annotations

import asyncio
import email
import json

import httpx
import pytest
from aiosmtpd.controller import Controller
from pydantic import ValidationError

from app.auth.security import SecretBox
from app.config import Settings
from app.delivery import senders
from app.delivery.channels import (
    EmailChannel,
    GitHubIssueChannel,
    GitHubReleaseChannel,
    SlackChannel,
    WebhookChannel,
    decrypt_channel,
    describe_channel,
    encrypt_channels,
    parse_channels,
)
from tests.support import make_github

BOX = SecretBox(Settings().fernet_key_bytes())


def payload(**extra) -> senders.DeliveryPayload:
    return senders.DeliveryPayload(
        run_id="r1",
        kind="weekly_activity",
        title="Actividad semanal",
        summary="- todo bien",
        report_url="https://rp.example/reports/r1",
        links={"pdf": "https://files.example/r1.pdf"},
        attachments={"pdf": ("informe.pdf", b"%PDF", "application/pdf")},
        **extra,
    )


def test_validacion_de_canales():
    parsed = parse_channels(
        [
            {"type": "webhook", "url": "https://x.example/h"},
            {"type": "email", "to": ["a@example.com"]},
            {"type": "github_issue", "repository": "octo/demo", "issue_number": 3},
            {"type": "github_release", "repository": "octo/demo", "tag": "v1.0.0"},
            {"type": "slack", "webhook_url": "https://hooks.slack.com/services/T/B/X"},
        ]
    )
    assert [c.type for c in parsed] == ["webhook", "email", "github_issue", "github_release", "slack"]
    for bad in (
        {"type": "webhook", "url": "ftp://x"},
        {"type": "webhook", "url": "https://user:pass@x.example"},
        {"type": "slack", "webhook_url": "https://evil.example"},
        # Un puerto que no es un número fallaba después, al entregar, con el texto del puerto en last_error.
        {"type": "webhook", "url": "https://x.example:tok/h"},
        {"type": "slack", "webhook_url": "https://hooks.slack.com:tok/services/T/B/X"},
        {"type": "email", "to": ["no-es-email"]},
        {"type": "github_issue", "repository": "../x", "issue_number": 1},
        {"type": "github_release", "repository": "o/r", "tag": "../x"},
        {"type": "desconocido"},
    ):
        with pytest.raises(ValidationError):
            parse_channels([bad])


def test_cifrado_y_descripcion():
    stored = encrypt_channels(
        parse_channels(
            [
                {"type": "webhook", "url": "https://x.example/h", "secret": "s"},
                {"type": "slack", "webhook_url": "https://hooks.slack.com/services/T/B/X"},
            ]
        ),
        BOX,
    )
    assert stored[0]["url"].startswith("enc:v1:") and stored[0]["secret"].startswith("enc:v1:")
    assert stored[1]["webhook_url"].startswith("enc:v1:")
    channel = decrypt_channel(stored[0], BOX)
    assert isinstance(channel, WebhookChannel) and channel.secret == "s"
    assert describe_channel(stored[0], BOX) == "webhook → x.example"
    assert describe_channel(stored[1]) == "slack → hooks.slack.com"
    assert describe_channel({"type": "email", "to": ["a@x.es", "b@x.es", "c@x.es", "d@x.es"]}).endswith("…")
    assert (
        describe_channel({"type": "github_issue", "repository": "o/r", "issue_number": 2}) == "github → o/r#2"
    )
    assert "release" in describe_channel({"type": "github_release", "repository": "o/r", "tag": "v1"})
    assert describe_channel({"type": "otro"}) == "otro"


@pytest.mark.parametrize(
    "url", ["https://127.0.0.1/x", "https://localhost/x", "https://10.0.0.5/x", "https://169.254.169.254/"]
)
async def test_anti_ssrf_bloquea_redes_privadas(url):
    with pytest.raises(senders.DeliveryError, match="no permitido"):
        await senders.ensure_public_destination(url, allow_private=False)


async def test_anti_ssrf_otros_casos():
    await senders.ensure_public_destination("http://127.0.0.1/x", allow_private=True)
    with pytest.raises(senders.DeliveryError, match="HTTPS"):
        await senders.ensure_public_destination("http://93.184.216.34/", allow_private=False)
    with pytest.raises(senders.DeliveryError, match="no válida"):
        await senders.ensure_public_destination("file:///etc/passwd", allow_private=False)
    with pytest.raises(senders.DeliveryError, match="resolver"):
        await senders.ensure_public_destination("https://no-existe.invalid/", allow_private=False)
    await senders.ensure_public_destination("https://8.8.8.8/", allow_private=False)


def test_firma_hmac():
    assert senders.sign_body("s", "1", b"{}") == senders.sign_body("s", "1", b"{}")
    assert senders.sign_body("s", "1", b"{}") != senders.sign_body("s", "2", b"{}")


def _transport(status: int, sink: list[httpx.Request]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        sink.append(request)
        return httpx.Response(status, text="ok")

    return httpx.MockTransport(handler)


async def test_webhook_y_slack():
    settings = Settings(webhook_allow_private=True)
    sink: list[httpx.Request] = []
    channel = WebhookChannel(url="https://hooks.example.test/x", secret="s3cr3t")
    await senders.send(channel, payload(), settings=settings, gh=None, transport=_transport(200, sink))  # type: ignore[arg-type]
    body = json.loads(sink[0].content)
    assert body["artifacts"] == [{"format": "pdf", "url": "https://files.example/r1.pdf"}]
    timestamp = sink[0].headers["x-repopulse-timestamp"]
    assert sink[0].headers["x-repopulse-signature"] == senders.sign_body("s3cr3t", timestamp, sink[0].content)
    with pytest.raises(senders.DeliveryError, match="500"):
        await senders.send_webhook(channel, payload(), settings=settings, transport=_transport(500, []))

    slack = SlackChannel(webhook_url="https://hooks.slack.com/services/T/B/X")
    await senders.send(slack, payload(), settings=settings, gh=None, transport=_transport(200, sink))  # type: ignore[arg-type]
    assert "*Actividad semanal*" in json.loads(sink[1].content)["text"]
    with pytest.raises(senders.DeliveryError, match="Slack"):
        await senders.send_slack(slack, payload(), transport=_transport(403, []))


class _Handler:
    def __init__(self) -> None:
        self.messages: list[email.message.Message] = []

    async def handle_DATA(self, server, session, envelope):
        self.messages.append(email.message_from_bytes(envelope.content))
        return "250 OK"


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_email_con_adjunto():
    handler = _Handler()
    port = _free_port()
    controller = Controller(handler, hostname="127.0.0.1", port=port)
    await asyncio.to_thread(controller.start)
    try:
        settings = Settings(smtp_host="127.0.0.1", smtp_port=port, smtp_starttls=False)
        channel = EmailChannel(to=["equipo@example.com"], attach=["pdf"])
        result = await senders.send(channel, payload(), settings=settings, gh=None)  # type: ignore[arg-type]
    finally:
        await asyncio.to_thread(controller.stop)
    assert result == "1 destinatario(s)"
    msg = handler.messages[0]
    assert msg["Subject"] == "[RepoPulse] Actividad semanal"
    assert [p.get_filename() for p in msg.walk() if p.get_filename()] == ["informe.pdf"]
    with pytest.raises(senders.DeliveryError, match="SMTP no configurado"):
        await senders.send_email(channel, payload(), settings=Settings(smtp_host=None))
    with pytest.raises(senders.DeliveryError, match="SMTP"):
        await senders.send_email(channel, payload(), settings=Settings(smtp_host="127.0.0.1", smtp_port=1))


async def test_github_issue_y_release(fake_github):
    async with make_github() as gh:
        issue = GitHubIssueChannel(repository="octo/demo", issue_number=1)
        url = await senders.send(issue, payload(), settings=Settings(), gh=gh)
        release = GitHubReleaseChannel(repository="octo/demo", tag="v1.1.0", formats=["pdf"])
        assert await senders.send(release, payload(), settings=Settings(), gh=gh) == "informe.pdf"
        with pytest.raises(senders.DeliveryError, match="formatos"):
            await senders.send_github_release(
                GitHubReleaseChannel(repository="octo/demo", tag="v1.1.0", formats=["docx"]), payload(), gh=gh
            )
    assert url.startswith("https://github.com/")
    assert "Actividad semanal" in fake_github.comments[0]["body"]
    assert fake_github.uploads == [("informe.pdf", b"%PDF")]


def _fake_resolver(monkeypatch, *addresses: str) -> None:
    """getaddrinfo de mentira: el nombre resuelve a ``addresses``."""
    loop = asyncio.get_running_loop()

    async def getaddrinfo(host, port, **_kwargs):
        return [(None, None, None, "", (address, port)) for address in addresses]

    monkeypatch.setattr(loop, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize(
    "address",
    [
        "64:ff9b::a9fe:a9fe",  # NAT64 → 169.254.169.254 (metadatos cloud)
        "64:ff9b:1::a00:1",  # NAT64 local → 10.0.0.1
        "::ffff:127.0.0.1",  # IPv4-mapped
        "::7f00:1",  # IPv4-compatible → 127.0.0.1
    ],
)
async def test_anti_ssrf_mira_la_ipv4_incrustada(monkeypatch, address):
    _fake_resolver(monkeypatch, address)
    with pytest.raises(senders.DeliveryError, match="no permitido"):
        await senders.ensure_public_destination("https://hooks.example.test/x", allow_private=False)


async def test_anti_ssrf_rechaza_si_alguna_ip_es_privada(monkeypatch):
    _fake_resolver(monkeypatch, "8.8.8.8", "10.0.0.1")
    with pytest.raises(senders.DeliveryError, match="no permitido"):
        await senders.ensure_public_destination("https://hooks.example.test/x", allow_private=False)


async def test_webhook_se_conecta_a_la_ip_validada(monkeypatch):
    """Sin pinning, httpx volvía a resolver el nombre al conectar: un DNS con TTL 0
    podía dar una IP pública a la comprobación y 127.0.0.1 a la conexión."""
    _fake_resolver(monkeypatch, "93.184.216.34")
    sink: list[httpx.Request] = []
    channel = WebhookChannel(url="https://hooks.example.test:8443/x?a=1", secret="s")
    await senders.send_webhook(
        channel, payload(), settings=Settings(webhook_allow_private=False), transport=_transport(200, sink)
    )
    request = sink[0]
    assert request.url.host == "93.184.216.34"
    assert request.url.port == 8443
    assert request.url.raw_path == b"/x?a=1"
    assert request.headers["host"] == "hooks.example.test:8443"
    assert request.extensions["sni_hostname"] == "hooks.example.test"


def test_pinned_target_ipv6_y_sin_pinning():
    url, headers, extensions = senders.pinned_target("https://h.example/p", "2606:4700::1")
    assert url == "https://[2606:4700::1]/p"
    assert headers == {"Host": "h.example"} and extensions == {"sni_hostname": "h.example"}
    assert senders.pinned_target("http://127.0.0.1/x", None) == ("http://127.0.0.1/x", {}, {})


@pytest.mark.parametrize(
    "raw",
    [
        {"type": "webhook", "url": "enc:v1:no-es-un-token"},
        {"type": "webhook", "url": "enc:http://127.0.0.1/"},
        {"type": "slack", "webhook_url": "enc:https://evil.example/"},
    ],
)
def test_canales_no_aceptan_valores_que_parecen_cifrados(raw):
    """Los validadores dejaban pasar sin comprobar cualquier valor "enc:..."."""
    with pytest.raises(ValidationError):
        parse_channels([raw])


def test_secreto_con_aspecto_cifrado_se_cifra_igualmente():
    stored = encrypt_channels(
        parse_channels([{"type": "webhook", "url": "https://x.example/h", "secret": "enc:v1:mio"}]), BOX
    )
    assert stored[0]["secret"] != "enc:v1:mio"
    channel = decrypt_channel(stored[0], BOX)
    assert isinstance(channel, WebhookChannel) and channel.secret == "enc:v1:mio"
