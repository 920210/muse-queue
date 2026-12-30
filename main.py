#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BotKeep / 通用 PaaS 入口：准备环境并常驻监管控制台和排队进程。"""
import base64
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROTON_DIR = BASE / 'proton-vm'
SESSION_PATH = PROTON_DIR / 'session_active.json'
ACCOUNT_CFG = BASE / 'proton_account.json'
KEY_PATH = BASE / 'console_key.txt'
STOP_PATH = BASE / 'youbangai_queue.stop'
PROCS = {}
RUNNING = True


def log(msg):
    print(f'[main] {msg}', flush=True)


def prepare():
    PROTON_DIR.mkdir(parents=True, exist_ok=True)
    # Proton 会话：从平台环境变量写入持久盘（不写进镜像）
    b64 = (os.environ.get('PROTON_SESSION_B64') or '').strip()
    if b64:
        try:
            raw = base64.b64decode(b64)
            obj = json.loads(raw)
            SESSION_PATH.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding='utf-8')
            try:
                SESSION_PATH.chmod(0o600)
            except Exception:
                pass
            log('wrote Proton session from PROTON_SESSION_B64')
        except Exception as e:
            log(f'PROTON_SESSION_B64 decode failed: {e}')
    # 控制台 key
    key = (os.environ.get('CONSOLE_KEY') or '').strip()
    if key:
        KEY_PATH.write_text(key, encoding='utf-8')
        try:
            KEY_PATH.chmod(0o600)
        except Exception:
            pass
    # 当前 Proton 账号配置
    email = (os.environ.get('PROTON_EMAIL') or '').strip()
    if not email and SESSION_PATH.exists():
        try:
            email = json.loads(SESSION_PATH.read_text(encoding='utf-8')).get('email', '')
        except Exception:
            email = ''
    email = email or 'ghbf@proton.me'
    proxy = (os.environ.get('PROTON_PROXY') or 'direct').strip() or 'direct'
    cfg = {'email': email, 'session': str(SESSION_PATH), 'proxy': proxy}
    if not ACCOUNT_CFG.exists() or os.environ.get('FORCE_ACCOUNT_CONFIG') == '1':
        ACCOUNT_CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    else:
        try:
            old = json.loads(ACCOUNT_CFG.read_text(encoding='utf-8'))
            old['session'] = str(SESSION_PATH)
            old['proxy'] = proxy
            if email:
                old['email'] = email
            ACCOUNT_CFG.write_text(json.dumps(old, ensure_ascii=False, indent=2), encoding='utf-8')
        except Exception:
            ACCOUNT_CFG.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    # 如果基础数据文件不在（如通过 API 仅上传代码），补一个默认基线
    baseline = BASE / 'youbangai_count_baseline.json'
    if not baseline.exists():
        baseline.write_text('{"baseline_after_round": 52}', encoding='utf-8')
    log(f'ready; session_exists={SESSION_PATH.exists()} email={email} proxy={proxy} port={os.environ.get("PORT") or os.environ.get("CONSOLE_PORT") or "8765"}')


def start_proc(name, script, log_name):
    out_path = BASE / log_name
    out = open(out_path, 'ab', buffering=0)
    p = subprocess.Popen([sys.executable, str(BASE / script)], cwd=str(BASE),
                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=False)
    PROC_FILES[name] = out
    PROCS[name] = p
    log(f'started {name} pid={p.pid}')
    return p


PROC_FILES = {}


def stop_all():
    for name, p in list(PROCS.items()):
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass
    time.sleep(1)
    for name, p in list(PROCS.items()):
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass


def on_signal(signum, frame):
    global RUNNING
    RUNNING = False


def main():
    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)
    prepare()
    while RUNNING:
        # 控制台进程
        p = PROCS.get('console')
        if p is None or p.poll() is not None:
            if p is not None:
                log(f'console exited code={p.returncode}, restarting')
            start_proc('console', 'account_console.py', 'account_console.out')
        # 队列进程（受 stop 标记控制）
        if STOP_PATH.exists():
            q = PROCS.get('queue')
            if q is not None and q.poll() is None:
                try:
                    q.terminate()
                    q.wait(timeout=5)
                except Exception:
                    try:
                        q.kill()
                    except Exception:
                        pass
                log('queue paused (stop marker)')
        else:
            q = PROCS.get('queue')
            if q is None or q.poll() is not None:
                if q is not None:
                    log(f'queue exited code={q.returncode}, restarting')
                start_proc('queue', 'youbangai_queue_vm.py', 'youbangai_queue.out')
        time.sleep(4)
    stop_all()


if __name__ == '__main__':
    main()
