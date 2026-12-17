# Keep the Telegram-connected Claude Code session alive

**For:** Dean, or a Claude Code session that is **not** the Telegram one (step 5 starts the service, and only one Telegram session may run).
**Machine:** `dwake-ThinkStation-P710`, user `dwake`.
**Why:** on Dec 16 the desktop session ended at about 17:30 after an HDMI fault with the `nouveau` graphics driver. The Telegram session was running in a VS Code terminal, so it ended too, and remote access was lost until Dean was at the machine.

**Goal:** run the Telegram session inside `tmux`, started by a systemd user service that:
- starts at boot without anyone logging in;
- restarts it if it exits;
- doesn't depend on VS Code or the desktop.

The session runs in its own folder, `~/telegram-session`, and continues the most recent conversation there:

```
cd ~/telegram-session && claude --continue --allow-dangerously-skip-permissions --channels plugin:telegram@claude-plugins-official
```

**Why not `~`:** Claude Code asks the workspace trust question for the home folder on every start ("This is your home folder, so Yes lasts for this session only"). An unattended restart or boot would wait on that prompt forever. In any other folder, a "Yes" is remembered.

**Why `--continue`, not `--resume <id>`:** no session id to keep up to date. To start a fresh conversation, type `/clear` inside the session; the next restart continues the new one.

---

## 1. Check the prerequisites

```
which claude tmux          # claude: ~/.local/bin/claude; tmux: /usr/bin/tmux
tmux -V || sudo apt install -y tmux
loginctl show-user dwake -p Linger    # must say Linger=yes, otherwise:
sudo loginctl enable-linger dwake     # user services run at boot, without a desktop login
```

## 2. The session folder, the only place the Telegram plugin is on

Every Claude session with the Telegram plugin on starts its own bot server, and the plugin (0.0.7) stops any earlier server when it starts. Any `claude` you open elsewhere would therefore take the bot from the service. So turn the plugin **off** everywhere else and **on** only in the session folder:

- `~/.claude/settings.json` and this repo's `.claude/settings.json`: `"telegram@claude-plugins-official": false` under `enabledPlugins`.
- `~/telegram-session/.claude/settings.json`:
  ```json
  {
    "enabledPlugins": {
      "telegram@claude-plugins-official": true
    }
  }
  ```

```
mkdir -p ~/telegram-session/.claude
```

Create `~/telegram-session/CLAUDE.md`:

```markdown
# Telegram session

This session is for remote access to this machine via Telegram.

- The pipeline is in `~/projects/weather-model-selector`.
- The decision aid is in `~/projects/eoir-tda`.
- Don't change the repos unless asked.
```

Then, by hand in a terminal, answer the trust prompt once:

```
cd ~/telegram-session && claude
```

Choose **Yes, I trust this folder**, then `/exit`.

## 3. A wrapper script that restarts Claude if it exits

Create `~/bin/claude-telegram.sh`:

```bash
#!/usr/bin/env bash
# Runs the Telegram-connected Claude Code session in ~/telegram-session; restarts it if it exits.
# It continues the most recent conversation there. To start fresh, /clear inside the session.
source "$HOME/.profile" 2>/dev/null          # PATH for claude (~/.local/bin)
export PATH="$HOME/.bun/bin:$PATH"           # bun runs the Telegram plugin; only ~/.bashrc adds it, and that skips non-interactive shells
DIR="$HOME/telegram-session"
PROJ="$HOME/.claude/projects/-home-dwake-telegram-session"   # where Claude keeps this folder's conversations
cd "$DIR"
while true; do
  if compgen -G "$PROJ/*.jsonl" > /dev/null; then
    mode=(--continue)                        # continue the most recent conversation here
  else
    mode=()                                  # nothing to continue yet: plain start, once
  fi
  echo "$(date -Is) starting claude ${mode[*]:-(new conversation)}" >> "$HOME/.claude-telegram.log"
  claude "${mode[@]}" \
         --allow-dangerously-skip-permissions \
         --channels plugin:telegram@claude-plugins-official
  rc=$?   # save it now: the $(date) below would reset $?
  echo "$(date -Is) claude exited with code $rc; restarting in 15 s" >> "$HOME/.claude-telegram.log"
  sleep 15
done
```

```
mkdir -p ~/bin
chmod +x ~/bin/claude-telegram.sh
```

## 4. The systemd user service

Create `~/.config/systemd/user/claude-telegram.service`:

```ini
[Unit]
Description=Claude Code session connected to Telegram (in tmux)
After=network-online.target
Wants=network-online.target

[Service]
Type=forking
ExecStart=/usr/bin/tmux -L telegram new-session -d -s telegram %h/bin/claude-telegram.sh
ExecStop=/usr/bin/tmux -L telegram kill-session -t telegram
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
```

Check that the tmux path matches `which tmux`, then `systemctl --user daemon-reload`.

**Why `-L telegram`:** it gives the service its own tmux server. Without it, if any tmux server is already running, `tmux new-session -d` hands the session to that server and exits; systemd then sees the service as finished and runs `ExecStop`, killing the session within a second. The other way round, if the service's server came up first, your other tmux sessions would live inside the service and a `systemctl --user restart claude-telegram` would kill them too.

## 5. Start it (only one instance may run)

Two sessions polling the same Telegram bot will conflict, so first exit any other Telegram-connected Claude session (`/exit` or Ctrl-C twice), and any session started before step 2 (it still has the plugin loaded). Then:

```
systemctl --user enable --now claude-telegram
systemctl --user status claude-telegram
```

## 6. Check it

- `tmux -L telegram attach -t telegram` should show the session. Detach with **Ctrl-b**, then **d**. Never type `exit` inside it, because that ends Claude, and the script will then restart it 15 seconds later.
- Send a message from Telegram; it should answer.
- **Reboot test:** `sudo reboot`. Without logging in at the desktop, send a Telegram message after about 2 minutes. It should answer.
- The log of starts and restarts, with exit codes, is in `~/.claude-telegram.log`.

## 7. Day to day

- **To watch it, or type into it, from VS Code or SSH:** `tmux -L telegram attach -t telegram`. (Plain `tmux attach` won't find it: it is on its own tmux server.)
- **To start a fresh conversation** when the current one gets long: `/clear` inside the session. Restarts continue the most recent conversation in `~/telegram-session`.
- **To restart it:** `systemctl --user restart claude-telegram`.
- **Run the other sessions in tmux too,** for example `tmux new -s pipeline` and `tmux new -s eoir`, then `claude`. A desktop or VS Code crash then can't end them either.

## 8. A second way in (optional)

Dean prefers Telegram and Claude Code remote control over Tailscale (Dec 16). If either path is kept running, make it a second service like the one above, so the two paths don't fail together. For a plain SSH fallback on the home network only:

```
sudo apt install -y openssh-server
sudo systemctl enable --now ssh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Install Tailscale on the phone and the Windows PC as well. Then `ssh dwake@dwake-ThinkStation-P710` works from anywhere, and `tmux -L telegram attach -t telegram` brings back the session.

## Security note

`--allow-dangerously-skip-permissions` lets the session run commands without asking. Anyone who can message the bot can therefore act on this machine. Confirm that the Telegram plugin accepts messages only from Dean's account (its allowlist or pairing setting), and keep the bot token private.
