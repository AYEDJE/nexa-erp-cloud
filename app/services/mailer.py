import os, smtplib
from email.message import EmailMessage

def send_email(to: str, subject: str, body: str) -> tuple[str, str]:
    host = os.getenv("SECURITY_SMTP_HOST", "").strip()
    if not host:
        return "non_configure", "Serveur SMTP non configuré (SECURITY_SMTP_HOST)."
    port = int(os.getenv("SECURITY_SMTP_PORT", "587"))
    sender = os.getenv("SECURITY_SMTP_FROM", os.getenv("SECURITY_SMTP_USER", "noreply@nexa-erp.local"))
    mail = EmailMessage()
    mail["Subject"], mail["From"], mail["To"] = subject, sender, to
    mail.set_content(body)
    with smtplib.SMTP(host, port, timeout=10) as smtp:
        if os.getenv("SECURITY_SMTP_STARTTLS", "1") != "0":
            smtp.starttls()
        user = os.getenv("SECURITY_SMTP_USER", "").strip()
        if user:
            smtp.login(user, os.getenv("SECURITY_SMTP_PASSWORD", ""))
        smtp.send_message(mail)
    return "envoye", "E-mail accepté par le serveur SMTP."
