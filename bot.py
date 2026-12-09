from __future__ import annotations

import hashlib
import hmac
import logging
import os
import re
import secrets
import time
from dataclasses import dataclass

import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from db import Database
from mailer import Mailer

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
log = logging.getLogger("rit-verify")

ALLOWED_DOMAINS = ("rit.edu", "g.rit.edu", "mail.rit.edu")
EMAIL_RE = re.compile(
    r"^[a-z0-9](?:[a-z0-9._%+-]*[a-z0-9])?@(?:rit\.edu|g\.rit\.edu|mail\.rit\.edu)$"
)

CODE_TTL_SECONDS = 900       # 15 minutes
RESEND_COOLDOWN_SECONDS = 60
MAX_ATTEMPTS = 5


@dataclass(frozen=True)
class Config:
    token: str
    guild_id: int
    verified_role_id: int
    unverified_role_id: int | None
    log_channel_id: int | None
    pepper: bytes
    smtp_host: str
    smtp_port: int
    smtp_username: str
    smtp_password: str
    smtp_from: str
    smtp_use_tls: bool
    db_path: str

    @classmethod
    def from_env(cls) -> Config:
        load_dotenv()

        def req(key: str) -> str:
            val = os.getenv(key, "").strip()
            if not val:
                raise RuntimeError(f"Missing required environment variable: {key}")
            return val

        def opt_int(key: str) -> int | None:
            val = os.getenv(key, "").strip()
            return int(val) if val else None

        return cls(
            token=req("DISCORD_TOKEN"),
            guild_id=int(req("GUILD_ID")),
            verified_role_id=int(req("VERIFIED_ROLE_ID")),
            unverified_role_id=opt_int("UNVERIFIED_ROLE_ID"),
            log_channel_id=opt_int("LOG_CHANNEL_ID"),
            pepper=req("EMAIL_HASH_PEPPER").encode("utf-8"),
            smtp_host=req("SMTP_HOST"),
            smtp_port=int(os.getenv("SMTP_PORT", "587")),
            smtp_username=req("SMTP_USERNAME"),
            smtp_password=req("SMTP_PASSWORD"),
            smtp_from=req("SMTP_FROM"),
            smtp_use_tls=os.getenv("SMTP_USE_TLS", "false").lower() == "true",
            db_path=os.getenv("DB_PATH", "./data/verify.db"),
        )


@dataclass
class PendingChallenge:
    send_to: str
    email_hash: str
    code: str
    expires_at: float
    last_sent_at: float
    attempts: int = 0


def parse_rit_email(raw: str) -> tuple[str, str] | None:
    """Validate an RIT address and return (send_to, canonical_identity)."""
    cleaned = raw.strip().lower()
    if len(cleaned) > 254 or not EMAIL_RE.fullmatch(cleaned):
        return None
    local, _ = cleaned.split("@", 1)
    if ".." in local:
        return None
    # Strip +subaddressing and unify @rit.edu / @g.rit.edu / @mail.rit.edu
    base_local = local.split("+", 1)[0]
    if not base_local:
        return None
    return cleaned, f"{base_local}@rit.edu"


def hash_email(canonical_email: str, pepper: bytes) -> str:
    return hmac.new(pepper, canonical_email.encode("utf-8"), hashlib.sha256).hexdigest()


