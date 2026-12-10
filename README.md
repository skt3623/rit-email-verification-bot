<!--
*** Built using the Best-README-Template.
-->
<!-- PROJECT LOGO -->
<br />
<p align="center">
  <a><img src="images/emailbot.png" alt="EmailBot" width="128" height="128" title="EmailBot"></a>
  <h3 align="center">RIT Discord Email Verification Bot</h3>
  <p align="center">
    A lightweight, multi-server Email Verification Bot for RIT Discord servers<br />
    <a href="https://catgirlboobs.gay/projects.html/">🌐 Website</a>
    &nbsp;·&nbsp;
    <a href="https://firstdonoharm.dev/version/3/0/full.html"><img src="https://img.shields.io/static/v1?label=Hippocratic%20License&message=HL3-FULL&labelColor=5e2751&color=bc8c3d" alt="Hippocratic License HL3-FULL"></a>
  </p>
</p>

---

<!-- TABLE OF CONTENTS -->
<details open="open">
  <summary><h2 style="display: inline-block">📋 Table of Contents</h2></summary>
  <ol>
    <li><a href="#-about">About</a></li>
    <li><a href="#-built-with">Built With</a></li>
    <li><a href="#-usage">Usage</a></li>
    <li><a href="#-commands">Commands</a></li>
    <li>
      <a href="#-self-hosting">Self Hosting</a>
      <ul>
        <li><a href="#docker-recommended">Docker (Recommended)</a></li>
        <li><a href="#manual-installation">Manual Installation</a></li>
      </ul>
    </li>
    <li><a href="#-contributors">Contributors</a></li>
    <li><a href="#-license">License</a></li>
    <li><a href="#-support-the-project">Support the Project</a></li>
  </ol>
</details>

---

## 📖 About

This bot verifies that a Discord user owns an official Rochester Institute of Technology email address (`@rit.edu`, `@g.rit.edu`, or `@mail.rit.edu`). It supports multiple RIT Discord servers from a single self-hosted instance while keeping each server's roles, logs, and verification records isolated.

### Key Capabilities
- **RIT-only validation & deduplication:** Strictly accepts `@rit.edu`, `@g.rit.edu`, and `@mail.rit.edu`. Strips `+tag` aliases and normalizes all three domains so one RIT account cannot verify multiple Discord accounts in the same server (while still allowing a student to verify across multiple RIT servers).
- **Privacy-first storage:** Plaintext emails are never saved to disk—only peppered **HMAC-SHA256** hashes are stored per server in SQLite.
- **Persistent verification UI:** Verification buttons survive bot restarts without needing to be reposted.
- **Role lifecycle handling:** Optionally assigns an unverified role on join, removes it upon verification, and automatically restores the verified role if a previously verified member rejoins.
- **Abuse & rate controls:** 6-digit cryptographic codes, 15-minute expiration, 5 maximum attempts, a 60-second global per-user resend cooldown, and RIT-only restriction on `/testmail`.
- **Local Mailcow SMTP:** Authenticates over `STARTTLS` (`587`) or `SMTPS` (`465`) so Mailcow's Rspamd DKIM-signs outgoing verification emails.

### How it works:
1. User clicks the **Verify RIT Email** or runs `/verify` button in your verification channel
2. A modal asks for their RIT email address
3. A 6-digit verification code is sent to their email (with **Enter Code** and **Resend Code** buttons)
4. User enters the code to receive the server's verified role

---

## 🛠️ Built With

