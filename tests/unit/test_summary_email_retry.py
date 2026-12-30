import smtplib
from unittest.mock import Mock, patch
from uuid import uuid4

import pytest

from backend.app.services.summary_email import (
    EmailNotSubmitted,
    SummaryEmailSender,
    summary_message_id,
)


@pytest.mark.parametrize(
    "failure,attempts,error",
    [
        (smtplib.SMTPDataError(451, b"retry later"), 2, None),
        (smtplib.SMTPDataError(550, b"reject"), 1, EmailNotSubmitted),
        (TimeoutError("lost acknowledgement"), 1, TimeoutError),
    ],
)
def test_mail_retry_requires_definite_temporary_rejection(failure, attempts, error):
    smtp = Mock()
    smtp.send_message.side_effect = [failure, {}]
    operation = str(uuid4())
    sender = SummaryEmailSender(
        "smtp.fixture", 465, "sender@example.com", "user", "pass"
    )
    message = dict(
        recipient="vet@example.com", subject="Visit", body="Report", pdf_base64=""
    )
    with (
        patch("backend.app.services.summary_email.smtplib.SMTP_SSL", return_value=smtp),
        patch("backend.app.services.summary_email.sleep"),
    ):
        if error:
            with pytest.raises(error):
                sender.send(message, operation)
        else:
            assert sender.send(message, operation) == summary_message_id(operation)
    assert smtp.send_message.call_count == attempts
    assert {
        call.args[0]["Message-ID"] for call in smtp.send_message.call_args_list
    } == {summary_message_id(operation)}