class CodeModal(discord.ui.Modal, title="Enter Verification Code"):
    code_input = discord.ui.TextInput(
        label="6-Digit Code",
        placeholder="123456",
        min_length=6,
        max_length=6,
        required=True,
    )

    def __init__(self, bot: VerifyBot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        assert isinstance(interaction.user, discord.Member)
        user_id = interaction.user.id
        challenge = self.bot.pending.get(user_id)

        if challenge is None:
            await interaction.response.send_message(
                "No active verification found. Click **Verify RIT Email** to start again.",
                ephemeral=True,
            )
            return

        if time.monotonic() > challenge.expires_at:
            self.bot.pending.pop(user_id, None)
            await interaction.response.send_message(
                "That code has expired. Click **Verify RIT Email** to request a new one.",
                ephemeral=True,
            )
            return

        submitted = self.code_input.value.strip()
        if not secrets.compare_digest(submitted, challenge.code):
            challenge.attempts += 1
            remaining = MAX_ATTEMPTS - challenge.attempts
            if remaining <= 0:
                self.bot.pending.pop(user_id, None)
                await interaction.response.send_message(
                    "Too many incorrect attempts. Click **Verify RIT Email** to start over.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    f"Incorrect code. You have **{remaining}** attempt(s) left.",
                    ephemeral=True,
                )
            return

        await interaction.response.defer(ephemeral=True)

        try:
            await self.bot.db.record_verification(user_id, challenge.email_hash)
        except aiosqlite.IntegrityError:
            self.bot.pending.pop(user_id, None)
            await interaction.followup.send(
                "This RIT email or Discord account is already verified.",
                ephemeral=True,
            )
            return

        self.bot.pending.pop(user_id, None)

        ok, err = await self.bot.apply_verified_roles(interaction.user)
        if not ok:
            await interaction.followup.send(
                f"Your email is verified, but I could not assign your role: {err}\n"
                "Please notify a server admin.",
                ephemeral=True,
            )
            return

        await self.bot.log_event(f"{interaction.user.mention} (`{user_id}`) verified via RIT email.")
        await interaction.followup.send(
            "You are now verified and have been granted access to the server.",
            ephemeral=True,
        )


class CodeEntryView(discord.ui.View):
    def __init__(self, bot: VerifyBot) -> None:
        super().__init__(timeout=CODE_TTL_SECONDS)
        self.bot = bot

    @discord.ui.button(label="Enter Code", style=discord.ButtonStyle.success)
    async def enter_code(
        self, interaction: discord.Interaction, _: discord.ui.Button[CodeEntryView]
    ) -> None:
        await interaction.response.send_modal(CodeModal(self.bot))

    @discord.ui.button(label="Resend Code", style=discord.ButtonStyle.secondary)
    async def resend_code(
        self, interaction: discord.Interaction, _: discord.ui.Button[CodeEntryView]
    ) -> None:
        challenge = self.bot.pending.get(interaction.user.id)
        if challenge is None:
            await interaction.response.send_message(
                "No active verification session. Click **Verify RIT Email** again.",
                ephemeral=True,
            )
            return

        now = time.monotonic()
        wait = int(RESEND_COOLDOWN_SECONDS - (now - challenge.last_sent_at))
        if wait > 0:
            await interaction.response.send_message(
                f"Please wait **{wait}s** before resending.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        guild_name = interaction.guild.name if interaction.guild else "RIT Discord"
        try:
            await self.bot.mailer.send_code(challenge.send_to, challenge.code, guild_name)
        except Exception:
            log.exception("Failed to resend verification email")
            await interaction.followup.send(
                "Failed to resend the email. Please try again in a moment.",
                ephemeral=True,
            )
            return

        challenge.last_sent_at = time.monotonic()
        challenge.expires_at = challenge.last_sent_at + CODE_TTL_SECONDS
        await interaction.followup.send(
            f"Resent your verification code to `{challenge.send_to}`.",
            ephemeral=True,
        )


class EmailModal(discord.ui.Modal, title="RIT Email Verification"):
    email_input = discord.ui.TextInput(
        label="RIT Email Address",
        placeholder="abc1234@rit.edu",
        max_length=120,
        required=True,
    )

    def __init__(self, bot: VerifyBot) -> None:
        super().__init__()
        self.bot = bot

    async def on_submit(self, interaction: discord.Interaction) -> None:
        parsed = parse_rit_email(self.email_input.value)
        if parsed is None:
            await interaction.response.send_message(
                "Please enter a valid RIT email ending in `@rit.edu`, `@g.rit.edu`, or `@mail.rit.edu`.",
                ephemeral=True,
            )
            return

        send_to, canonical = parsed
        email_hash = hash_email(canonical, self.bot.config.pepper)

        now = time.monotonic()
        existing = self.bot.pending.get(interaction.user.id)
        if existing and (now - existing.last_sent_at) < RESEND_COOLDOWN_SECONDS:
            wait = int(RESEND_COOLDOWN_SECONDS - (now - existing.last_sent_at))
            await interaction.response.send_message(
                f"Please wait **{wait}s** before requesting another code.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)

        if await self.bot.db.is_email_used(email_hash):
            await interaction.followup.send(
                "That RIT email is already linked to a verified Discord account. "
                "Contact an admin if you need it reset.",
                ephemeral=True,
            )
            return

        code = f"{secrets.randbelow(1_000_000):06d}"
        guild_name = interaction.guild.name if interaction.guild else "RIT Discord"

        try:
            await self.bot.mailer.send_code(send_to, code, guild_name)
        except Exception:
            log.exception("Failed to send verification email")
            await interaction.followup.send(
                "Could not send the verification email right now. Please notify an admin.",
                ephemeral=True,
            )
            return

        sent_at = time.monotonic()
        self.bot.pending[interaction.user.id] = PendingChallenge(
            send_to=send_to,
            email_hash=email_hash,
            code=code,
            expires_at=sent_at + CODE_TTL_SECONDS,
            last_sent_at=sent_at,
        )

        await interaction.followup.send(
            f"A 6-digit code has been sent to `{send_to}` (check Spam if you don't see it within a minute).\n"
            "Click **Enter Code** below once it arrives.",
            view=CodeEntryView(self.bot),
            ephemeral=True,
        )


class VerifyPanelView(discord.ui.View):
    def __init__(self, bot: VerifyBot) -> None:
        super().__init__(timeout=None)
        self.bot = bot

    @discord.ui.button(
        label="Verify RIT Email",
        style=discord.ButtonStyle.primary,
        custom_id="rit_verify:start",
    )
    async def verify_button(
        self, interaction: discord.Interaction, _: discord.ui.Button[VerifyPanelView]
    ) -> None:
        if not isinstance(interaction.user, discord.Member):
            return

        if await self.bot.db.is_user_verified(interaction.user.id):
            ok, err = await self.bot.apply_verified_roles(interaction.user)
            msg = (
                "You are already verified — your role has been synced."
                if ok
                else f"You are already verified, but role sync failed: {err}"
            )
            await interaction.response.send_message(msg, ephemeral=True)
            return

        await interaction.response.send_modal(EmailModal(self.bot))


class VerifyBot(commands.Bot):
    def __init__(self, config: Config) -> None:
        intents = discord.Intents.default()
        intents.members = True  # Required for on_member_join role restore / unverified role
        super().__init__(command_prefix="!", intents=intents)
        self.config = config
        self.db = Database(config.db_path)
        self.mailer = Mailer(
            host=config.smtp_host,
            port=config.smtp_port,
            username=config.smtp_username,
            password=config.smtp_password,
            sender=config.smtp_from,
            use_tls=config.smtp_use_tls,
        )
        self.pending: dict[int, PendingChallenge] = {}

    async def setup_hook(self) -> None:
        await self.db.init()
        self.add_view(VerifyPanelView(self))
        guild = discord.Object(id=self.config.guild_id)
        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        log.info("Slash commands synced to guild %s", self.config.guild_id)

    async def close(self) -> None:
        await self.db.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info("Logged in as %s (%s)", self.user, self.user.id if self.user else "?")

    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot or member.guild.id != self.config.guild_id:
            return

        if await self.db.is_user_verified(member.id):
            ok, err = await self.apply_verified_roles(member)
            if ok:
                await self.log_event(f"Restored verified role for returning member {member.mention}.")
            else:
                log.warning("Could not restore verified role for %s: %s", member.id, err)
            return

        if self.config.unverified_role_id:
            role = member.guild.get_role(self.config.unverified_role_id)
            if role:
                try:
                    await member.add_roles(role, reason="Unverified on join")
                except discord.Forbidden:
                    log.warning("Missing permissions to assign unverified role to %s", member.id)

    async def apply_verified_roles(self, member: discord.Member) -> tuple[bool, str | None]:
        verified_role = member.guild.get_role(self.config.verified_role_id)
        if verified_role is None:
            return False, "Configured verified role was not found."

        try:
            if verified_role not in member.roles:
                await member.add_roles(verified_role, reason="RIT email verified")
            if self.config.unverified_role_id:
                unverified_role = member.guild.get_role(self.config.unverified_role_id)
                if unverified_role and unverified_role in member.roles:
                    await member.remove_roles(unverified_role, reason="RIT email verified")
        except discord.Forbidden:
            return False, "Bot lacks permission or its role is below the target role."
        return True, None

    async def log_event(self, message: str) -> None:
        if not self.config.log_channel_id:
            return
        channel = self.get_channel(self.config.log_channel_id)
        if isinstance(channel, discord.TextChannel):
            try:
                await channel.send(
                    message,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                log.warning("Failed to send message to log channel %s", self.config.log_channel_id)


config = Config.from_env()
bot = VerifyBot(config)


@bot.tree.command(name="verify-panel", description="Post the RIT email verification button.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
@app_commands.describe(channel="Channel to post the panel in (defaults to current channel).")
async def verify_panel(
    interaction: discord.Interaction,
    channel: discord.TextChannel | None = None,
) -> None:
    target = channel or interaction.channel
    if not isinstance(target, discord.TextChannel):
        await interaction.response.send_message("Please pick a text channel.", ephemeral=True)
        return

    embed = discord.Embed(
        title="RIT Email Verification",
        description=(
            "Click the button below and enter your RIT email address "
            "(`@rit.edu`, `@g.rit.edu`, or `@mail.rit.edu`) to receive a 6-digit verification code."
        ),
        color=discord.Color.from_rgb(247, 105, 2),  # RIT orange
    )
    await target.send(embed=embed, view=VerifyPanelView(bot))
    await interaction.response.send_message(
        f"Verification panel posted in {target.mention}.", ephemeral=True
    )


@bot.tree.command(name="manual-verify", description="Manually verify a member without email.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
async def manual_verify(interaction: discord.Interaction, member: discord.Member) -> None:
    await interaction.response.defer(ephemeral=True)
    if not await bot.db.is_user_verified(member.id):
        await bot.db.record_verification(member.id, email_hash=None, verified_by=interaction.user.id)

    ok, err = await bot.apply_verified_roles(member)
    if not ok:
        await interaction.followup.send(f"Recorded in DB, but role update failed: {err}", ephemeral=True)
        return

    await bot.log_event(
        f"{member.mention} (`{member.id}`) manually verified by {interaction.user.mention}."
    )
    await interaction.followup.send(f"Manually verified {member.mention}.", ephemeral=True)


@bot.tree.command(name="unverify", description="Remove a member's verification and role.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
async def unverify(interaction: discord.Interaction, member: discord.Member) -> None:
    await interaction.response.defer(ephemeral=True)
    removed_db = await bot.db.remove_verification(member.id)
    bot.pending.pop(member.id, None)

    verified_role = member.guild.get_role(bot.config.verified_role_id)
    unverified_role = (
        member.guild.get_role(bot.config.unverified_role_id)
        if bot.config.unverified_role_id
        else None
    )

    try:
        if verified_role and verified_role in member.roles:
            await member.remove_roles(verified_role, reason=f"Unverified by {interaction.user}")
        if unverified_role and unverified_role not in member.roles:
            await member.add_roles(unverified_role, reason=f"Unverified by {interaction.user}")
    except discord.Forbidden:
        await interaction.followup.send(
            "Removed from DB, but I lack permissions to modify this member's roles.",
            ephemeral=True,
        )
        return

    await bot.log_event(
        f"{member.mention} (`{member.id}`) unverified by {interaction.user.mention}."
    )
    status = "removed from DB and roles updated" if removed_db else "not in DB, roles updated"
    await interaction.followup.send(f"Unverified {member.mention} ({status}).", ephemeral=True)


@bot.tree.command(name="testmail", description="Send a test code via Mailcow SMTP.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
async def testmail(interaction: discord.Interaction, email: str) -> None:
    await interaction.response.defer(ephemeral=True)
    guild_name = interaction.guild.name if interaction.guild else "RIT Discord"
    try:
        await bot.mailer.send_code(email.strip(), "000000", guild_name)
    except Exception as exc:
        log.exception("Test mail failed")
        await interaction.followup.send(f"SMTP send failed: `{exc}`", ephemeral=True)
        return
    await interaction.followup.send(f"Test email sent to `{email.strip()}`.", ephemeral=True)


@bot.tree.command(name="verify-status", description="Show bot verification stats and config.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
async def verify_status(interaction: discord.Interaction) -> None:
    count = await bot.db.count_verified()
    await interaction.response.send_message(
        f"**Verified members:** {count}\n"
        f"**Allowed domains:** `{', '.join(ALLOWED_DOMAINS)}`\n"
        f"**Verified role:** <@&{bot.config.verified_role_id}>\n"
        f"**Unverified role:** "
        f"{f'<@&{bot.config.unverified_role_id}>' if bot.config.unverified_role_id else 'None'}\n"
        f"**SMTP host:** `{bot.config.smtp_host}:{bot.config.smtp_port}`",
        ephemeral=True,
    )


if __name__ == "__main__":
    bot.run(config.token)