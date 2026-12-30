#!/bin/bash
set -e
cd /home/user/Doubao/chats/38461899184687618

if [ -n "$PROTON_SESSION_B64" ]; then
  python3 -c "import base64,os; open('proton-vm/session_active.json','wb').write(base64.b64decode(os.environ['PROTON_SESSION_B64']))"
  chmod 600 proton-vm/session_active.json || true
fi

if [ ! -f proton_account.json ] && [ -n "$PROTON_EMAIL" ]; then
  python3 - <<'PY'
import json, os
cfg = {
    'email': os.environ.get('PROTON_EMAIL', ''),
    'session': 'proton-vm/session_active.json',
    'proxy': os.environ.get('PROTON_PROXY', 'direct') or 'direct',
}
open('proton_account.json', 'w', encoding='utf-8').write(json.dumps(cfg, ensure_ascii=False))
PY
fi

if [ -n "$CONSOLE_KEY" ]; then
  printf '%s' "$CONSOLE_KEY" > console_key.txt
  chmod 600 console_key.txt || true
fi

echo "=========================================="
echo " Muse queue console starting"
echo " port: ${CONSOLE_PORT:-${PORT:-8765}}"
echo "=========================================="
./container_watchdog.sh &
exec tail -f /dev/null