- [Python 3.12](https://www.python.org/)
- [discord.py](https://discordpy.readthedocs.io/)
- [aiosqlite](https://aiosqlite.omnilib.dev/) (SQLite in WAL mode)
- [aiosmtplib](https://aiosmtplib.readthedocs.io/) (Async SMTP for Mailcow)
- [Docker](https://www.docker.com/) & GitHub Container Registry (`ghcr.io`)

---

## 🚀 Usage

### Invite the Bot

Use this link to invite the bot to your server:

[![Invite Bot](https://img.shields.io/badge/Invite-EmailVerify%20Bot-5865F2?style=for-the-badge&logo=discord&logoColor=white)](https://discord.com/oauth2/authorize?client_id=1580310661932646472)

### Quick Setup

1. **Invite the bot** using the link above and drag its role **above** your Verified (and optional Unverified) roles in **Server Settings → Roles**.
2. **Configure your server**: run `/verify-setup verified_role:@Verified` (optionally adding `unverified_role` and `log_channel`).
3. **Test email delivery**: run `/testmail yourname@rit.edu` to confirm codes reach your RIT inbox cleanly.
4. **Post the verification button**: run `/verify-panel` in your verification channel.
5. Done! Members can now verify themselves by clicking the button or by running `verify`.

---

## 📝 Commands

Regular members verify directly using the **Verify RIT Email** button posted by `/verify-panel` — no user slash commands are needed.

### ⚙️ Setup & Configuration
*Requires **Manage Server** permission.*

| Command | Description |
|---------|-------------|
| `/verify-setup <verified_role> [unverified_role] [log_channel]` | Configure or update this server's verified role, optional unverified role, and optional log channel |
| `/verify-panel [channel]` | Post the persistent **Verify RIT Email** embed and button (defaults to the current channel) |
| `/testmail <email>` | Send a test verification code (`000000`) to an RIT address to verify Mailcow SMTP delivery |
| `/verify <email>`  | Enables a member to verify through command | 

### 🛡️ Moderation & Status
*Requires **Manage Roles** permission.*

| Command | Description |
|---------|-------------|
| `/manual-verify <member>` | Manually mark a member as verified in this server and assign their role without an email |
| `/unverify <member>` | Remove a member's verification record for this server and update their roles |
| `/verify-status` | View this server's verified member count, allowed domains, and configured roles/log channel |

### Important: Role Hierarchy

The bot's role **must be higher** in the role hierarchy than both the Verified and Unverified roles, otherwise role assignment will fail with `Bot lacks permission or its role is below the target role.`

<p align="center">
  <img src="images/bothierarchy.png" alt="Role Hierarchy Example" width="300">
</p>

---

## 🐳 Self Hosting

If you want to self-host the bot alongside a local [Mailcow](https://mailcow.email/) instance, you have two options: **Docker** (recommended) or **Manual Installation**.

### Docker (Recommended)

The easiest way to self-host is using Docker Compose with the pre-built multi-arch image from GitHub Container Registry.

#### 1. Create a directory and download Compose + env template
```bash
mkdir rit-emailverify && cd rit-emailverify
curl -LO https://raw.githubusercontent.com/skt3623/rit-email-verification-bot/main/docker-compose.yaml
curl -L https://raw.githubusercontent.com/skt3623/rit-email-verification-bot/main/.env.example -o .env
```

#### 2. Generate a hash pepper and configure `.env`
```bash
python3 -c "import secrets; print(secrets.token_hex(32))"
nano .env
```

Fill in your values:
```ini
DISCORD_TOKEN=your_bot_token_here
EMAIL_HASH_PEPPER=your_64_hex_char_pepper

SMTP_HOST=mail.yourdomain.tld
SMTP_PORT=587
SMTP_USERNAME=verify@yourdomain.tld
SMTP_PASSWORD=your_mailcow_mailbox_password
SMTP_FROM=RIT Verification <verify@yourdomain.tld>
SMTP_USE_TLS=false

DB_PATH=/app/data/verify.db
```

#### 3. Configure `docker-compose.yaml`
Update `mail.yourdomain.tld` under `extra_hosts` to match your Mailcow FQDN so the container reaches Mailcow on the host VPS while keeping TLS certificate verification valid:

```yaml
services:
  rit-emailverify:
    image: ghcr.io/skt3623/rit-email-verification-bot:latest
    container_name: rit-emailverify
    restart: unless-stopped
    init: true
    env_file:
      - .env
    environment:
      DB_PATH: /app/data/verify.db
    volumes:
      - verify-data:/app/data
    extra_hosts:
      - "mail.yourdomain.tld:host-gateway"
    security_opt:
      - no-new-privileges:true
    cap_drop:
      - ALL

volumes:
  verify-data:
```

#### 4. Start the bot
```bash
docker compose pull
docker compose up -d
docker compose logs -f
```

---

### Manual Installation

**Requirements:** Python 3.12 or higher

#### 1. Clone the repository
```bash
git clone https://github.com/skt3623/rit-email-verification-bot.git)
cd rit-email-verification-bot
```

#### 2. Create a virtual environment and install dependencies
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

#### 3. Configure `.env` and start
```bash
cp .env.example .env
nano .env
python3 bot.py
```

---

### Configuration Options (`.env`)

Server-specific roles and log channels are stored in SQLite via `/verify-setup`, so `.env` only holds global bot and Mailcow settings.

| Variable | Required | Default | Description |
|----------|:--------:|---------|-------------|
| `DISCORD_TOKEN` | Yes | — | Your Discord Bot Token from the [Discord Developer Portal](https://discord.com/developers/applications) |
| `EMAIL_HASH_PEPPER` | Yes | — | 64-character hex secret used to key HMAC-SHA256 email hashes |
| `SMTP_HOST` | Yes | — | Mailcow FQDN (e.g., `mail.yourdomain.tld`) |
| `SMTP_PORT` | No | `587` | SMTP port (`587` for `STARTTLS`, `465` for implicit `SMTPS`) |
| `SMTP_USERNAME` | Yes | — | Dedicated Mailcow mailbox address (e.g., `verify@yourdomain.tld`) |
| `SMTP_PASSWORD` | Yes | — | Mailcow mailbox password |
| `SMTP_FROM` | Yes | — | Sender header (e.g., `RIT Verification <verify@yourdomain.tld>`) |
| `SMTP_USE_TLS` | No | `false` | `false` for `STARTTLS` (`587`), `true` for implicit `SMTPS` (`465`) |
| `DB_PATH` | No | `./data/verify.db` | Path to the SQLite database (`/app/data/verify.db` in Docker) |


### Discord Developer Portal Setup

**Installation → Default Install Settings → Guild Install.** This controls what the App Directory and the "Add App" button on the bot's profile grant:

- **Scopes:** `bot`, `applications.commands`
- **Permissions:** `Manage Roles`, `View Channels`, `Send Messages`, `Embed Links`

**Bot → Privileged Gateway Intents.** Enable **Server Members Intent** — the bot uses `on_member_join` to restore verified roles for returning members and assign the optional unverified role to new joins.

### Debugging & Troubleshooting

- **View live logs:** Run `docker compose logs -f` to inspect SMTP errors, command sync status, and permission warnings.
- **SMTP connection refused / timeout from Docker:** Ensure your host firewall permits Docker bridge traffic (`172.16.0.0/12`) to reach Mailcow on port `587`/`465`, or attach the container directly to Mailcow's external Docker network (`mailcowdockerized_mailcow-network`).
- **TLS certificate mismatch:** Set `SMTP_HOST` to your Mailcow FQDN (not `localhost` or an IP) and keep the matching `extra_hosts` entry in `docker-compose.yaml`.
- **SQLite permission error on bind mounts:** The container runs as UID/GID `10001`. If replacing the named volume with `./data:/app/data`, run `mkdir -p data && chown -R 10001:10001 data` first.

---

## 👥 Contributors

### Original Developer (EmailVerify)
- **Lars Kaesberg** - [GitHub](https://github.com/lkaesberg)

### Python Rewrite & RIT Maintainer
- **S. Katelyn** - [GitHub](https://github.com/skt3623] and [Website](https://catgirlboobs.gay)

---

## 📜 License

The RIT Email Verification Bot is free software licensed under the [complete hippocratic license](https://firstdonoharm.dev/version/3/0/full.html)

The original upstream project is available at
<https://github.com/lkaesberg/EmailVerify>.

The source for this version is available at
<https://github.com/skt3623/rit-email-verification-bot>.

---

## 💖 Support the Project

If you find this project useful, please consider [buying me a blahaj](https://buymeacoffee.com/sadiearctig) to support ongoing development!

If you want to support the original EmailVerify developer, consider [buying him a pizza](https://www.buymeacoffee.com/sral12486)!

<p align="center">
  Rewritten and maintained with 💜 by <a href="https://catgirlboobs.gay/">S. Katelyn</a>
</p>