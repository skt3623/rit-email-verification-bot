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

from db import Database, GuildConfig
from mailer import Mailer

import base64
import csv
import io
from datetime import datetime, timezone
from cryptography.fernet import Fernet, InvalidToken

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

        return cls(
            token=req("DISCORD_TOKEN"),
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

def make_fernet(pepper: bytes) -> Fernet:
    key = base64.urlsafe_b64encode(
        hashlib.sha256(b"rit-verify-email-enc-v1:" + pepper).digest()
    )
    return Fernet(key)


def sanitize_csv_cell(value: str) -> str:
    """Prevent spreadsheet formula injection on untrusted Discord usernames."""
    if value and value[0] in ("=", "+", "-", "@", "\t", "\r"):
        return f"'{value}"
    return value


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
        if not isinstance(interaction.user, discord.Member) or interaction.guild is None:
            return

        key = (interaction.guild.id, interaction.user.id)
        challenge = self.bot.pending.get(key)

        if challenge is None:
            await interaction.response.send_message(
                "No active verification found. Click **Verify RIT Email** or run `/verify` to start again.",
                ephemeral=True,
            )
            return

        if time.monotonic() > challenge.expires_at:
            self.bot.pending.pop(key, None)
            await interaction.response.send_message(
                "That code has expired. Click **Verify RIT Email** or run `/verify` to request a new one.",
                ephemeral=True,
            )
            return

        submitted = self.code_input.value.strip()
        if not secrets.compare_digest(submitted, challenge.code):
            challenge.attempts += 1
            remaining = MAX_ATTEMPTS - challenge.attempts
            if remaining <= 0:
                self.bot.pending.pop(key, None)
                await interaction.response.send_message(
                    "Too many incorrect attempts. Click **Verify RIT Email** or run `/verify` to start over.",
                    ephemeral=True,
                )
            else:
                await interaction.response.send_message(
                    f"Incorrect code. You have **{remaining}** attempt(s) left.",
                    ephemeral=True,
                )
            return

        await interaction.response.defer(ephemeral=True)

        guild_cfg = await self.bot.db.get_guild_config(interaction.guild.id)
        if guild_cfg is None:
            self.bot.pending.pop(key, None)
            await interaction.followup.send(
                "Verification is not configured for this server. Please notify an admin.",
                ephemeral=True,
            )
            return

        try:
            await self.bot.db.record_verification(
                interaction.guild.id,
                interaction.user.id,
                challenge.email_hash,
                email_enc=self.bot.encrypt_email(challenge.send_to),
            )
        except aiosqlite.IntegrityError:
            self.bot.pending.pop(key, None)
            await interaction.followup.send(
                "This RIT email or Discord account is already verified in this server.",
                ephemeral=True,
            )
            return

        self.bot.pending.pop(key, None)

        ok, err = await self.bot.apply_verified_roles(interaction.user, guild_cfg)
        if not ok:
            await interaction.followup.send(
                f"Your email is verified, but I could not assign your role: {err}\n"
                "Please notify a server admin.",
                ephemeral=True,
            )
            return

        await self.bot.log_event(
            interaction.guild,
            guild_cfg,
            f"{interaction.user.mention} (`{interaction.user.id}`) verified via RIT email.",
        )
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
        if interaction.guild is None:
            return

        key = (interaction.guild.id, interaction.user.id)
        challenge = self.bot.pending.get(key)
        if challenge is None:
            await interaction.response.send_message(
                "No active verification session. Click **Verify RIT Email** or run `/verify` again.",
                ephemeral=True,
            )
            return

        wait = self.bot.mail_cooldown_remaining(interaction.user.id)
        if wait > 0:
            await interaction.response.send_message(
                f"Please wait **{wait}s** before resending.",
                ephemeral=True,
            )
            return

        await interaction.response.defer(ephemeral=True)
        try:
            await self.bot.mailer.send_code(
                challenge.send_to, challenge.code, interaction.guild.name
            )
        except Exception:
            log.exception("Failed to resend verification email")
            await interaction.followup.send(
                "Failed to resend the email. Please try again in a moment.",
                ephemeral=True,
            )
            return

        now = time.monotonic()
        self.bot.last_mail_sent[interaction.user.id] = now
        challenge.expires_at = now + CODE_TTL_SECONDS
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
        if interaction.guild is None:
            return

        parsed = parse_rit_email(self.email_input.value)
        if parsed is None:
            await interaction.response.send_message(
                "Please enter a valid RIT email ending in `@rit.edu`, `@g.rit.edu`, or `@mail.rit.edu`.",
                ephemeral=True,
            )
            return

        wait = self.bot.mail_cooldown_remaining(interaction.user.id)
        if wait > 0:
            await interaction.response.send_message(
                f"Please wait **{wait}s** before requesting another code.",
                ephemeral=True,
            )
            return

        send_to, canonical = parsed
        email_hash = hash_email(canonical, self.bot.config.pepper)

        await interaction.response.defer(ephemeral=True)

        if await self.bot.db.get_guild_config(interaction.guild.id) is None:
            await interaction.followup.send(
                "Verification is not configured for this server yet. Please notify an admin.",
                ephemeral=True,
            )
            return

        if await self.bot.db.is_email_used(interaction.guild.id, email_hash):
            await interaction.followup.send(
                "That RIT email is already linked to a verified Discord account in this server. "
                "Contact a server admin if you need it reset.",
                ephemeral=True,
            )
            return

        code = f"{secrets.randbelow(1_000_000):06d}"

        try:
            await self.bot.mailer.send_code(send_to, code, interaction.guild.name)
        except Exception:
            log.exception("Failed to send verification email")
            await interaction.followup.send(
                "Could not send the verification email right now. Please notify an admin.",
                ephemeral=True,
            )
            return

        now = time.monotonic()
        self.bot.last_mail_sent[interaction.user.id] = now
        self.bot.pending[(interaction.guild.id, interaction.user.id)] = PendingChallenge(
            send_to=send_to,
            email_hash=email_hash,
            code=code,
            expires_at=now + CODE_TTL_SECONDS,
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
        await self.bot.start_verification(interaction)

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
        self.fernet = make_fernet(config.pepper)
        # Keyed by (guild_id, user_id) so verifying in multiple servers won't collide
        self.pending: dict[tuple[int, int], PendingChallenge] = {}
        # Global per-user cooldown across all guilds to protect Mailcow reputation
        self.last_mail_sent: dict[int, float] = {}
    
    def encrypt_email(self, email: str) -> str:
        return self.fernet.encrypt(email.encode("utf-8")).decode("ascii")

    def decrypt_email(self, token: str | None) -> str | None:
        if not token:
            return None
        try:
            return self.fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except InvalidToken:
            log.warning("Failed to decrypt stored email (check EMAIL_HASH_PEPPER)")
            return "[decryption failed]"

    async def start_verification(self, interaction: discord.Interaction) -> None:
        if not isinstance(interaction.user, discord.Member) or interaction.guild is None:
            return

        guild_cfg = await self.db.get_guild_config(interaction.guild.id)
        if guild_cfg is None:
            await interaction.response.send_message(
                "Verification is not configured for this server yet. An admin must run `/verify-setup`.",
                ephemeral=True,
            )
            return

        if await self.db.is_user_verified(interaction.guild.id, interaction.user.id):
            ok, err = await self.apply_verified_roles(interaction.user, guild_cfg)
            msg = (
                "You are already verified — your role has been synced."
                if ok
                else f"You are already verified, but role sync failed: {err}"
            )
            await interaction.response.send_message(msg, ephemeral=True)
            return

        await interaction.response.send_modal(EmailModal(self))

    def mail_cooldown_remaining(self, user_id: int) -> int:
        last = self.last_mail_sent.get(user_id)
        if last is None:
            return 0
        remaining = RESEND_COOLDOWN_SECONDS - (time.monotonic() - last)
        return int(remaining) if remaining > 0 else 0

    async def setup_hook(self) -> None:
        await self.db.init()
        self.add_view(VerifyPanelView(self))
        synced = await self.tree.sync()
        log.info("Synced %d global slash commands", len(synced))

    async def close(self) -> None:
        await self.db.close()
        await super().close()

    async def on_ready(self) -> None:
        log.info(
            "Logged in as %s (%s) across %d guild(s)",
            self.user,
            self.user.id if self.user else "?",
            len(self.guilds),
        )

    async def on_member_join(self, member: discord.Member) -> None:
        if member.bot:
            return

        guild_cfg = await self.db.get_guild_config(member.guild.id)
        if guild_cfg is None:
            return

        if await self.db.is_user_verified(member.guild.id, member.id):
            ok, err = await self.apply_verified_roles(member, guild_cfg)
            if ok:
                await self.log_event(
                    member.guild,
                    guild_cfg,
                    f"Restored verified role for returning member {member.mention}.",
                )
            else:
                log.warning(
                    "Could not restore verified role for %s in guild %s: %s",
                    member.id,
                    member.guild.id,
                    err,
                )
            return

        if guild_cfg.unverified_role_id:
            role = member.guild.get_role(guild_cfg.unverified_role_id)
            if role:
                try:
                    await member.add_roles(role, reason="Unverified on join")
                except discord.Forbidden:
                    log.warning(
                        "Missing permissions to assign unverified role to %s in guild %s",
                        member.id,
                        member.guild.id,
                    )

    async def apply_verified_roles(
        self, member: discord.Member, guild_cfg: GuildConfig
    ) -> tuple[bool, str | None]:
        verified_role = member.guild.get_role(guild_cfg.verified_role_id)
        if verified_role is None:
            return False, "Configured verified role was not found."

        try:
            if verified_role not in member.roles:
                await member.add_roles(verified_role, reason="RIT email verified")
            if guild_cfg.unverified_role_id:
                unverified_role = member.guild.get_role(guild_cfg.unverified_role_id)
                if unverified_role and unverified_role in member.roles:
                    await member.remove_roles(unverified_role, reason="RIT email verified")
        except discord.Forbidden:
            return False, "Bot lacks permission or its role is below the target role."
        return True, None

    async def log_event(
        self, guild: discord.Guild, guild_cfg: GuildConfig, message: str
    ) -> None:
        if not guild_cfg.log_channel_id:
            return
        channel = guild.get_channel(guild_cfg.log_channel_id)
        if isinstance(channel, discord.TextChannel):
            try:
                await channel.send(
                    message,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.HTTPException:
                log.warning(
                    "Failed to send message to log channel %s in guild %s",
                    guild_cfg.log_channel_id,
                    guild.id,
                )


config = Config.from_env()
bot = VerifyBot(config)


@bot.tree.command(
    name="verify-setup",
    description="Configure verification roles and optional log channel for this server.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(
    verified_role="Role granted after RIT email verification.",
    unverified_role="Optional role assigned on join and removed after verification (omit to disable).",
    log_channel="Optional text channel for verification logs (omit to disable).",
)
async def verify_setup(
    interaction: discord.Interaction,
    verified_role: discord.Role,
    unverified_role: discord.Role | None = None,
    log_channel: discord.TextChannel | None = None,
) -> None:
    if interaction.guild is None:
        return

    for role, label in ((verified_role, "Verified role"), (unverified_role, "Unverified role")):
        if role is None:
            continue
        if role.is_default() or role.managed:
            await interaction.response.send_message(
                f"{label} cannot be `@everyone` or an integration-managed role.",
                ephemeral=True,
            )
            return

    if unverified_role and unverified_role.id == verified_role.id:
        await interaction.response.send_message(
            "Verified role and unverified role cannot be the same role.",
            ephemeral=True,
        )
        return

    await bot.db.set_guild_config(
        guild_id=interaction.guild.id,
        verified_role_id=verified_role.id,
        unverified_role_id=unverified_role.id if unverified_role else None,
        log_channel_id=log_channel.id if log_channel else None,
    )

    warnings: list[str] = []
    bot_member = interaction.guild.me
    if bot_member is not None:
        if verified_role >= bot_member.top_role:
            warnings.append(f"My highest role must be dragged **above** {verified_role.mention}.")
        if unverified_role and unverified_role >= bot_member.top_role:
            warnings.append(f"My highest role must be dragged **above** {unverified_role.mention}.")

    warning_text = ("\n\n**Warning:** " + " ".join(warnings)) if warnings else ""
    await interaction.response.send_message(
        f"Server verification settings saved:\n"
        f"- **Verified role:** {verified_role.mention}\n"
        f"- **Unverified role:** {unverified_role.mention if unverified_role else 'Disabled'}\n"
        f"- **Log channel:** {log_channel.mention if log_channel else 'Disabled'}"
        f"{warning_text}",
        ephemeral=True,
    )


@bot.tree.command(name="verify-panel", description="Post the RIT email verification button.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
@app_commands.describe(channel="Channel to post the panel in (defaults to current channel).")
async def verify_panel(
    interaction: discord.Interaction,
    channel: discord.TextChannel | None = None,
) -> None:
    if interaction.guild is None:
        return

    if await bot.db.get_guild_config(interaction.guild.id) is None:
        await interaction.response.send_message(
            "Run `/verify-setup` first to configure this server's roles.",
            ephemeral=True,
        )
        return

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
    if interaction.guild is None:
        return

    await interaction.response.defer(ephemeral=True)
    guild_cfg = await bot.db.get_guild_config(interaction.guild.id)
    if guild_cfg is None:
        await interaction.followup.send("Run `/verify-setup` first.", ephemeral=True)
        return

    if not await bot.db.is_user_verified(interaction.guild.id, member.id):
        await bot.db.record_verification(
            interaction.guild.id,
            member.id,
            email_hash=None,
            verified_by=interaction.user.id,
        )

    ok, err = await bot.apply_verified_roles(member, guild_cfg)
    if not ok:
        await interaction.followup.send(
            f"Recorded in DB, but role update failed: {err}", ephemeral=True
        )
        return

    await bot.log_event(
        interaction.guild,
        guild_cfg,
        f"{member.mention} (`{member.id}`) manually verified by {interaction.user.mention}.",
    )
    await interaction.followup.send(f"Manually verified {member.mention}.", ephemeral=True)


@bot.tree.command(name="unverify", description="Remove a member's verification and role.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
async def unverify(interaction: discord.Interaction, member: discord.Member) -> None:
    if interaction.guild is None:
        return

    await interaction.response.defer(ephemeral=True)
    guild_cfg = await bot.db.get_guild_config(interaction.guild.id)
    if guild_cfg is None:
        await interaction.followup.send("Run `/verify-setup` first.", ephemeral=True)
        return

    removed_db = await bot.db.remove_verification(interaction.guild.id, member.id)
    bot.pending.pop((interaction.guild.id, member.id), None)

    verified_role = member.guild.get_role(guild_cfg.verified_role_id)
    unverified_role = (
        member.guild.get_role(guild_cfg.unverified_role_id)
        if guild_cfg.unverified_role_id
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
        interaction.guild,
        guild_cfg,
        f"{member.mention} (`{member.id}`) unverified by {interaction.user.mention}.",
    )
    status = "removed from DB and roles updated" if removed_db else "not in DB, roles updated"
    await interaction.followup.send(f"Unverified {member.mention} ({status}).", ephemeral=True)


@bot.tree.command(name="testmail", description="Send a test code to an RIT address via Mailcow.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def testmail(interaction: discord.Interaction, email: str) -> None:
    if interaction.guild is None:
        return

    parsed = parse_rit_email(email)
    if parsed is None:
        await interaction.response.send_message(
            "Test emails are restricted to valid RIT addresses (`@rit.edu`, `@g.rit.edu`, `@mail.rit.edu`).",
            ephemeral=True,
        )
        return

    wait = bot.mail_cooldown_remaining(interaction.user.id)
    if wait > 0:
        await interaction.response.send_message(
            f"Please wait **{wait}s** before sending another test email.",
            ephemeral=True,
        )
        return

    send_to, _ = parsed
    await interaction.response.defer(ephemeral=True)
    try:
        await bot.mailer.send_code(send_to, "000000", interaction.guild.name)
    except Exception as exc:
        log.exception("Test mail failed")
        await interaction.followup.send(f"SMTP send failed: `{exc}`", ephemeral=True)
        return

    bot.last_mail_sent[interaction.user.id] = time.monotonic()
    await interaction.followup.send(f"Test email sent to `{send_to}`.", ephemeral=True)


@bot.tree.command(name="verify-status", description="Show verification stats and config for this server.")
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
async def verify_status(interaction: discord.Interaction) -> None:
    if interaction.guild is None:
        return

    guild_cfg = await bot.db.get_guild_config(interaction.guild.id)
    if guild_cfg is None:
        await interaction.response.send_message(
            "This server is not configured yet. Run `/verify-setup` to get started.",
            ephemeral=True,
        )
        return

    count = await bot.db.count_verified(interaction.guild.id)
    await interaction.response.send_message(
        f"**Verified members:** {count}\n"
        f"**Allowed domains:** `{', '.join(ALLOWED_DOMAINS)}`\n"
        f"**Verified role:** <@&{guild_cfg.verified_role_id}>\n"
        f"**Unverified role:** "
        f"{f'<@&{guild_cfg.unverified_role_id}>' if guild_cfg.unverified_role_id else 'Disabled'}\n"
        f"**Log channel:** "
        f"{f'<#{guild_cfg.log_channel_id}>' if guild_cfg.log_channel_id else 'Disabled'}",
        ephemeral=True,
    )

@bot.tree.command(
    name="verify-lookup",
    description="Check if a user is verified and view their RIT email.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_roles=True)
@app_commands.describe(user="The Discord member or user ID to look up.")
async def verify_lookup(interaction: discord.Interaction, user: discord.User) -> None:
    if interaction.guild is None:
        return

    await interaction.response.defer(ephemeral=True)
    record = await bot.db.get_verification(interaction.guild.id, user.id)
    if record is None:
        await interaction.followup.send(
            f"{user.mention} (`{user.id}`) is **not verified** in this server.",
            ephemeral=True,
        )
        return

    email = bot.decrypt_email(record.email_enc)
    if email:
        email_display = f"`{email}`"
    elif record.verified_by is not None:
        email_display = "*None (manually verified)*"
    else:
        email_display = "*Unavailable (verified before email storage was enabled)*"

    lines = [
        f"**User:** {user.mention} (`{user.id}`)",
        "**Status:** Verified",
        f"**Email:** {email_display}",
        f"**Verified at:** <t:{record.verified_at}:F>",
    ]
    if record.verified_by is not None:
        lines.append(f"**Verified by:** <@{record.verified_by}> (`{record.verified_by}`)")

    await interaction.followup.send("\n".join(lines), ephemeral=True)


@bot.tree.command(
    name="verify-export",
    description="Export all verified user/email pairs for this server as a CSV.",
)
@app_commands.guild_only()
@app_commands.default_permissions(manage_guild=True)
async def verify_export(interaction: discord.Interaction) -> None:
    if interaction.guild is None:
        return

    await interaction.response.defer(ephemeral=True)
    records = await bot.db.list_verifications(interaction.guild.id)
    if not records:
        await interaction.followup.send(
            "No verified users found for this server.",
            ephemeral=True,
        )
        return

    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["user_id", "username", "email", "verified_at_utc", "verified_by"])

    for rec in records:
        member = interaction.guild.get_member(rec.user_id)
        username = sanitize_csv_cell(str(member)) if member else ""
        email = bot.decrypt_email(rec.email_enc) or ""
        verified_at = datetime.fromtimestamp(rec.verified_at, tz=timezone.utc).isoformat()
        verified_by = str(rec.verified_by) if rec.verified_by is not None else ""
        writer.writerow([str(rec.user_id), username, email, verified_at, verified_by])

    csv_bytes = buf.getvalue().encode("utf-8")
    file = discord.File(
        io.BytesIO(csv_bytes),
        filename=f"verified-{interaction.guild.id}.csv",
    )

    guild_cfg = await bot.db.get_guild_config(interaction.guild.id)
    if guild_cfg is not None:
        await bot.log_event(
            interaction.guild,
            guild_cfg,
            f"{interaction.user.mention} (`{interaction.user.id}`) exported {len(records)} verified user record(s).",
        )

    await interaction.followup.send(
        f"Exported **{len(records)}** verified user record(s).",
        file=file,
        ephemeral=True,
    )

@bot.tree.command(
    name="verify",
    description="Verify your RIT email address to get access to this server.",
)
@app_commands.guild_only()
async def verify_command(interaction: discord.Interaction) -> None:
    await bot.start_verification(interaction)


if __name__ == "__main__":
    bot.run(config.token)