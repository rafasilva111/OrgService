"""Email: EML with the standard library, Outlook MSG with extract-msg."""

from __future__ import annotations

import email
from email import policy
from pathlib import Path

from file_reader_service.core.base import BaseReader, ReadContext
from file_reader_service.core.exceptions import CorruptedFile, FileReaderError
from file_reader_service.core.models import Attachment, FileResult
from file_reader_service.core.registry import register_reader
from file_reader_service.readers.html import html_to_text


def attach(
    result: FileResult, name: str, data: bytes, mime_type: str, context: ReadContext
) -> None:
    """Add an attachment; read it too when ``recurse`` (depth-limited)."""
    limits = context.limits
    keep = data if len(data) <= limits.max_member_bytes else None
    item = Attachment(name=name, size=len(data), mime_type=mime_type, data=keep)
    if keep is None:
        result.warnings.append(
            f"{name}: {len(data)} bytes, larger than max_member_bytes; its content was not kept."
        )
    elif context.recurse:
        if context.depth + 1 > limits.max_depth:
            result.warnings.append(f"{name}: not read, nesting deeper than {limits.max_depth}.")
        else:
            from file_reader_service.facade import FileReader

            try:
                item.result = FileReader.read_bytes(
                    keep, name or "attachment", context=context.nested()
                )
            except FileReaderError as exc:
                item.error = str(exc)
    result.attachments.append(item)


@register_reader
class EmlReader(BaseReader):
    formats = ("eml",)
    extensions = ("eml", "mht", "mhtml")

    def read(self, path: Path, context: ReadContext) -> FileResult:
        result = self.new_result(path, context)
        with path.open("rb") as handle:
            try:
                message = email.message_from_binary_file(handle, policy=policy.default)
            except Exception as exc:
                raise CorruptedFile(f"Cannot parse the email: {exc}") from exc
        if not message.keys():
            raise CorruptedFile(f"{path.name} has no email headers.")
        headers = {
            k.lower(): str(message.get(k, ""))
            for k in ("Subject", "From", "To", "Cc", "Bcc", "Date", "Message-ID", "Reply-To")
            if message.get(k) is not None
        }
        result.metadata.update(headers)

        body = message.get_body(preferencelist=("plain", "html"))
        text = ""
        if body is not None:
            content = body.get_content()
            text = html_to_text(content) if body.get_content_type() == "text/html" else content
        result.content = text.strip()[: context.limits.max_text_chars]

        for part in message.iter_attachments():
            data = part.get_payload(decode=True) or b""
            name = part.get_filename() or f"attachment-{len(result.attachments) + 1}"
            attach(result, name, data, part.get_content_type(), context)
        result.metadata["attachment_count"] = len(result.attachments)
        return result


@register_reader
class MsgReader(BaseReader):
    formats = ("msg",)

    def read(self, path: Path, context: ReadContext) -> FileResult:
        extract_msg = self.require("extract_msg", package="extract-msg", extra="email")
        result = self.new_result(path, context)
        try:
            message = extract_msg.openMsg(str(path))
        except Exception as exc:
            raise CorruptedFile(f"Cannot open the Outlook message: {exc}") from exc
        try:
            meta = {
                "subject": message.subject,
                "from": message.sender,
                "to": message.to,
                "cc": message.cc,
                "date": str(message.date) if message.date else None,
            }
            result.metadata.update({k: v for k, v in meta.items() if v})
            text = message.body or ""
            if not text.strip() and getattr(message, "htmlBody", None):
                html = message.htmlBody
                text = html_to_text(
                    html.decode("utf-8", "replace") if isinstance(html, bytes) else html
                )
            result.content = text.strip()[: context.limits.max_text_chars]
            for item in message.attachments:
                data = item.data if isinstance(item.data, bytes) else b""
                name = item.longFilename or item.shortFilename or "attachment"
                attach(result, name, data, getattr(item, "mimetype", "") or "", context)
            result.metadata["attachment_count"] = len(result.attachments)
        finally:
            message.close()
        return result
