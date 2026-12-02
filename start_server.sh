#!/usr/bin/env bash
# Start the GANIL DAQ control service in the background.
#
#   ./start_server.sh                 this machine only, port 8008
#   ./start_server.sh --port 8009
#   ./start_server.sh --host 0.0.0.0  the LAN too: anyone reaching it can control the DAQ
#
# Not read-only: it sends the run control its commands (SOAP), writes the ECC
# configuration files and an aws_shell wrapper in the experiment folder.
# Starting or stopping the service itself does not touch a run in progress.
#
# Any option is passed straight through to backend/run.py.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
pidfile="$here/.ganil_daq_monitoring.pid"
logfile="$here/ganil_daq_monitoring.server.log"

if [[ -f "$pidfile" ]]; then
  old="$(cat "$pidfile")"
  # Only a plain process number in range is ever passed to kill (see stop_server.sh);
  # anything else is not a running server, so the check is skipped.
  case "$old" in ''|*[!0-9]*) old="" ;; esac
  if [ -n "$old" ] && [ "$old" -gt 1 ] && [ "$old" -lt 2147483648 ] && kill -0 "$old" 2>/dev/null; then
    echo "Already running as PID $old. Stop it with ./stop_server.sh first." >&2
    exit 1
  fi
fi

if [[ ! -d "$here/frontend/dist" ]]; then
  echo "The UI is not built. Run: cd frontend && npm install && npm run build" >&2
  exit 1
fi

cd "$here/backend"
nohup python3 run.py "$@" >>"$logfile" 2>&1 &
pid=$!
echo "$pid" >"$pidfile"

# Everything from here is reporting, and none of it may take the server down
# with it. Piping this script into `head` closes its stdout early, and under
# `set -o pipefail` the SIGPIPE that follows would abort the script after the
# server had already been started -- leaving it running with nobody holding
# the pid. So the rest is best-effort.
set +e

sleep 2
tail -n 20 "$logfile" 2>/dev/null
echo
echo "PID $pid · log: $logfile"

# Worth checking rather than assuming: a port already in use, or a syntax
# error, exits within the two seconds above and would otherwise be reported
# here as a successful start.
if ! kill -0 "$pid" 2>/dev/null; then
  echo
  echo "It exited immediately. The reason is at the end of $logfile." >&2
  rm -f "$pidfile"
  exit 1
fi
exit 0
