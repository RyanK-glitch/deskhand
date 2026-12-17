"""Email through Gmail, with a saved address book. Every send waits for the user's approval."""

import json
import mimetypes
import re
import smtplib
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Annotated

from pydantic import Field

from .. import secrets
from ..config import settings
from ..registry import Context, ToolError, tool
from .files import OPENABLE, find_file

EMAIL = re.compile(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+")


def load_contacts() -> dict[str, str | list[str]]:
    """contacts.json: {"name": "addr@x.com", "group": ["name", "addr@y.com"]}"""
    if not settings.contacts_file.exists():
        return {}
    try:
        return {k.lower(): v for k, v in json.loads(settings.contacts_file.read_text()).items()}
    except (json.JSONDecodeError, AttributeError) as e:
        raise ToolError(f"contacts.json is not valid: {e}") from None


def resolve(items: list[str], contacts: dict, _path: tuple = ()) -> list[str]:
    """Turn names, groups and addresses into unique addresses, or say exactly which entry is wrong."""
    out: list[str] = []
    for item in (i.strip() for i in items):
        key = item.lower()
        if EMAIL.fullmatch(item):
            out.append(item)
        elif key in contacts and key not in _path:
            value = contacts[key]
            out += resolve([value] if isinstance(value, str) else value, contacts, (*_path, key))
        else:
            where = f" (listed in group '{_path[-1]}')" if _path else ""
            raise ToolError(f"unknown contact '{item}'{where}. Saved contacts: {', '.join(sorted(contacts)) or 'none'}")
    return list(dict.fromkeys(out))


def _draft(args: dict) -> dict:
    contacts = load_contacts()
    to = resolve(args.get("to") or [], contacts)
    if not to:
        raise ToolError("no recipients")
    return {"to": to, "cc": resolve(args.get("cc") or [], contacts),
            "files": [find_file(f, OPENABLE) for f in args.get("attachments") or []]}


def _preview(args: dict, ctx: Context) -> str:
    d = _draft(args)
    lines = [f"To: {', '.join(d['to'])}"]
    if d["cc"]:
        lines.append(f"Cc: {', '.join(d['cc'])}")
    lines.append(f"Subject: {args.get('subject', '')}")
    if d["files"]:
        lines.append(f"Attached: {', '.join(f.name for f in d['files'])}")
    return "\n".join(lines) + f"\n\n{args.get('body', '')}"


@tool(effect="act", toolset="mail", egress=True, preview=_preview,
      keywords="email mail send message write to attach gmail tell let know")
def send_email(
    to: Annotated[list[str], Field(description="Recipient email addresses or saved contact names", min_length=1)],
    subject: str,
    body: str,
    cc: list[str] | None = None,
    attachments: Annotated[list[str] | None, Field(description="Names of files to attach")] = None,
):
    """Send an email."""
    d = _draft({"to": to, "cc": cc, "attachments": attachments})
    sender, password = secrets.get("GMAIL_ADDRESS"), secrets.get("GMAIL_APP_PASSWORD")
    if not sender or not password:
        raise ToolError("email is not set up. Run: deskhand setup-email")
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, ", ".join(d["to"]), re.sub(r"[\r\n]+", " ", subject)
    if d["cc"]:
        msg["Cc"] = ", ".join(d["cc"])
    msg["Message-ID"] = make_msgid(domain="deskhand.local")
    msg.set_content(body)
    for f in d["files"]:
        main, sub = (mimetypes.guess_type(f.name)[0] or "application/octet-stream").split("/")
        msg.add_attachment(f.read_bytes(), maintype=main, subtype=sub, filename=f.name)
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(sender, password.replace(" ", ""))
            s.send_message(msg)
    except smtplib.SMTPServerDisconnected:  # Gmail also does this when the account name is wrong
        raise ToolError("Gmail closed the connection. Check the address and App Password.") from None
    except smtplib.SMTPAuthenticationError:
        raise ToolError("Gmail rejected the login. Create a new App Password.") from None
    except (smtplib.SMTPException, OSError) as e:
        raise ToolError(f"could not send: {type(e).__name__}") from None
    return {"status": "sent", "to": d["to"], "cc": d["cc"], "attachments": [f.name for f in d["files"]]}


@tool(toolset="mail", private=True, keywords="contact address email of who is saved contacts address book")
def lookup_contact(name: str):
    """Look up a saved contact's email address."""
    contacts = load_contacts()
    hits = {k: v for k, v in contacts.items() if name.lower() in k}
    if not hits:
        raise ToolError(f"no contact matches '{name}'. Saved contacts: {', '.join(sorted(contacts)) or 'none'}")
    return {"contacts": hits}
