#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""交互式切换 Muse 排队注册使用的 Proton 主账号。

用法：
  python3 switch_account.py                 # 交互模式：选择已有账号或输入新账号登录
  python3 switch_account.py --list          # 列出已保存账号
  python3 switch_account.py --use <邮箱>     # 切到已登录过的账号（不重新登录）
  python3 switch_account.py --email <邮箱> --password <密码>   # 非交互登录并切换
"""
import argparse
import datetime
import getpass
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parent
PROTON_DIR = BASE / 'proton-vm'
NOTES_DIR = PROTON_DIR / 'notes'
CONFIG_PATH = BASE / 'proton_account.json'
WATCHDOG = BASE / 'main.py'
WATCHDOG_OUT = BASE / 'youbangai_watchdog.out'
WATCHDOG_PID = BASE / 'youbangai_watchdog.pid'
QUEUE_PID = BASE / 'youbangai_queue.pid'
QUEUE_LOG = BASE / 'youbangai_queue.log'
STOP_PATH = BASE / 'youbangai_queue.stop'
DEFAULT_ACCOUNT = {
    'email': os.environ.get('PROTON_EMAIL', 'ghbf@proton.me'),
    'session': str(PROTON_DIR / 'session_active.json'),
    'proxy': os.environ.get('PROTON_PROXY', 'direct'),
}


def now():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


def strip_secret(text, password):
    if password:
        text = text.replace(password, '***')
    return text


def run(cmd, cwd=None, timeout=150, env=None):
    p = subprocess.run(cmd, cwd=str(cwd) if cwd else None, env=env, timeout=timeout,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       stdin=subprocess.DEVNULL)
    return p.returncode, p.stdout.decode('utf-8', 'replace')


def saved_sessions():
    out = []
    if not PROTON_DIR.exists():
        return out
    for p in sorted(PROTON_DIR.glob('session*.json')):
        try:
            d = json.loads(p.read_text(encoding='utf-8'))
            if d.get('email') and d.get('accessToken'):
                out.append({'email': d['email'], 'session': str(p), 'uid': d.get('uid', '')})
        except Exception:
            pass
    # 去重，同一邮箱优先保留 session_ 开头、路径较新的
    dedup = {}
    for item in out:
        key = item['email'].lower()
        if key not in dedup:
            dedup[key] = item
    return list(dedup.values())


def load_config():
    if CONFIG_PATH.exists():
        try:
            c = json.loads(CONFIG_PATH.read_text(encoding='utf-8'))
            if c.get('email'):
                return c
        except Exception:
            pass
    return dict(DEFAULT_ACCOUNT)


def save_config(email, session_path, proxy='direct'):
    cfg = {
        'email': email,
        'session': str(Path(session_path).absolute()),
        'proxy': proxy or 'direct',
        'updated_at': now(),
    }
    tmp = CONFIG_PATH.with_suffix('.tmp')
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding='utf-8')
    tmp.replace(CONFIG_PATH)


def session_file_for(email):
    local = email.split('@', 1)[0].lower()
    local = re.sub(r'[^a-z0-9]', '', local)[:24] or 'account'
    digest = hashlib.sha1(email.lower().encode()).hexdigest()[:6]
    return PROTON_DIR / f'session_{local}_{digest}.json'


def find_saved(email):
    email = email.strip().lower()
    for s in saved_sessions():
        if s['email'].lower() == email:
            return s
    return None


def maybe_wait_otp(email, session_path, timeout=120):
    """登录后校验能读取邮件（同时验证 session 可用）。"""
    env = dict(os.environ)
    env['PROTON_PROXY'] = 'direct'
    env['PROTON_SESSION'] = str(session_path)
    try:
        out = subprocess.check_output(
            [sys.executable, 'read_otp.py', '__verify__', '0', '3'],
            cwd=str(PROTON_DIR), env=env, stderr=subprocess.STDOUT, timeout=20)
        return True, out.decode('utf-8', 'replace')
    except subprocess.CalledProcessError as e:
        txt = (e.output or b'').decode('utf-8', 'replace')
        # read_otp 未找到验证码也会正常退出；只有会话/解密异常才算失败
        bad = ('未找到登录态' in txt) or ('401' in txt) or ('Unauthorized' in txt) or ('invalid' in txt.lower())
        return (not bad), txt
    except Exception as e:
        return True, str(e)


def login_account(email, password, session_path):
    email = email.strip()
    session_path = Path(session_path)
    env = dict(os.environ)
    env['PROTON_PROXY'] = 'direct'
    env['PROTON_SESSION'] = str(session_path)
    cmd = ['npm', 'start', '--silent', '--', 'login', email, password,
           '--session', str(session_path), '--proxy', 'direct', '--json']
    try:
        rc, out = run(cmd, cwd=PROTON_DIR, timeout=180, env=env)
    except subprocess.TimeoutExpired:
        return False, '登录超时（180 秒）'
    out = strip_secret(out, password)
    ok = False
    if session_path.exists():
        try:
            d = json.loads(session_path.read_text(encoding='utf-8'))
            ok = bool(d.get('accessToken') and d.get('refreshToken') and
                      str(d.get('email', '')).lower() == email.lower())
        except Exception:
            ok = False
    if not ok:
        tail = '\n'.join(out.strip().splitlines()[-8:])
        hint = ''
        if '2FA' in out or 'two-factor' in out.lower() or '验证' in out:
            hint = '\n提示：该账号启用了二次验证，当前纯协议登录不支持 2FA，需要先在 Proton 设置中关闭 2FA 后重试。'
        return False, (tail or f'登录失败（退出码 {rc}）') + hint
    try:
        session_path.chmod(0o600)
    except Exception:
        pass
    return True, out


def proc_lines():
    try:
        out = subprocess.check_output(['ps', '-eo', 'pid=,args='], text=True)
    except Exception:
        return []
    rows = []
    for line in out.splitlines():
        line = line.strip()
        if not line:
            continue
        parts = line.split(None, 1)
        if len(parts) != 2:
            continue
        try:
            rows.append((int(parts[0]), parts[1]))
        except ValueError:
            pass
    return rows


def stop_queue():
    """返回之前是否在运行。"""
    was_running = any(
        ('youbangai_queue_vm.py' in args) or ('youbangai_watchdog.sh' in args)
        for _, args in proc_lines()
    )
    try:
        STOP_PATH.write_text(now() + '\n', encoding='utf-8')
    except Exception:
        pass
    me = os.getpid()
    # 先停 watchdog，避免它把队列拉起来；再停队列及其 read_otp 子进程
    for _ in range(3):
        killed = False
        for pid, args in proc_lines():
            if pid == me:
                continue
            if ('youbangai_watchdog.sh' in args or
                    'youbangai_queue_vm.py' in args or
                    'read_otp.py' in args):
                try:
                    os.kill(pid, signal.SIGTERM)
                    killed = True
                except ProcessLookupError:
                    pass
                except Exception:
                    pass
        if not killed:
            break
        time.sleep(1)
    # 仍存活的强制结束
    for pid, args in proc_lines():
        if pid == me:
            continue
        if ('youbangai_watchdog.sh' in args or
                'youbangai_queue_vm.py' in args or
                'read_otp.py' in args):
            try:
                os.kill(pid, signal.SIGKILL)
            except Exception:
                pass
    time.sleep(0.5)
    return was_running


def start_queue():
    try:
        STOP_PATH.unlink()
    except FileNotFoundError:
        pass
    # 容器内由 main.py 常驻监管；若监管进程不在则尝试拉起（兼容本地运行）
    if not any(('main.py' in args) for _, args in proc_lines()):
        out = open(WATCHDOG_OUT, 'ab')
        p = subprocess.Popen([sys.executable, str(WATCHDOG)], cwd=str(BASE),
                             stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                             start_new_session=True)
        try:
            WATCHDOG_PID.write_text(str(p.pid), encoding='utf-8')
        except Exception:
            pass
    for _ in range(18):
        time.sleep(1)
        if any(('youbangai_queue_vm.py' in args) for _, args in proc_lines()):
            return True
    return False


def show_accounts():
    cfg = load_config()
    sessions = saved_sessions()
    active = cfg.get('email', '').lower()
    print(f'当前账号: {cfg.get("email") or "-"}')
    print(f'当前会话: {cfg.get("session") or "-"}')
    print('已保存账号:')
    if not sessions:
        print('  （无）')
    for i, s in enumerate(sessions, 1):
        mark = '  <- 当前' if s['email'].lower() == active else ''
        print(f'  {i}. {s["email"]}  {Path(s["session"]).name}{mark}')
    return sessions


def apply_account(email, session_path, note=''):
    cfg = load_config()
    old_email = cfg.get('email', '')
    was = stop_queue()
    save_config(email, session_path)
    alive = start_queue()
    cur = load_config()
    print('')
    print(f'已切换主账号: {old_email} -> {cur["email"]}')
    print(f'会话文件: {cur["session"]}')
    print(f'队列状态: {"运行中" if alive else "未启动（稍后会自动重试）"}')
    if note:
        print(f'说明: {note}')
    print('之后每轮别名会自动使用新主账号 + 5位随机字母。')
    return 0


def do_login(email, password):
    email = email.strip()
    if '@' not in email:
        print('邮箱格式不对。')
        return 1
    session_path = session_file_for(email)
    print(f'正在登录 {email}（纯协议，无浏览器交互）...')
    ok, output = login_account(email, password, session_path)
    if not ok:
        print('切换失败，未改动当前账号和队列。')
        print(output)
        return 1
    print(f'登录成功，会话已保存: {session_path.name}')
    return apply_account(email, session_path, '已用新登录的会话切换')


def interactive(sessions):
    print('')
    print('=== 切换 Proton 主账号 ===')
    print('1. 使用已保存的账号（不用输密码）')
    print('2. 登录新的 Proton 账号')
    choice = input('请选择 [1/2，直接回车=2]: ').strip() or '2'
    if choice == '1':
        if not sessions:
            print('没有已保存的账号。')
            return 1
        for i, s in enumerate(sessions, 1):
            print(f'  {i}. {s["email"]}')
        ans = input('输入序号或邮箱: ').strip()
        if ans.isdigit() and 1 <= int(ans) <= len(sessions):
            s = sessions[int(ans) - 1]
        else:
            s = find_saved(ans)
        if not s:
            print('没找到这个账号的会话。')
            return 1
        email = input(f'确认切换到 {s["email"]}？[y/N]: ').strip().lower() or 'y'
        if email != 'y':
            print('已取消。')
            return 0
        return apply_account(s['email'], s['session'], '使用已保存会话')
    email = input('Proton 邮箱: ').strip()
    if not email:
        return 1
    saved = find_saved(email)
    if saved:
        ans = input(f'该账号已有会话（{Path(saved["session"]).name}），直接使用？[Y/n]: ').strip().lower() or 'y'
        if ans == 'y':
            return apply_account(saved['email'], saved['session'], '使用已保存会话')
    password = getpass.getpass('Proton 密码（输入时不显示）: ')
    if not password:
        print('密码为空。')
        return 1
    return do_login(email, password)


def main():
    ap = argparse.ArgumentParser(description='切换 Muse 排队注册使用的 Proton 主账号')
    ap.add_argument('--list', action='store_true', help='列出已保存账号')
    ap.add_argument('--use', metavar='EMAIL', help='切换到已保存的账号，不重新登录')
    ap.add_argument('--email', help='要登录的 Proton 邮箱')
    ap.add_argument('--password', help='Proton 密码（不填则交互输入）')
    args = ap.parse_args()

    sessions = show_accounts()
    if args.list:
        return 0
    print('')
    if args.use:
        s = find_saved(args.use)
        if not s:
            print(f'没找到 {args.use} 的已保存会话。')
            return 1
        return apply_account(s['email'], s['session'], '使用已保存会话')
    if args.email:
        email = args.email.strip()
        saved = find_saved(email)
        if saved and not args.password:
            return apply_account(saved['email'], saved['session'], '使用已保存会话')
        password = args.password or getpass.getpass('Proton 密码（输入时不显示）: ')
        if not password:
            print('密码为空。')
            return 1
        return do_login(email, password)
    return interactive(sessions)


if __name__ == '__main__':
    sys.exit(main())