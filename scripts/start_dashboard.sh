#!/usr/bin/env bash
# Start the Plotly Dash verification dashboard on port 8052.
# Safe to call repeatedly — checks if already running first.

set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "$0")/.." && pwd)"
VENV="$PROJECT_DIR/venv/bin/activate"
PIDFILE="$PROJECT_DIR/.dashboard.pid"
LOGFILE="$PROJECT_DIR/logs/dashboard.log"

mkdir -p "$PROJECT_DIR/logs"

is_running() {
    if [ -f "$PIDFILE" ]; then
        pid=$(cat "$PIDFILE")
        if kill -0 "$pid" 2>/dev/null; then
            return 0
        fi
        rm -f "$PIDFILE"
    fi
    return 1
}

start() {
    if is_running; then
        echo "[dashboard] Already running (PID $(cat "$PIDFILE"))"
        return 0
    fi

    echo "[dashboard] Starting verification dashboard on port 8052..."
    source "$VENV"
    cd "$PROJECT_DIR"
    nohup python -u src/dashboard/verification_dashboard.py >> "$LOGFILE" 2>&1 &
    echo $! > "$PIDFILE"
    echo "[dashboard] Started with PID $!"
}

stop() {
    if is_running; then
        pid=$(cat "$PIDFILE")
        echo "[dashboard] Stopping PID $pid..."
        kill "$pid" 2>/dev/null || true
        rm -f "$PIDFILE"
        echo "[dashboard] Stopped."
    else
        echo "[dashboard] Not running."
    fi
}

case "${1:-start}" in
    start)   start ;;
    stop)    stop ;;
    restart) stop; sleep 1; start ;;
    status)
        if is_running; then
            echo "[dashboard] Running (PID $(cat "$PIDFILE"))"
        else
            echo "[dashboard] Not running"
            exit 1
        fi
        ;;
    *)
        echo "Usage: $0 {start|stop|restart|status}"
        exit 1
        ;;
esac
