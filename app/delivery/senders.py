"""Envío de informes por los distintos canales."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import ipaddress
import json
import socket
import time
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any
from urllib.parse import urlsplit

import httpx

from app.config import Settings
from app.delivery.channels import (
    Channel,
    EmailChannel,
    GitHubIssueChannel,
    GitHubReleaseChannel,
    SlackChannel,
    WebhookChannel,
)
from app.github.client import GitHubClient
from app.github.validation import parse_full_name


class DeliveryError(RuntimeError):
    pass


@dataclass
class DeliveryPayload:
    run_id: str
    kind: str
    title: str
    summary: str
    report_url: str
    links: dict[str, str] = field(default_factory=dict)
    attachments: dict[str, tuple[str, bytes, str]] = field(default_factory=dict)  # fmt -> (name, data, mime)

    def as_json(self) -> dict[str, Any]:
        return {
            "event": "report.completed",
            "run_id": self.run_id,
            "kind": self.kind,
            "title": self.title,
            "summary": self.summary,
            "report_url": self.report_url,
            "artifacts": [{"format": fmt, "url": url} for fmt, url in self.links.items()],
        }

    def as_markdown(self) -> str:
        links = " · ".join(f"[{fmt.upper()}]({url})" for fmt, url in self.links.items())
        parts = [f"### {self.title}", "", self.summary, "", f"[Ver en RepoPulse]({self.report_url})"]
        if links:
            parts += ["", f"Descargas (enlaces temporales): {links}"]
        return "\n".join(parts)


# ------------------------------------------------------------- anti-SSRF
# Prefijos IPv6 que transportan una IPv4 incrustada en sus 32 bits bajos. Una red
# con NAT64 (p. ej. subredes solo-IPv6 en la nube con DNS64) traduce
# 64:ff9b::a9fe:a9fe a 169.254.169.254, y ``ipaddress`` considera esa dirección
# "global": hay que juzgar la IPv4 que lleva dentro.
_EMBEDDED_IPV4_NETS = (
    ipaddress.ip_network("64:ff9b::/96"),  # NAT64 bien conocido (RFC 6052)
    ipaddress.ip_network("64:ff9b:1::/48"),  # NAT64 de uso local (RFC 8215)
    ipaddress.ip_network("::/96"),  # IPv4-compatible (obsoleto, RFC 4291)
)


def _is_public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if not address.is_global or address.is_multicast:
        return False
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            return _is_public(address.ipv4_mapped)
        for net in _EMBEDDED_IPV4_NETS:
            if address in net:
                return _is_public(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return True


async def ensure_public_destination(url: str, *, allow_private: bool) -> str | None:
    """Rechaza destinos a redes privadas, loopback, link-local o metadatos cloud.

    Devuelve la IP comprobada (``None`` con ``allow_private``) para que el envío se
    conecte exactamente a ella: si el cliente HTTP volviera a resolver el nombre,
    un DNS con TTL 0 podría contestar una IP pública a esta comprobación y
    127.0.0.1 o 169.254.169.254 a la conexión (DNS rebinding).
    """
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise DeliveryError("URL de destino no válida")
    if allow_private:
        return None
    if parts.scheme != "https":
        raise DeliveryError("Solo se permiten destinos HTTPS")
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(
            parts.hostname, parts.port or 443, type=socket.SOCK_STREAM
        )
    except socket.gaierror as exc:
        raise DeliveryError(f"No se pudo resolver {parts.hostname}") from exc
    addresses = [ipaddress.ip_address(str(info[4][0]).split("%", 1)[0]) for info in infos]
    if not addresses or not all(_is_public(address) for address in addresses):
        raise DeliveryError(f"Destino no permitido (red no pública): {parts.hostname}")
    return str(addresses[0])


def pinned_target(url: str, address: str | None) -> tuple[str, dict[str, str], dict[str, Any]]:
    """URL, cabeceras y extensiones httpx para conectar a ``address`` sin perder TLS.

    La URL apunta a la IP ya validada; ``Host`` conserva el nombre original y la
    extensión ``sni_hostname`` hace que el handshake TLS envíe y verifique el
    certificado contra ese nombre, no contra la IP.
    """
    if address is None:
        return url, {}, {}
    parts = urlsplit(url)
    hostname = parts.hostname or ""
    literal = f"[{address}]" if ":" in address else address
    netloc = f"{literal}:{parts.port}" if parts.port else literal
    host_header = f"{hostname}:{parts.port}" if parts.port else hostname
    return parts._replace(netloc=netloc).geturl(), {"Host": host_header}, {"sni_hostname": hostname}


def sign_body(secret: str, timestamp: str, body: bytes) -> str:
    mac = hmac.new(secret.encode(), timestamp.encode() + b"." + body, hashlib.sha256).hexdigest()
    return f"sha256={mac}"


# ---------------------------------------------------------------- envíos
async def send_webhook(
    channel: WebhookChannel, payload: DeliveryPayload, *, settings: Settings, transport: Any = None
) -> str:
    address = await ensure_public_destination(channel.url, allow_private=settings.webhook_allow_private)
    target, pin_headers, extensions = pinned_target(channel.url, address)
    body = json.dumps(payload.as_json(), ensure_ascii=False).encode()
    timestamp = str(int(time.time()))
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "RepoPulse-Webhook/1",
        "X-RepoPulse-Event": "report.completed",
        "X-RepoPulse-Timestamp": timestamp,
        "X-RepoPulse-Delivery": payload.run_id,
    }
    if channel.secret:
        headers["X-RepoPulse-Signature"] = sign_body(channel.secret, timestamp, body)
    headers.update(pin_headers)
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, transport=transport) as client:
        resp = await client.post(target, content=body, headers=headers, extensions=extensions)
    if not 200 <= resp.status_code < 300:
        raise DeliveryError(f"El webhook respondió {resp.status_code}")
    return f"HTTP {resp.status_code}"


async def send_slack(channel: SlackChannel, payload: DeliveryPayload, *, transport: Any = None) -> str:
    links = " · ".join(f"<{url}|{fmt.upper()}>" for fmt, url in payload.links.items())
    text = f"*{payload.title}*\n{payload.summary}\n<{payload.report_url}|Ver en RepoPulse>"
    if links:
        text += f"\nDescargas: {links}"
    body = {"text": text[:3000], "unfurl_links": False}
    async with httpx.AsyncClient(timeout=10, follow_redirects=False, transport=transport) as client:
        resp = await client.post(channel.webhook_url, json=body)
    if resp.status_code != 200:
        raise DeliveryError(f"Slack respondió {resp.status_code}: {resp.text[:100]}")
    return "ok"


def build_email(channel: EmailChannel, payload: DeliveryPayload, *, sender: str) -> EmailMessage:
    message = EmailMessage()
    message["Subject"] = f"[RepoPulse] {payload.title}"[:200]
    message["From"] = sender
    message["To"] = ", ".join(channel.to)
    links = "\n".join(f"- {fmt.upper()}: {url}" for fmt, url in payload.links.items())
    message.set_content(
        f"{payload.title}\n\n{payload.summary}\n\nVer en RepoPulse: {payload.report_url}\n"
        + (f"\nDescargas (enlaces temporales):\n{links}\n" if links else "")
    )
    for fmt in channel.attach:
        if fmt in payload.attachments:
            name, data, mime = payload.attachments[fmt]
            maintype, subtype = mime.split(";")[0].split("/", 1)
            message.add_attachment(data, maintype=maintype, subtype=subtype, filename=name)
    return message


async def send_email(channel: EmailChannel, payload: DeliveryPayload, *, settings: Settings) -> str:
    import aiosmtplib

    if not settings.smtp_host:
        raise DeliveryError("SMTP no configurado (SMTP_HOST)")
    message = build_email(channel, payload, sender=settings.smtp_from)
    password = settings.smtp_password.get_secret_value() if settings.smtp_password else None
    try:
        await aiosmtplib.send(
            message,
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username or None,
            password=password,
            start_tls=settings.smtp_starttls and not settings.smtp_ssl,
            use_tls=settings.smtp_ssl,
            timeout=20,
        )
    except (aiosmtplib.SMTPException, OSError) as exc:
        raise DeliveryError(f"Error SMTP: {exc}") from exc
    return f"{len(channel.to)} destinatario(s)"


async def send_github_issue(
    channel: GitHubIssueChannel, payload: DeliveryPayload, *, gh: GitHubClient
) -> str:
    owner, repo = parse_full_name(channel.repository)
    comment = await gh.create_issue_comment(owner, repo, channel.issue_number, payload.as_markdown())
    return str(comment.get("html_url") or "comentario creado")


async def send_github_release(
    channel: GitHubReleaseChannel, payload: DeliveryPayload, *, gh: GitHubClient
) -> str:
    owner, repo = parse_full_name(channel.repository)
    uploaded = []
    for fmt in channel.formats:
        if fmt not in payload.attachments:
            continue
        name, data, mime = payload.attachments[fmt]
        asset = await gh.upload_release_asset(owner, repo, channel.tag, name, data, mime.split(";")[0])
        uploaded.append(str(asset.get("name") or name))
    if not uploaded:
        raise DeliveryError("No hay artefactos con los formatos pedidos para subir a la release")
    return ", ".join(uploaded)


async def send(
    channel: Channel, payload: DeliveryPayload, *, settings: Settings, gh: GitHubClient, transport: Any = None
) -> str:
    if isinstance(channel, WebhookChannel):
        return await send_webhook(channel, payload, settings=settings, transport=transport)
    if isinstance(channel, SlackChannel):
        return await send_slack(channel, payload, transport=transport)
    if isinstance(channel, EmailChannel):
        return await send_email(channel, payload, settings=settings)
    if isinstance(channel, GitHubIssueChannel):
        return await send_github_issue(channel, payload, gh=gh)
    return await send_github_release(channel, payload, gh=gh)
