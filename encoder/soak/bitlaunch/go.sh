#!/bin/bash
# The soak on a rented BitLaunch machine, driven from a workstation (ssh and rsync only; nothing
# heavy runs locally). usage:
#   go.sh prep IP              key-only sshd, quiet the box (no apt timers, no snapd), upload the
#                              harness, the product's ci/ files, the model and the texts
#   go.sh bin IP DIR           upload paseka-garden and paseka-garden-embed from DIR (static musl)
#   go.sh start IP DUR [OPTS]  start run.sh DUR OPTS detached (nohup setsid); it stops by itself
#   go.sh status IP            driver log tail, load, memory, disk
#   go.sh stop IP              graceful early stop (touches the stop file): summary on partial data
#   go.sh pull IP              copy the results to $SOAK_RESULTS/soak-IP-STAMP/... (incremental)
# Environment:
#   PASEKA_REPO     product repository checkout at the commit under test (prep: its ci/ files)
#   SOAK_KIT      directory with models/paseka-garden-e5-small.paseka-infer and texts/synthetic-664.jsonl (prep)
#   SOAK_STATE    local state (ssh key and config, ledgers); default bitlaunch/state
#   SOAK_RESULTS  where pull puts results; default results/ beside the harness
set -euo pipefail
B=$(cd "$(dirname "$0")" && pwd)
H=$(dirname "$B")
STATE=${SOAK_STATE:-$B/state}
SSH="ssh -F $STATE/ssh/config"
REMOTE=/root/soak
cmd=${1:?usage: go.sh prep|bin|start|status|stop|pull IP ...}; shift
IP=${1:?IP}; shift
case "$cmd" in
  prep)
    : "${PASEKA_REPO:?set PASEKA_REPO to the product checkout}" "${SOAK_KIT:?set SOAK_KIT to the model kit}"
    for _ in $(seq 60); do $SSH -o BatchMode=yes "$IP" true && break; sleep 10; done
    $SSH "$IP" 'printf "PasswordAuthentication no\nKbdInteractiveAuthentication no\nPermitRootLogin prohibit-password\n" > /etc/ssh/sshd_config.d/00-soak-keyonly.conf && (systemctl reload ssh || systemctl reload sshd)
      cloud-init status --wait > /dev/null 2>&1
      systemctl stop unattended-upgrades apt-daily.timer apt-daily-upgrade.timer apt-daily.service apt-daily-upgrade.service snapd.service snapd.socket 2>/dev/null
      systemctl disable unattended-upgrades apt-daily.timer apt-daily-upgrade.timer 2>/dev/null
      mkdir -p /root/soak/harness /root/soak/ci /root/soak/bin /root/soak/data /root/soak/results; nproc; free -m'
    rsync -a -e "$SSH" "$H/soak.py" "$H/soakstats.py" "$H/run.sh" "$IP:$REMOTE/harness/"
    rsync -a -e "$SSH" "$PASEKA_REPO/ci/garden_e2e.py" "$PASEKA_REPO/ci/garden_e2e_lib.py" "$PASEKA_REPO/ci/garden_run.py" \
      "$PASEKA_REPO/ci/inbox_load.py" "$IP:$REMOTE/ci/"
    git -C "$PASEKA_REPO" rev-parse HEAD | $SSH "$IP" "cat > $REMOTE/ci/COMMIT"
    rsync -a -e "$SSH" "$SOAK_KIT/models/paseka-garden-e5-small.paseka-infer" "$SOAK_KIT/texts/synthetic-664.jsonl" "$IP:$REMOTE/data/"
    $SSH "$IP" "cd $REMOTE/data && sha256sum paseka-garden-e5-small.paseka-infer synthetic-664.jsonl; cat $REMOTE/ci/COMMIT"
    ;;
  bin)
    DIR=${1:?DIR}
    rsync -a -e "$SSH" "$DIR/paseka-garden" "$DIR/paseka-garden-embed" "$IP:$REMOTE/bin/"
    $SSH "$IP" "chmod +x $REMOTE/bin/*; cd $REMOTE/bin && file paseka-garden paseka-garden-embed && sha256sum paseka-garden paseka-garden-embed"
    ;;
  start)
    DUR=${1:?DURATION}; shift
    $SSH "$IP" "test ! -e $REMOTE/results/soak/driver.pid || { echo 'a soak already ran here (results/soak exists)'; exit 1; }
      chmod +x $REMOTE/harness/run.sh; nohup setsid $REMOTE/harness/run.sh $DUR $* > /dev/null 2>&1 < /dev/null &"
    ;;
  status)
    $SSH "$IP" "tail -n 5 $REMOTE/results/soak/driver.log; wc -l $REMOTE/results/soak/queries.csv $REMOTE/results/soak/samples.jsonl 2>/dev/null; ls $REMOTE/results/soak/RUN_DONE 2>/dev/null; uptime; free -m | head -2; df -h /root | tail -1"
    ;;
  stop)
    $SSH "$IP" "touch $REMOTE/results/soak/STOP && echo stop file written"
    ;;
  pull)
    DEST=${SOAK_RESULTS:-$H/results}/soak-$IP
    mkdir -p "$DEST"
    rsync -a --partial -e "$SSH" "$IP:$REMOTE/results/soak/" "$DEST/"
    echo "$DEST"
    ;;
  *) echo "unknown command $cmd" >&2; exit 2 ;;
esac
