import os
import smtplib
import socket
import ssl
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from fastapi import HTTPException, status


# Details go to the server log only.
DELIVERY_FAILED = "The e-mail could not be sent. Please try again later."


def masked(address: str) -> str:
    """For logs: enough to recognise an address, not to use it."""
    name, _, domain = (address or "").partition("@")
    return f"{name[:2]}***@{domain}"


def send_email(to_email: str, subject: str, html_content: str, sender_display_name: str = "MockAI") -> bool:
    """
    Sends an HTML email via SMTP (configured for Gmail or custom SMTP).
    
    Handles both Port 587 (STARTTLS) and Port 465 (SSL).
    Raises HTTPException(500) with descriptive messages on failure so
    API endpoints report failures properly to the client.
    """
    if os.getenv("TESTING") == "1":
        print(f"[TESTING] Skipped real SMTP email to {masked(to_email)} (Subject: '{subject}')")
        return True

    sender_email = os.getenv("SMTP_EMAIL", "").strip()
    sender_password = os.getenv("SMTP_PASSWORD", "").strip()
    smtp_server = os.getenv("SMTP_SERVER", "smtp.gmail.com").strip()
    smtp_port_raw = os.getenv("SMTP_PORT", "587").strip()

    try:
        smtp_port = int(smtp_port_raw)
    except ValueError:
        smtp_port = 587

    if not sender_email or not sender_password:
        print(f"[ERROR] SMTP not configured. Cannot send email to {masked(to_email)}.")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DELIVERY_FAILED
        )

    msg = MIMEMultipart()
    msg["From"] = f"{sender_display_name} <{sender_email}>"
    msg["To"] = to_email
    msg["Subject"] = subject
    msg.attach(MIMEText(html_content, "html"))

    server = None
    # Python does not check the mail server's certificate unless told to.
    tls = ssl.create_default_context()
    try:
        if smtp_port == 465:
            server = smtplib.SMTP_SSL(smtp_server, smtp_port, timeout=15, context=tls)
            server.ehlo()
        else:
            server = smtplib.SMTP(smtp_server, smtp_port, timeout=15)
            server.ehlo()
            server.starttls(context=tls)
            server.ehlo()

        server.login(sender_email, sender_password)
        server.send_message(msg)
        return True
    except smtplib.SMTPAuthenticationError as auth_err:
        print(f"[ERROR] Gmail SMTP authentication failed for {masked(to_email)}: code {auth_err.smtp_code}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DELIVERY_FAILED
        )
    except (smtplib.SMTPConnectError, socket.timeout, TimeoutError) as conn_err:
        print(f"[ERROR] Gmail SMTP connection failed for {masked(to_email)}: {type(conn_err).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DELIVERY_FAILED
        )
    except HTTPException:
        raise
    except Exception as exc:
        print(f"[ERROR] Email delivery failed for {masked(to_email)}: {type(exc).__name__}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=DELIVERY_FAILED
        )
    finally:
        if server:
            try:
                server.quit()
            except Exception:
                pass
