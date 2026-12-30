#!/bin/bash
cd /home/user/Doubao/chats/38461899184687618
while true; do
  if [ -f youbangai_queue.stop ]; then
    sleep 10
    continue
  fi
  if ! ps -eo args | grep -q '^python3 youbangai_queue_vm.py$'; then
    echo "$(date '+%F %T') queue stopped, restarting" >> youbangai_watchdog.log
    setsid nohup python3 youbangai_queue_vm.py >> youbangai_queue.out 2>&1 < /dev/null &
    echo $! > youbangai_queue.pid
  fi
  sleep 10
done
