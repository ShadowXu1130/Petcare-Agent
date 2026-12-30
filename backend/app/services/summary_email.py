"""Submit an explicitly approved visit-summary email to a configured SMTP relay."""

import base64
import hashlib
import json
import os
import re
import smtplib
from random import random
from time import sleep
import ssl
from dataclasses import dataclass
from datetime import timezone
from email.message import EmailMessage
from io import BytesIO

from backend.app.observability.traffic import dependency_attempt

from pypdf import PdfReader
from pypdf.errors import PdfReadError

EMAIL_ACTION = "visit_summary_email"
MAX_PDF_BYTES = 8 * 1024 * 1024
MAX_PDF_PAGES = 20
ADDRESS = re.compile(
    r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+"
)


def summary_manifest(summary: dict) -> str:
    snapshot = {
        **summary,
        "start": summary["start"].astimezone(timezone.utc).isoformat(),
        "end": summary["end"].astimezone(timezone.utc).isoformat(),
    }
    serialized = json.dumps(
        snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(serialized.encode()).hexdigest()


def validate_pdf_attachment(
    data: bytes, *, expected_manifest: str | None = None
) -> int:
    """Parse the complete PDF structure and reject encrypted or oversized documents."""
    if len(data) > MAX_PDF_BYTES:
        raise ValueError("PDF exceeds the 8 MB limit")
    try:
        reader = PdfReader(BytesIO(data), strict=True)
        if reader.is_encrypted:
            raise ValueError("Encrypted PDFs are not accepted")
        page_count = len(reader.pages)
        manifest = (reader.metadata or {}).get("/PetCareManifest")
    except (PdfReadError, OSError, ValueError, TypeError) as exc:
        raise ValueError("Invalid PDF structure") from exc
    if not 1 <= page_count <= MAX_PDF_PAGES:
        raise ValueError(f"PDF must contain 1-{MAX_PDF_PAGES} pages")
    if expected_manifest is not None and manifest != expected_manifest:
        raise ValueError("PDF summary manifest does not match the selected records")
    return page_count


class EmailNotSubmitted(OSError):
    """SMTP failed before submission or explicitly rejected the message."""

    def __init__(
        self, message: str, *, phase: str = "submission", retryable: bool = False
    ):
        super().__init__(message)
        self.phase = phase
        self.retryable = retryable


def summary_message_id(operation_id: str) -> str:
    sender = os.getenv("PETCARE_SMTP_FROM", "").strip()
    domain = (
        sender.rsplit("@", 1)[1] if ADDRESS.fullmatch(sender) else "petcare.invalid"
    )
    return f"<{operation_id}@{domain}>"


def temporary_smtp_error(exc: OSError) -> bool:
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        codes = [code for code, _ in exc.recipients.values()]
        return bool(codes) and all(400 <= code < 500 for code in codes)
    if isinstance(exc, smtplib.SMTPResponseException):
        return 400 <= exc.smtp_code < 500
    return isinstance(
        exc, (TimeoutError, ConnectionError, smtplib.SMTPServerDisconnected)
    )


@dataclass(frozen=True)
class SummaryEmailSender:
    host: str
    port: int
    sender: str
    username: str
    password: str

    @classmethod
    def for_household(cls, household_id: str) -> "SummaryEmailSender | None":
        prefix = "PETCARE_SMTP_"
        if os.getenv(prefix + "HOUSEHOLD_ID") != household_id:
            return None
        host, sender, username, password = (
            os.getenv(prefix + name, "")
            for name in ("HOST", "FROM", "USERNAME", "PASSWORD")
        )
        port = int(os.getenv(prefix + "PORT", "465"))
        if (
            not host
            or not ADDRESS.fullmatch(sender)
            or not username
            or not password
            or not 1 <= port <= 65535
        ):
            raise ValueError("Incomplete SMTP configuration")
        return cls(host, port, sender, username, password)

    def send(self, draft: dict, operation_id: str) -> str:
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = draft["recipient"]
        message["Subject"] = draft["subject"]
        message_id = draft.get("message_id") or summary_message_id(operation_id)
        message["Message-ID"] = message_id
        message.set_content(draft["body"])
        message.add_attachment(
            base64.b64decode(draft["pdf_base64"], validate=True),
            maintype="application",
            subtype="pdf",
            filename="visit-summary.pdf",
        )
        for attempt in range(2):
            try:
                self._submit(message, draft["recipient"])
                return message_id
            except EmailNotSubmitted as exc:
                if attempt or not exc.retryable:
                    raise
                sleep(0.2 * random())
        raise AssertionError("unreachable")

    def _submit(self, message: EmailMessage, recipient: str) -> None:
        with dependency_attempt("smtp"):
            try:
                smtp = smtplib.SMTP_SSL(
                    self.host,
                    self.port,
                    timeout=10,
                    context=ssl.create_default_context(),
                )
            except OSError as exc:
                raise EmailNotSubmitted(
                    "Could not connect to the mail server.",
                    phase="connect",
                    retryable=temporary_smtp_error(exc),
                ) from exc
            try:
                try:
                    smtp.login(self.username, self.password)
                except OSError as exc:
                    raise EmailNotSubmitted(
                        "Could not log in to the mail server.",
                        phase="login",
                        retryable=temporary_smtp_error(exc),
                    ) from exc
                try:
                    smtp.send_message(
                        message, from_addr=self.sender, to_addrs=[recipient]
                    )
                except (
                    smtplib.SMTPSenderRefused,
                    smtplib.SMTPRecipientsRefused,
                    smtplib.SMTPDataError,
                ) as exc:
                    raise EmailNotSubmitted(
                        "The mail server refused the message.",
                        retryable=temporary_smtp_error(exc),
                    ) from exc
            finally:
                try:
                    smtp.close()
                except OSError:
                    pass
