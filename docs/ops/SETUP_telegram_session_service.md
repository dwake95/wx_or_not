# Keep the Telegram-connected Claude Code session alive

**For:** Dean, or a Claude Code session that is **not** the Telegram one (step 4 stops the Telegram session).
**Machine:** `dwake-ThinkStation-P710`, user `dwake`.
**Why:** on Dec 16 the desktop session ended at about 17:30 after an HDMI fault with the `nouveau` graphics driver. The Telegram session was running in a VS Code terminal, so it ended too, and remote access was lost until Dean was at the machine.

**Goal:** run the Telegram session inside `tmux`, started by a systemd user service that:
- starts at boot without anyone logging in;
- restarts it if it exits;
- doesn't depend on VS Code or the desktop.

The start command stays exactly as it is now:

```
cd ~ && claude --resume 4dc29cb5-ca7b-42bd-945a-b8939b056266 --allow-dangerously-skip-permissions --channels plugin:telegram@claude-plugins-official
```

---

## 1. Check the prerequisites

```
which claude tmux          # note the full path to claude
tmux -V || sudo apt install -y tmux
```

## 2. A wrapper script that restarts Claude if it exits

Create `~/bin/claude-telegram.sh`:

```bash
#!/usr/bin/env bash
# Runs the Telegram-connected Claude Code session; restarts it if it exits.
# The session id lives in ~/.config/claude-telegram.env so it can change without editing this file.
source "$HOME/.profile" 2>/dev/null          # PATH for claude (npm or ~/.local/bin)
source "$HOME/.config/claude-telegram.env"   # defines CLAUDE_SESSION_ID
cd "$HOME"
while true; do
  echo "$(date -Is) starting claude (session $CLAUDE_SESSION_ID)" >> "$HOME/.claude-telegram.log"
  claude --resume "$CLAUDE_SESSION_ID" \
         --allow-dangerously-skip-permissions \
         --channels plugin:telegram@claude-plugins-official
  echo "$(date -Is) claude exited with code $?; restarting in 15 s" >> "$HOME/.claude-telegram.log"
  sleep 15
done
```

```
mkdir -p ~/bin ~/.config
chmod +x ~/bin/claude-telegram.sh
echo 'CLAUDE_SESSION_ID=4dc29cb5-ca7b-42bd-945a-b8939b056266' > ~/.config/claude-telegram.env
```

## 3. The systemd user service

Create `~/.config/systemd/user/claude-telegram.service`:

```ini
[Unit]
Description=Claude Code session connected to Telegram (in tmux)
After=network-online.target
Wants=network-online.target

[Service]
Type=forking
ExecStart=/usr/bin/tmux new-session -d -s telegram %h/bin/claude-telegram.sh
ExecStop=/usr/bin/tmux kill-session -t telegram
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
```

Check that the tmux path matches `which tmux`. Then:

```
sudo loginctl enable-linger dwake     # user services run at boot, without a desktop login
systemctl --user daemon-reload
```

## 4. Switch over (only one instance may run)

Two sessions polling the same Telegram bot will conflict, so:

1. In the VS Code terminal running the Telegram session, exit Claude (`/exit` or Ctrl-C twice).
2. Start the service:
   ```
   systemctl --user enable --now claude-telegram
   systemctl --user status claude-telegram
   ```

## 5. Check it

- `tmux attach -t telegram` should show the session. Detach with **Ctrl-b**, then **d**. Never type `exit` inside it, because that ends Claude, and the script will then restart it 15 seconds later.
- Send a message from Telegram; it should answer.
- **Reboot test:** `sudo reboot`. Without logging in at the desktop, send a Telegram message after about 2 minutes. It should answer.
- The log of starts and restarts is in `~/.claude-telegram.log`.

## 6. Day to day

- **To watch it, or type into it, from VS Code or SSH:** `tmux attach -t telegram`.
- **To start a fresh conversation** when the resumed one gets long: put the new session id in `~/.config/claude-telegram.env`, then `systemctl --user restart claude-telegram`.
- **Run the other sessions in tmux too,** for example `tmux new -s pipeline` and `tmux new -s eoir`, then `claude`. A desktop or VS Code crash then can't end them either.

## 7. A second way in (optional)

Dean prefers Telegram and Claude Code remote control over Tailscale (Dec 16). If either path is kept running, make it a second service like the one above, so the two paths don't fail together. For a plain SSH fallback on the home network only:

```
sudo apt install -y openssh-server
sudo systemctl enable --now ssh
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

Install Tailscale on the phone and the Windows PC as well. Then `ssh dwake@dwake-ThinkStation-P710` works from anywhere, and `tmux attach -t telegram` brings back the session.

## Security note

`--allow-dangerously-skip-permissions` lets the session run commands without asking. Anyone who can message the bot can therefore act on this machine. Confirm that the Telegram plugin accepts messages only from Dean's account (its allowlist or pairing setting), and keep the bot token private.
