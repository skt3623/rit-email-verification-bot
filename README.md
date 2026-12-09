[![Hippocratic License HL3-FULL](https://img.shields.io/static/v1?label=Hippocratic%20License&message=HL3-FULL&labelColor=5e2751&color=bc8c3d)](https://firstdonoharm.dev/version/3/0/full.html)

# RIT Email Verify

A lightweight, self-hosted Discord verification bot built exclusively for Rochester Institute of Technology email addresses (`@rit.edu`, `@g.rit.edu`, and `@mail.rit.edu`). Designed to run via Docker alongside a local [Mailcow](https://mailcow.email/) instance.

## Features

- **RIT-only validation & deduplication:** Accepts `@rit.edu`, `@g.rit.edu`, and `@mail.rit.edu` emails, and does not permit duplication of said emails.
- **Privacy-first storage:** Only hashes are stored by the server, not plaintext emails.
- **Persistent verification UI:** Discord embed that survives bot restarts without reposting.
- **Abuse & rate controls:** 6-digit verification codes, 15-minute expiration, 5 maximum attempts, and a 60-second resend cooldown.
- **Role lifecycle handling:** Automatically assigns the unverified role on join (optional), removes it upon verification, and restores the verified role if a previously verified member rejoins.
- **Local Mailcow SMTP:** Authenticates over `STARTTLS` (`587`) or `SMTPS` (`465`) so Mailcow's Rspamd DKIM-signs every outgoing code.

---

## Prerequisites

### 1. Discord Bot Setup
1. Create an application in the [Discord Developer Portal](https://discord.com/developers/applications) and add a Bot.
2. Under **Bot → Privileged Gateway Intents**, enable **Server Members Intent**.
3. Under **OAuth2 → URL Generator**, select scopes `bot` and `applications.commands`, plus permissions:
   - `Manage Roles`
   - `View Channels`
   - `Send Messages`
   - `Embed Links`
4. Invite the bot to your server and drag its role **above** both the Verified and Unverified roles in **Server Settings → Roles**.

### 2. Mailcow Setup
1. Create a dedicated mailbox in Mailcow (e.g., `verify@yourdomain.tld`).
2. Verify that outbound ratelimits for that mailbox (**Configuration → Mailboxes → Ratelimit**) are configured as you want them.

---

## Quick Start (Docker Compose)

1. Download `docker-compose.yaml` and `.env.example`:
   ```bash
   mkdir rit-emailverify && cd rit-emailverify
   curl -LO [https://raw.githubusercontent.com/skt3623/rit-email-verification-bot/main/docker-compose.yaml](https://raw.githubusercontent.com/skt3623/rit-email-verification-bot/main/docker-compose.yaml)
   curl -L [https://raw.githubusercontent.com/skt3623/rit-email-verification-bot/main/.env.example](https://raw.githubusercontent.com/skt3623/rit-email-verification-bot/main/.env.example) -o .env
   ```

2. Generate a random 64-character hex pepper:
   ```bash
   python3 -c "import secrets; print(secrets.token_hex(32))"
   ```

3. Edit `.env` with your Discord IDs, pepper, and Mailcow credentials, and update `mail.yourdomain.tld` in `docker-compose.yaml` under `extra_hosts` to match your Mailcow FQDN.

4. Start the container:
   ```bash
   docker compose pull
   docker compose up -d
   docker compose logs -f
   ```

5. In Discord, verify SMTP delivery with `/testmail yourname@rit.edu`, then post the verification panel with `/verify-panel`.

---

## Configuration

| Variable | Required | Default | Description |
| --- | :---: | --- | --- |
| `DISCORD_TOKEN` | Yes | — | Discord bot token |
| `GUILD_ID` | Yes | — | Target Discord server ID |
| `VERIFIED_ROLE_ID` | Yes | — | Role granted after verification |
| `UNVERIFIED_ROLE_ID` | No | *(empty)* | Role assigned on join and removed on verification |
| `LOG_CHANNEL_ID` | No | *(empty)* | Text channel ID for verification audit logs |
| `EMAIL_HASH_PEPPER` | Yes | — | 64-char hex secret for HMAC-SHA256 email hashing |
| `SMTP_HOST` | Yes | — | Mailcow FQDN (e.g., `mail.yourdomain.tld`) |
| `SMTP_PORT` | No | `587` | SMTP port (`587` for STARTTLS, `465` for SMTPS) |
| `SMTP_USERNAME` | Yes | — | Full Mailcow mailbox address |
| `SMTP_PASSWORD` | Yes | — | Mailcow mailbox password |
| `SMTP_FROM` | Yes | — | Sender header (e.g., `RIT Verification <verify@yourdomain.tld>`) |
| `SMTP_USE_TLS` | No | `false` | `false` for STARTTLS (`587`), `true` for implicit SMTPS (`465`) |
| `DB_PATH` | No | `./data/verify.db` | SQLite database path (`/app/data/verify.db` in Docker) |

---

## Admin Slash Commands

All commands require the **Manage Roles** permission.

| Command | Description |
| --- | --- |
| `/verify-panel [channel]` | Post the persistent **Verify RIT Email** embed and button (defaults to current channel). |
| `/manual-verify <member>` | Manually mark a member as verified and assign their role without an email. |
| `/unverify <member>` | Remove a member's database record and verified role (re-applies unverified role if configured). |
| `/testmail <email>` | Send a test verification email (`000000`) via Mailcow to confirm SMTP and DKIM delivery. |
| `/verify-status` | Display total verified count, allowed domains, configured roles, and SMTP host. |

---

## Local Development

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
# Fill in .env values
python3 bot.py
```

---

## Troubleshooting

- **SMTP connection refused / timeout from Docker:** Ensure your host firewall permits Docker bridge traffic (`172.16.0.0/12`) to reach Mailcow on port `587`/`465`, or attach the container directly to Mailcow's external Docker network (`mailcowdockerized_mailcow-network`).
- **TLS certificate mismatch:** Set `SMTP_HOST` to your Mailcow FQDN (not `localhost` or an IP) and keep the matching `extra_hosts` entry in `docker-compose.yaml`.
- **SQLite permission error on bind mounts:** The container runs as UID/GID `10001`. If replacing the named volume with `./data:/app/data`, run `mkdir -p data && chown -R 10001:10001 data` first.
- **Role assignment fails:** Confirm the bot's role sits higher than both the Verified and Unverified roles in Discord's role hierarchy.