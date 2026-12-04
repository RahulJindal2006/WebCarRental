"""
Email delivery for WebCarRental (AC-1.3).

When SMTP settings are present (see .env.example) messages are sent to the
customer's real inbox through that mail server. When they are missing the app
runs in demo mode: each message is saved to the `outbox` table and can be read
in the built-in demo inbox, so the whole flow still works on a laptop.
"""
import os
import smtplib
from email.message import EmailMessage
from html import escape


def load_env_file(path):
    """Read KEY=value lines from a .env file into os.environ (existing values win)."""
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def mail_config_from_env():
    port = int(os.environ.get("SMTP_PORT", "587") or 587)
    username = os.environ.get("SMTP_USERNAME", "")
    return {
        "SMTP_HOST": os.environ.get("SMTP_HOST", ""),
        "SMTP_PORT": port,
        "SMTP_USERNAME": username,
        "SMTP_PASSWORD": os.environ.get("SMTP_PASSWORD", ""),
        "SMTP_USE_SSL": os.environ.get("SMTP_USE_SSL", "").lower() in ("1", "true", "yes") or port == 465,
        "MAIL_FROM": os.environ.get("MAIL_FROM", "") or username or "no-reply@webcarrental.ca",
    }


def _html_version(body, link_url, link_label):
    paragraphs = "".join(f"<p>{escape(p).replace(chr(10), '<br>')}</p>" for p in body.split("\n\n"))
    button = ""
    if link_url:
        button = (f'<p><a href="{escape(link_url)}" style="display:inline-block;background:#127f4a;color:#fff;'
                  f'padding:10px 18px;border-radius:8px;text-decoration:none;font-weight:600">'
                  f'{escape(link_label or "Open")}</a></p>')
    return (f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:15px;line-height:1.55;color:#17191c;'
            f'max-width:520px"><h2 style="margin:0 0 12px">WebCarRental</h2>{paragraphs}{button}</div>')


def _tls_context():
    """TLS context that trusts the standard public CAs. Uses certifi's bundle when it is
    installed, because the python.org macOS installer ships without system certificates
    (which makes Gmail fail with CERTIFICATE_VERIFY_FAILED)."""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


def send_email(config, db, to, subject, body, link_url=None, link_label=None):
    """Send one message. Returns True if it was delivered (or stored in demo mode)."""
    if not config.get("SMTP_HOST"):
        db.execute("INSERT INTO outbox (to_email, subject, body, link_url, link_label) VALUES (?, ?, ?, ?, ?)",
                   (to, subject, body, link_url, link_label))
        db.commit()
        print(f"\n[DEMO EMAIL] To: {to} | {subject}" + (f"\n             {link_url}" if link_url else "") + "\n",
              flush=True)
        return True

    msg = EmailMessage()
    msg["From"] = f"WebCarRental <{config['MAIL_FROM']}>"
    msg["To"] = to
    msg["Subject"] = subject
    text = body + (f"\n\n{link_label or 'Link'}: {link_url}" if link_url else "")
    msg.set_content(text)
    msg.add_alternative(_html_version(body, link_url, link_label), subtype="html")
    try:
        if config["SMTP_USE_SSL"]:
            server = smtplib.SMTP_SSL(config["SMTP_HOST"], config["SMTP_PORT"], timeout=15,
                                      context=_tls_context())
        else:
            server = smtplib.SMTP(config["SMTP_HOST"], config["SMTP_PORT"], timeout=15)
        with server:
            if not config["SMTP_USE_SSL"] and config.get("SMTP_STARTTLS", True):
                server.starttls(context=_tls_context())
            if config["SMTP_USERNAME"]:
                server.login(config["SMTP_USERNAME"], config["SMTP_PASSWORD"])
            server.send_message(msg)
        return True
    except (smtplib.SMTPException, OSError) as exc:
        print(f"[EMAIL ERROR] Could not send '{subject}' to {to}: {exc}", flush=True)
        return False
