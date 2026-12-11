# Copyright 2021 - 2026 Universität Tübingen, DKFZ, EMBL, and Universität zu Köln
# for the German Human Genome-Phenome Archive (GHGA)
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
"""Contains the concrete implementation of a NotifierPort"""

import html
import logging
from email.message import EmailMessage
from enum import StrEnum
from string import Template
from typing import cast

import idna
from markdown_it import MarkdownIt
from markdown_it.rules_block import StateBlock, lheading, list_block
from markdown_it.rules_core import StateCore
from pydantic import EmailStr, Field
from pydantic_settings import BaseSettings

from ghga_event_schemas import pydantic_ as event_schemas
from ns.ports.inbound.notifier import NotifierPort
from ns.ports.outbound.sms_client import SmsClientPort
from ns.ports.outbound.smtp_client import SmtpClientPort

log = logging.getLogger(__name__)

# markdown-it drops the rest of a body once its nesting limit is reached, so a line
# like "- - - - - - - - - - - -" in a form answer would hide the answers after it.
# Deeper list markers stay text instead.
MAX_LIST_DEPTH = 3

# Body headings rank below the greeting, which the template sets as a heading
HEADING_LEVEL_SHIFT = 2


def _shallow_list(state: StateBlock, start_line: int, end_line: int, silent: bool):
    """Open a list only up to `MAX_LIST_DEPTH` levels deep."""
    # Each list level opens two tokens: the list and its item
    if state.level >= 2 * MAX_LIST_DEPTH:
        return False
    return list_block(state, start_line, end_line, silent)


def _underlined_heading(
    state: StateBlock, start_line: int, end_line: int, silent: bool
):
    """Read a line as a heading only when the next line underlines it.

    The underline must be three or more `-` or `=`, so an answer of "-" below its
    label in a form stays an answer rather than turning the label into a heading.
    """
    next_line = start_line + 1
    if next_line >= end_line or state.sCount[next_line] - state.blkIndent >= 4:
        return False
    start = state.bMarks[next_line] + state.tShift[next_line]
    underline = state.src[start : state.eMarks[next_line]].rstrip()
    if len(underline) < 3 or set(underline) not in ({"-"}, {"="}):
        return False
    return lheading(state, start_line, end_line, silent)


def _adjust_tokens(state: StateCore) -> None:
    """Lower the heading levels and keep the numbers of ordered list items.

    Without the number, "2026. Analysis" and "2028. Publication" would read as 2026
    and 2027.
    """
    for token in state.tokens:
        if token.type in ("heading_open", "heading_close"):
            token.tag = f"h{min(int(token.tag[1]) + HEADING_LEVEL_SHIFT, 6)}"
        elif token.type == "list_item_open" and token.info.isdigit():
            token.attrSet("value", token.info)


# Bodies hold user input, such as form answers, so only block syntax is rendered: a
# value can at most become a heading or a list item, never a link or markup, and
# senders need not escape anything. Every newline in a body stays a line break.
_markdown = MarkdownIt("zero", {"breaks": True, "html": False}).enable(
    ["heading", "list", "newline"]
)
_markdown.block.ruler.at(
    "list", _shallow_list, {"alt": ["paragraph", "reference", "blockquote"]}
)
_markdown.block.ruler.at("lheading", _underlined_heading)
_markdown.enable("lheading")
_markdown.core.ruler.after("block", "adjust_tokens", _adjust_tokens)


def ascii_domain(address: str) -> str:
    """Return an email address with its domain in ASCII, encoded by IDNA.

    smtplib refuses a non-ASCII address when the mail server lacks SMTPUTF8, and
    EmailStr turns an encoded domain into Unicode. A non-ASCII local part still needs
    SMTPUTF8, since no encoding exists for it.
    """
    local_part, _, domain = address.rpartition("@")
    if domain.isascii():
        return address
    return f"{local_part}@{idna.encode(domain, uts46=True).decode('ascii')}"


def render_body_as_html(body: str) -> str:
    """Render a plain-text email body as HTML, reading it as restricted Markdown.

    The renderer escapes the text, so the result needs no further escaping.
    """
    return _markdown.render(body)


