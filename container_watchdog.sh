#!/bin/bash
cd /home/user/Doubao/chats/38461899184687618
while true; do
  if ! ps -eo args= | grep -q '^python3 account_console.py$'; then
    setsid nohup python3 account_console.py >> account_console.out 2>&1 < /dev/null &
    echo $! > account_console.pid
    sleep 2
  fi
  if [ ! -f youbangai_queue.stop ]; then
    if ! ps -eo args= | grep -q '^python3 youbangai_queue_vm.py$'; then
      setsid nohup python3 youbangai_queue_vm.py >> youbangai_queue.out 2>&1 < /dev/null &
      echo $! > youbangai_queue.pid
    fi
  fi
  sleep 8
done