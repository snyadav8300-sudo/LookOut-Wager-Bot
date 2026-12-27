# LookOut Wager Bot

Unified Python Discord bot merging **Sheet-Wager-Board** and **LookOut** into a single process, using one bot token and one `/healthz` HTTP health server (ready for Render Web Services or Docker).

## Security

Never commit a Discord bot token to this repository. Set `DISCORD_TOKEN` (or `TOKEN`) only as a runtime environment variable in your host (Render, Replit, Docker, or a local untracked `.env`).

## Discord Developer Portal Requirements

- Scopes: `bot`, `applications.commands`
- Privileged Gateway Intents: enable **Message Content Intent** and **Server Members Intent**
- Permissions: Send Messages, Embed Links, Read Message History, Manage Roles (for username submission role assignment), Manage Channels (for `,lockcat` / `,lockall`)

## Prefixes & Server Scope

- **LookOut commands** use prefix `,` and slash commands `/help`, `/assist`, `/setsubmissionchannel`. They are restricted to `ALLOWED_GUILD_ID` (default `1223005329936089139`).
- **Wager leaderboard commands** use prefix `!` (`!lb`) and slash commands `/leaderboard`, `/setup_leaderboard`, `/wager_stats`, `/refresh_wagers`, `/top_wagers`. They work in **any server** the bot is in.

## Commands

### Wager Leaderboard (`!`, any server)
- `!lb` — quick prefix leaderboard (top 100, paginated)
- `/leaderboard` — top 100 wager leaderboard, 25 per page
- `/top_wagers count:25` — show 1–100 top users
- `/wager_stats` — show your total, count, and average wager
- `/setup_leaderboard` — post an auto-updating leaderboard (Administrator only)
- `/refresh_wagers` — bypass cache and refetch the Google Sheet (Administrator only)

### LookOut (`,`, restricted to `ALLOWED_GUILD_ID`)
- `,assist @user` / `/assist user` — send giveaway claim instructions
- `,rules` — post chat rules
- `,bonus` — post the persistent username submission dropdown panel
- `,summary` — post today's username submissions (Administrator only)
- `/setsubmissionchannel [#channel]` — set or reset the submission log channel (Administrator only)
- `,lockcat` / `,lockat` — hide a category from `@everyone` (Administrator only)
- `,unlockcat` — restore a category for `@everyone` (Administrator only)
- `,lockall [reason]` / `,unlockall [reason]` — lock or unlock all text channels (Administrator only)
- `,ping` — check bot latency
- `,help` / `/help` — show all commands

## Running Locally

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
pip install -r requirements.txt
export DISCORD_TOKEN="your-new-token"
python -u -m wager_bot
```

You can also run `python main.py`.

## Deployment

### Render (Blueprint)
1. Connect this repository in Render and deploy using `render.yaml`.
2. Add `DISCORD_TOKEN` in Render's **Environment** tab (`sync: false`).
3. Health checks hit `GET /healthz` on the injected `PORT` (defaults to `10000` locally).

### Docker
```bash
docker build -t lookout-wager-bot .
docker run -e DISCORD_TOKEN="your-new-token" -p 10000:10000 lookout-wager-bot
```

## Tests

```bash
python -m unittest discover -s tests
```
