import logging
import os
import smtplib
from email.message import EmailMessage

logger = logging.getLogger(__name__)


def send_email(to: str, subject: str, body: str) -> tuple[str, str]:
    host = os.getenv("SECURITY_SMTP_HOST", "").strip()
    if not host:
        return "non_configure", "Serveur SMTP non configuré (SECURITY_SMTP_HOST)."
    port = int(os.getenv("SECURITY_SMTP_PORT", "587") or "587")
    user = os.getenv("SECURITY_SMTP_USER", "").strip()
    password = os.getenv("SECURITY_SMTP_PASSWORD", "")
    sender = (
        os.getenv("SECURITY_SMTP_FROM", "").strip()
        or user
        or "noreply@nexa-erp.local"
    )

    mail = EmailMessage()
    mail["Subject"] = subject
    mail["From"] = sender
    mail["To"] = to
    mail.set_content(body)

    try:
        if port == 465:
            with smtplib.SMTP_SSL(host, port, timeout=15) as smtp:
                if user:
                    smtp.login(user, password)
                smtp.send_message(mail)
        else:
            with smtplib.SMTP(host, port, timeout=15) as smtp:
                if os.getenv("SECURITY_SMTP_STARTTLS", "1") != "0":
                    smtp.starttls()
                if user:
                    smtp.login(user, password)
                smtp.send_message(mail)
        return "envoye", "E-mail accepté par le serveur SMTP."
    except Exception as exc:
        logger.error("Échec envoi SMTP vers %s : %s", to, exc)
        return "echec", str(exc)[:240]