def _html_value(key: str, value: str | list[str]) -> str:
    """Prepare one variable of an email notification for the HTML template."""
    if key == "plaintext_body":
        # The renderer escapes the body itself
        return render_body_as_html(cast(str, value))
    if isinstance(value, list):
        return ", ".join(html.escape(element) for element in value)
    return html.escape(value)


class EmailTemplateType(StrEnum):
    """Enumeration for the types of email template."""

    PLAINTEXT = "plaintext"
    HTML = "html"


class NotifierConfig(BaseSettings):
    """Config details for the notifier"""

    plaintext_email_template: str = Field(
        ..., description="The plaintext template to use for email notifications"
    )
    html_email_template: str = Field(
        ..., description="The HTML template to use for email notifications"
    )
    from_address: EmailStr = Field(..., description="The sender's address.")


class Notifier(NotifierPort):
    """Implementation of the Notifier Port"""

    def __init__(
        self,
        *,
        config: NotifierConfig,
        smtp_client: SmtpClientPort,
        sms_client: SmsClientPort,
    ):
        """Initialize the Notifier with configuration and smtp client"""
        self._config = config
        self._smtp_client = smtp_client
        self._sms_client = sms_client

    async def send_email_notification(
        self,
        *,
        notification: event_schemas.EmailNotification,
    ):
        """Sends out notifications based on the event details"""
        message = self._construct_email(notification=notification)
        self._smtp_client.send_email_message(message)

    async def send_sms_notification(
        self,
        *,
        notification: event_schemas.SmsNotification,
    ):
        """Sends out notifications based on the event details"""
        self._sms_client.send_sms_message(
            phone=notification.phone, text=notification.text
        )

    def _build_email_subtype(
        self, *, template_type: EmailTemplateType, email_vars: dict[str, str]
    ):
        """Builds an email message subtype (HTML or plaintext) from a template and
        a dictionary of values.
        """
        # Escape values exposed to the email in case they've been maliciously crafted
        if template_type != EmailTemplateType.PLAINTEXT:
            email_vars = {k: _html_value(k, v) for k, v in email_vars.items()}

        template_str = (
            self._config.plaintext_email_template
            if template_type == EmailTemplateType.PLAINTEXT
            else self._config.html_email_template
        )

        # Load the string as a python string template
        template = Template(template_str)

        # Try to substitute the values into the template
        try:
            email_subtype = template.substitute(email_vars)
        except KeyError as err:
            template_var_error = self.VariableNotSuppliedError(variable=err.args[0])
            log.critical(template_var_error, extra={"variable": err.args[0]})
            raise template_var_error from err
        except ValueError as err:
            template_format_error = self.BadTemplateFormat(
                template_type=template_type, problem=err.args[0]
            )
            log.critical(
                template_format_error,
                extra={"template_type": template_type, "problem": err.args[0]},
            )
            raise template_format_error from err
        return email_subtype

    def _construct_email(
        self, *, notification: event_schemas.EmailNotification
    ) -> EmailMessage:
        """Constructs an EmailMessage object from the contents of an email notification event"""
        log.debug("Constructing email message for notification.")
        message = EmailMessage()
        message["To"] = ascii_domain(notification.recipient_email)
        if notification.email_cc:
            message["Cc"] = [ascii_domain(cc) for cc in notification.email_cc]
        if notification.email_bcc:
            message["Bcc"] = [ascii_domain(bcc) for bcc in notification.email_bcc]
        message["Subject"] = notification.subject
        message["From"] = ascii_domain(self._config.from_address)
        if notification.reply_to:
            message["Reply-To"] = ascii_domain(notification.reply_to)

        # Leave out unset fields, since the HTML template escapes every value, and the
        # flag, which is no text
        payload_as_dict = notification.model_dump(
            exclude_none=True, exclude={"contains_code"}
        )

        # create plaintext html with template
        plaintext_email = self._build_email_subtype(
            template_type=EmailTemplateType.PLAINTEXT, email_vars=payload_as_dict
        )
        message.set_content(plaintext_email)

        # create html version of email, replacing variables of $var format
        html_email = self._build_email_subtype(
            template_type=EmailTemplateType.HTML, email_vars=payload_as_dict
        )

        # add the html version to the EmailMessage object
        message.add_alternative(html_email, subtype=EmailTemplateType.HTML)

        return message
