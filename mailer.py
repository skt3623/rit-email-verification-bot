from __future__ import annotations

from email.message import EmailMessage

import aiosmtplib


class Mailer:
    def __init__(
        self,
        *,
        host: str,
        port: int,
        username: str,
        password: str,
        sender: str,
        use_tls: bool = False,
    ) -> None:
        self.host = host
        self.port = port
        self.username = username
        self.password = password
        self.sender = sender
        self.use_tls = use_tls

    async def send_code(self, to_email: str, code: str, guild_name: str) -> None:
        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = to_email
        msg["Subject"] = f"[{guild_name}] Your RIT Verification Code: {code}"

        msg.set_content(
            f"Your verification code for {guild_name} is:\n\n"
            f"    {code}\n\n"
            f"This code expires in 15 minutes.\n"
            f"If you did not request this code, you can ignore this email.\n"
        )
        msg.add_alternative(
            f"""
            <html>
              <body style="font-family: system-ui, sans-serif; color: #222; line-height: 1.5;">
                <p>Your verification code for <strong>{guild_name}</strong> is:</p>
                <p style="font-size: 28px; font-weight: bold; letter-spacing: 6px; margin: 16px 0;">
                  {code}
                </p>
                <p style="color: #555; font-size: 13px;">
                  This code expires in 15 minutes. If you did not request this, ignore this email.
                </p>
              </body>
            </html>
            """,
            subtype="html",
        )

        await aiosmtplib.send(
            msg,
            hostname=self.host,
            port=self.port,
            username=self.username,
            password=self.password,
            use_tls=self.use_tls,
            start_tls=not self.use_tls,
            timeout=15,
        )