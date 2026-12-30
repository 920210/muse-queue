#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Muse 排队注册 · 彩色换号控制台（浏览器访问，无需命令行）。"""
import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
from contextlib import redirect_stdout
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse
import urllib.request

BASE = Path('/home/user/Doubao/chats/38461899184687618')
sys.path.insert(0, str(BASE))
import switch_account as sw  # noqa: E402

ROUNDS_PATH = BASE / 'youbangai_queue_rounds.jsonl'
BASELINE_PATH = BASE / 'youbangai_count_baseline.json'
LOG_PATH = BASE / 'youbangai_queue.log'
KEY_PATH = BASE / 'console_key.txt'
PORT = int(os.environ.get('CONSOLE_PORT') or os.environ.get('PORT') or '8765')

if KEY_PATH.exists():
    CONSOLE_KEY = KEY_PATH.read_text(encoding='utf-8').strip()
else:
    CONSOLE_KEY = secrets.token_urlsafe(12)
    KEY_PATH.write_text(CONSOLE_KEY, encoding='utf-8')
    try:
        KEY_PATH.chmod(0o600)
    except Exception:
        pass

LOCK = threading.Lock()
TASK = {'status': 'idle', 'message': '', 'email': '', 'started_at': '', 'finished_at': '', 'ok': False}


def read_baseline():
    try:
        d = json.loads(BASELINE_PATH.read_text(encoding='utf-8'))
        return int(d.get('baseline_after_round', 52))
    except Exception:
        return 52


def read_rounds(limit=12):
    rows = []
    try:
        with open(ROUNDS_PATH, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        rows.append(json.loads(line))
                    except Exception:
                        pass
    except Exception:
        pass
    baseline = read_baseline()
    new_rows = [r for r in rows if int(r.get('round', 0)) > baseline]
    new_success = [r for r in new_rows if r.get('status') == 'success']
    out = []
    for r in rows[-limit:][::-1]:
        out.append({
            'round': r.get('round'),
            'email': r.get('email', ''),
            'status': r.get('status', ''),
            'account_id': r.get('account_id', '') or '',
            'invite_code': r.get('invite_code', '') or '',
            'error': (r.get('error', '') or '')[:120],
            'is_new': int(r.get('round', 0)) > baseline,
        })
    return {
        'total_rounds': len(rows),
        'last_round': rows[-1].get('round') if rows else 0,
        'baseline_after_round': baseline,
        'new_rounds_count': len(new_rows),
        'new_successes': len(new_success),
        'new_success_list': [{'round': r.get('round'), 'email': r.get('email'),
                              'account_id': r.get('account_id', ''), 'invite_code': r.get('invite_code', '')}
                             for r in new_success],
        'recent': out,
    }


def proc_alive(pattern):
    try:
        out = subprocess.check_output(['ps', '-eo', 'args='], text=True)
        return any(pattern in line for line in out.splitlines())
    except Exception:
        return False


def read_log_tail(n=8):
    try:
        lines = LOG_PATH.read_text(encoding='utf-8', errors='replace').splitlines()
        return lines[-n:]
    except Exception:
        return []


def build_state():
    cfg = sw.load_config()
    sessions = sw.saved_sessions()
    active = str(cfg.get('email', '')).lower()
    accts = []
    for s in sessions:
        accts.append({
            'email': s['email'],
            'session': Path(s['session']).name,
            'active': s['email'].lower() == active,
        })
    # 当前账号即使还没有 session 文件也展示
    if active and not any(a['email'].lower() == active for a in accts):
        accts.insert(0, {'email': cfg.get('email', ''), 'session': Path(cfg.get('session', '')).name, 'active': True})
    q_alive = proc_alive('youbangai_queue_vm.py')
    w_alive = proc_alive('youbangai_watchdog.sh')
    paused = sw.STOP_PATH.exists()
    if q_alive:
        q_state, q_label = 'running', '运行中'
    elif paused:
        q_state, q_label = 'paused', '已暂停'
    else:
        q_state, q_label = 'stopped', '未运行'
    return {
        'now': time.strftime('%Y-%m-%d %H:%M:%S'),
        'active_email': cfg.get('email', ''),
        'active_session': Path(cfg.get('session', '')).name,
        'accounts': accts,
        'queue': {'alive': q_alive, 'watchdog': w_alive, 'paused': paused,
                  'state': q_state, 'label': q_label},
        'rounds': read_rounds(),
        'log_tail': read_log_tail(),
        'task': dict(TASK),
        'proxy': cfg.get('proxy', 'direct'),
    }


def run_task(kind, email='', password='', session_path=None):
    with LOCK:
        if TASK.get('status') == 'running':
            return False
        TASK.update({'status': 'running', 'ok': False, 'email': email,
                     'message': '正在切换账号…' if kind == 'use' else '正在登录新账号（纯协议）…',
                     'started_at': time.strftime('%H:%M:%S'), 'finished_at': ''})

    def worker():
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                if kind == 'use':
                    rc = sw.apply_account(email, session_path, '使用已保存会话')
                    ok = (rc == 0)
                    msg = '已切换账号，队列已重启。'
                else:
                    sp = sw.session_file_for(email)
                    ok, out = sw.login_account(email, password, sp)
                    if ok:
                        rc = sw.apply_account(email, sp, '已用新登录的会话切换')
                        ok = (rc == 0)
                        msg = '登录成功，已切换账号并重启队列。'
                    else:
                        msg = out.strip().splitlines()[-1] if out.strip() else '登录失败'
            stdout_text = buf.getvalue().strip()
            with LOCK:
                TASK.update({
                    'status': 'done' if ok else 'error',
                    'ok': ok,
                    'message': msg if ok else ('登录失败：' + msg),
                    'detail': stdout_text[-1200:],
                    'finished_at': time.strftime('%H:%M:%S'),
                })
        except Exception as e:
            with LOCK:
                TASK.update({'status': 'error', 'ok': False,
                             'message': f'出错了：{e}',
                             'detail': traceback.format_exc()[-1200:],
                             'finished_at': time.strftime('%H:%M:%S')})

    threading.Thread(target=worker, daemon=True).start()
    return True


PAGE = r'''<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>Muse 排队注册 · 换号控制台</title>
<style>
:root{
  --bg:#070b1a; --bg2:#0d1430; --card:rgba(18,26,56,.78); --line:rgba(120,150,255,.18);
  --txt:#e8edff; --dim:#8c9bc7; --cyan:#22d3ee; --violet:#8b5cf6; --pink:#f472b6;
  --green:#34d399; --amber:#fbbf24; --red:#fb7185; --blue:#60a5fa;
}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Microsoft YaHei","Noto Sans SC",sans-serif;
  color:var(--txt); min-height:100vh; background:
    radial-gradient(1100px 600px at 8% -8%, rgba(139,92,246,.32), transparent 60%),
    radial-gradient(900px 560px at 100% 0%, rgba(34,211,238,.20), transparent 58%),
    radial-gradient(800px 600px at 50% 110%, rgba(244,114,182,.15), transparent 60%),
    linear-gradient(160deg,#070b1a 0%,#0b1130 48%,#080d20 100%);
  background-attachment:fixed; padding:20px 14px 48px;
}
.wrap{max-width:1080px;margin:0 auto}
.topbar{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:18px;flex-wrap:wrap}
.brand{display:flex;align-items:center;gap:12px}
.logo{width:44px;height:44px;border-radius:14px;background:linear-gradient(135deg,var(--cyan),var(--violet) 55%,var(--pink));
  box-shadow:0 0 28px rgba(139,92,246,.55);display:grid;place-items:center;font-weight:800;font-size:18px;color:#06101f}
h1{font-size:20px;margin:0;letter-spacing:.3px}
.sub{font-size:12px;color:var(--dim);margin-top:3px}
.pill{display:inline-flex;align-items:center;gap:7px;padding:7px 13px;border-radius:999px;font-size:12.5px;font-weight:700;
  border:1px solid var(--line);background:rgba(15,23,52,.7);color:var(--dim)}
.pill .dot{width:8px;height:8px;border-radius:50%;background:var(--dim)}
.pill.running{color:#a7f3d0;border-color:rgba(52,211,153,.35);background:rgba(16,185,129,.12)}
.pill.running .dot{background:var(--green);box-shadow:0 0 10px var(--green);animation:pulse 1.3s infinite}
.pill.stopped{color:#fecdd3;border-color:rgba(251,113,133,.35);background:rgba(244,63,94,.1)}
.pill.stopped .dot{background:var(--red)}
.pill.paused{color:#fde68a;border-color:rgba(251,191,36,.35);background:rgba(245,158,11,.1)}
.pill.paused .dot{background:var(--amber)}
@keyframes pulse{0%,100%{opacity:1}50%{opacity:.4}}

.hero{display:grid;grid-template-columns:1.25fr 1fr;gap:14px;margin-bottom:14px}
.card{position:relative;border:1px solid var(--line);border-radius:20px;padding:18px;
  background:linear-gradient(180deg,rgba(22,31,67,.82),rgba(12,19,44,.82));
  box-shadow:0 18px 50px rgba(2,6,23,.45), inset 0 1px 0 rgba(255,255,255,.04);overflow:hidden}
.card::before{content:"";position:absolute;inset:0 0 auto 0;height:1px;background:linear-gradient(90deg,transparent,var(--cyan),var(--violet),var(--pink),transparent);opacity:.7}
.label{font-size:12px;color:var(--dim);letter-spacing:1px;text-transform:uppercase;margin-bottom:10px;display:flex;align-items:center;gap:6px}
.account-line{display:flex;align-items:center;gap:12px}
.avatar{width:42px;height:42px;border-radius:50%;background:linear-gradient(135deg,#22d3ee,#8b5cf6);display:grid;place-items:center;font-weight:800;color:#071021;flex:0 0 auto}
.email{font-size:17px;font-weight:700;word-break:break-all}
.small{font-size:12px;color:var(--dim);margin-top:3px}
.stats{display:grid;grid-template-columns:repeat(2,1fr);gap:10px}
.stat{border:1px solid rgba(120,150,255,.14);border-radius:16px;padding:12px 13px;background:rgba(9,15,38,.6)}
.stat .num{font-size:26px;font-weight:800;line-height:1.1;background:linear-gradient(135deg,#67e8f9,#a78bfa 60%,#f9a8d4);-webkit-background-clip:text;background-clip:text;color:transparent}
.stat .cap{font-size:11.5px;color:var(--dim);margin-top:5px}

.grid2{display:grid;grid-template-columns:1fr 1fr;gap:14px;margin-bottom:14px}
h2{font-size:15px;margin:0 0 12px;display:flex;align-items:center;gap:8px}
h2 .ic{width:26px;height:26px;border-radius:9px;display:grid;place-items:center;font-size:13px;background:linear-gradient(135deg,rgba(34,211,238,.22),rgba(139,92,246,.28));border:1px solid rgba(120,150,255,.25)}
.saved{display:flex;flex-direction:column;gap:9px}
.acct{display:flex;align-items:center;justify-content:space-between;gap:10px;padding:11px 12px;border-radius:14px;border:1px solid rgba(120,150,255,.16);background:rgba(9,15,38,.55)}
.acct.current{border-color:rgba(52,211,153,.45);background:linear-gradient(90deg,rgba(16,185,129,.13),rgba(9,15,38,.55))}
.acct .em{font-size:13.5px;font-weight:650;word-break:break-all}
.tag{font-size:10.5px;padding:2px 7px;border-radius:999px;background:rgba(52,211,153,.16);color:#a7f3d0;margin-left:6px;vertical-align:middle}
.btn{cursor:pointer;border:none;border-radius:12px;padding:9px 14px;font-size:13px;font-weight:700;color:#06101f;
  background:linear-gradient(135deg,#22d3ee,#8b5cf6);box-shadow:0 6px 18px rgba(99,102,241,.32);transition:transform .15s,filter .15s;white-space:nowrap}
.btn:hover{transform:translateY(-1px);filter:brightness(1.08)}
.btn:disabled{opacity:.45;cursor:not-allowed;transform:none;filter:none}
.btn.ghost{background:rgba(99,102,241,.14);color:#c7d2fe;border:1px solid rgba(120,150,255,.3);box-shadow:none}
.btn.full{width:100%;padding:13px;font-size:15px;border-radius:14px}

form{display:flex;flex-direction:column;gap:11px}
.field label{display:block;font-size:12px;color:var(--dim);margin-bottom:6px}
.inputwrap{position:relative}
input{width:100%;padding:12px 13px;border-radius:13px;border:1px solid rgba(120,150,255,.24);background:rgba(7,12,30,.78);
  color:var(--txt);font-size:14.5px;outline:none;transition:border .2s,box-shadow .2s}
input::placeholder{color:#5c6a96}
input:focus{border-color:rgba(34,211,238,.65);box-shadow:0 0 0 3px rgba(34,211,238,.14)}
.eye{position:absolute;right:10px;top:50%;transform:translateY(-50%);background:none;border:none;color:var(--dim);cursor:pointer;font-size:13px;padding:6px}
.hint{font-size:11.5px;color:var(--dim);line-height:1.55}

.span2{grid-column:1/-1}
.task{margin-top:12px;padding:11px 13px;border-radius:13px;border:1px solid rgba(120,150,255,.2);background:rgba(9,15,38,.6);font-size:13px;display:none}
.task.show{display:block}
.task.success{border-color:rgba(52,211,153,.45);background:rgba(16,185,129,.10);color:#a7f3d0}
.task.error{border-color:rgba(251,113,133,.45);background:rgba(244,63,94,.10);color:#fecdd3}
.task.running{border-color:rgba(34,211,238,.45);background:rgba(34,211,238,.08);color:#a5f3fc}
.spinner{display:inline-block;width:12px;height:12px;border:2px solid rgba(34,211,238,.3);border-top-color:var(--cyan);border-radius:50%;animation:spin .8s linear infinite;vertical-align:-2px;margin-right:6px}
@keyframes spin{to{transform:rotate(360deg)}}
.rounds{display:flex;flex-direction:column;gap:7px;max-height:330px;overflow:auto}
.row{display:grid;grid-template-columns:52px 1fr auto;gap:10px;align-items:center;padding:9px 11px;border-radius:12px;background:rgba(9,15,38,.5);border:1px solid rgba(120,150,255,.10);font-size:12.5px}
.row .rnd{color:var(--dim);font-weight:700}
.row .mail{word-break:break-all;font-size:12.5px}
.badge{font-size:11px;font-weight:700;padding:3px 9px;border-radius:999px;white-space:nowrap}
.b-success{background:rgba(52,211,153,.18);color:#6ee7b7}
.b-incomplete,.b-card,.b-waitlist{background:rgba(251,191,36,.16);color:#fcd34d}
.b-verify_failed,.b-error{background:rgba(251,113,133,.16);color:#fda4af}
.b-other{background:rgba(96,165,250,.16);color:#93c5fd}
.term{background:rgba(3,7,20,.88);border:1px solid rgba(34,211,238,.18);border-radius:14px;padding:12px;font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-size:11.5px;line-height:1.65;max-height:180px;overflow:auto;color:#9fb3d9}
.term .hi{color:#67e8f9}
.btn.sm{padding:6px 10px;font-size:11.5px;border-radius:9px}
.btn.danger{background:rgba(244,63,94,.14);color:#fecdd3;border:1px solid rgba(251,113,133,.35);box-shadow:none}
.success-list{display:flex;flex-direction:column;gap:8px}
.acct-actions{display:flex;gap:6px;align-items:center;flex-wrap:wrap;justify-content:flex-end}
.footer{text-align:center;color:#56638c;font-size:11.5px;margin-top:18px}
@media (max-width:760px){.hero,.grid2{grid-template-columns:1fr}.wrap{padding:0}body{padding:16px 10px 40px}}
</style>
</head>
<body>
<div class="wrap">
  <div class="topbar">
    <div class="brand">
      <div class="logo">M</div>
      <div>
        <h1>Muse 排队注册 · 换号控制台</h1>
        <div class="sub">填写 Proton 账号密码即可换号，全程自动登录与收码</div>
      </div>
    </div>
    <div id="queuePill" class="pill"><span class="dot"></span><span id="queueTxt">读取中…</span></div>
  </div>

  <div class="hero">
    <div class="card">
      <div class="label">当前主账号</div>
      <div class="account-line">
        <div class="avatar" id="avatar">P</div>
        <div>
          <div class="email" id="activeEmail">-</div>
          <div class="small" id="activeSession">会话：-</div>
        </div>
      </div>
      <div id="task" class="task"></div>
    </div>
    <div class="card">
      <div class="label">实时数据</div>
      <div class="stats">
        <div class="stat"><div class="num" id="newSuccess">0</div><div class="cap">换号后新成功</div></div>
        <div class="stat"><div class="num" id="lastRound">0</div><div class="cap">当前轮次</div></div>
      </div>
    </div>
  </div>

  <div class="card" style="margin-bottom:14px">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;margin-bottom:12px">
      <h2 style="margin:0"><span class="ic">✓</span>成功账号</h2>
      <button class="btn sm" id="copyAllSuccess" type="button">复制全部成功账号</button>
    </div>
    <div class="success-list" id="successList"><div class="hint">读取中…</div></div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2><span class="ic">✦</span>填写账号密码换号</h2>
      <form id="loginForm" autocomplete="off">
        <div class="field">
          <label>Proton 主邮箱</label>
          <input id="email" type="email" inputmode="email" placeholder="例如：yourname@proton.me" required autocomplete="off">
        </div>
        <div class="field">
          <label>Proton 密码</label>
          <div class="inputwrap">
            <input id="password" type="password" placeholder="输入密码，仅用于本次登录" required autocomplete="new-password">
            <button type="button" class="eye" id="eye">显示</button>
          </div>
        </div>
        <button class="btn full" id="loginBtn" type="submit">登录并切换账号</button>
        <div class="hint">登录使用纯协议，不需要浏览器。登录成功后自动停旧队列、切换账号并重启。若该邮箱已登录过，直接点下方“使用此账号”即可。</div>
      </form>
    </div>

    <div class="card">
      <h2><span class="ic">☰</span>已保存的账号</h2>
      <div class="saved" id="savedList"><div class="hint">读取中…</div></div>
    </div>
  </div>

  <div class="grid2">
    <div class="card">
      <h2><span class="ic">◷</span>最近轮次</h2>
      <div class="rounds" id="rounds"><div class="hint">读取中…</div></div>
    </div>
    <div class="card">
      <h2><span class="ic">›_</span>队列控制台</h2>
      <div class="acct-actions" style="justify-content:flex-start;margin-bottom:10px">
        <button class="btn danger sm" id="stopQueueBtn" type="button">停止队列</button>
        <button class="btn sm" id="startQueueBtn" type="button">启动队列</button>
      </div>
      <div class="term" id="log">读取中…</div>
      <div class="hint" style="margin-top:10px">队列状态、轮次结果每 3 秒自动刷新。</div>
    </div>
  </div>
  <div class="footer">Muse 排队注册控制台 · 仅限本人使用</div>
</div>

<script>
const $ = s => document.querySelector(s);
let lastTaskKey = '';
let busy = false;

function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c])); }
function statusText(s){
  return ({success:'成功', incomplete:'资料未完成', card:'需绑卡', waitlist:'候补', verify_failed:'验证码失败', error:'出错'}[s]) || s;
}
function badgeClass(s){ return ['success','incomplete','card','waitlist','verify_failed','error'].includes(s) ? 'b-'+s : 'b-other'; }
let lastState = null;

async function copyText(text){
  try {
    if(navigator.clipboard && window.isSecureContext){
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch(e){}
  try {
    const ta = document.createElement('textarea');
    ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
    document.body.appendChild(ta); ta.focus(); ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch(e){ return false; }
}
function successLine(s){
  return (s.email || '') + ' | Account ID: ' + (s.account_id || '-') + ' | 邀请码: ' + (s.invite_code || '-');
}

async function api(path, opts){
  const r = await fetch(path, Object.assign({headers:{'Content-Type':'application/json'}}, opts||{}));
  if(!r.ok) throw new Error('HTTP '+r.status);
  return await r.json();
}

function render(st){
  lastState = st;
  const q = st.queue;
  const pill = $('#queuePill');
  pill.className = 'pill ' + q.state;
  $('#queueTxt').textContent = '队列' + q.label + (q.alive ? ' · 第 ' + st.rounds.last_round + ' 轮' : '');
  $('#activeEmail').textContent = st.active_email || '-';
  $('#avatar').textContent = (st.active_email || 'P').slice(0,1).toUpperCase();
  $('#activeSession').textContent = '会话：' + (st.active_session || '-');
  $('#newSuccess').textContent = st.rounds.new_successes;
  $('#lastRound').textContent = st.rounds.last_round;

  const t = st.task;
  const key = t.status + '|' + t.started_at + '|' + t.message;
  const taskEl = $('#task');
  if(t.status !== 'idle' && t.status !== ''){
    taskEl.className = 'task show ' + (t.status === 'running' ? 'running' : t.ok ? 'success' : 'error');
    const spin = t.status === 'running' ? '<span class="spinner"></span>' : '';
    taskEl.innerHTML = spin + esc(t.message) + (t.finished_at ? ' <span style="opacity:.6">· ' + esc(t.finished_at) + '</span>' : '');
  } else { taskEl.className = 'task'; }
  busy = t.status === 'running';
  document.querySelectorAll('button').forEach(b => { if(b.classList.contains('btn')) b.disabled = busy; });
  document.querySelectorAll('button[data-email], button[data-delete], button[data-copy-success]').forEach(b => { b.disabled = busy; });
  if($('#stopQueueBtn')) $('#stopQueueBtn').disabled = busy || !q.alive;
  if($('#startQueueBtn')) $('#startQueueBtn').disabled = busy || q.alive;

  const sEl = $('#successList');
  const slist = st.rounds.new_success_list || [];
  if(!slist.length){ sEl.innerHTML = '<div class="hint">暂无新增成功账号</div>'; }
  else {
    sEl.innerHTML = slist.map((s, i) => `
      <div class="acct">
        <div><div class="em">${esc(s.email)}<span class="tag">第 ${esc(s.round)} 轮</span></div>
        <div class="small" style="margin-top:3px">Account ID: ${esc(s.account_id || '-')} · 邀请码：${esc(s.invite_code || '-')}</div></div>
        <button class="btn ghost sm" data-copy-success="${i}" type="button">复制</button>
      </div>`).join('');
  }

  const saved = $('#savedList');
  if(!st.accounts.length){ saved.innerHTML = '<div class="hint">还没有保存的账号</div>'; }
  else {
    saved.innerHTML = st.accounts.map(a => `
      <div class="acct ${a.active?'current':''}">
        <div><div class="em">${esc(a.email)}${a.active?'<span class="tag">当前</span>':''}</div>
        <div class="small" style="margin-top:3px">${esc(a.session)}</div></div>
        <div class="acct-actions">
          ${a.active ? '<span class="tag" style="background:rgba(34,211,238,.14);color:#a5f3fc">使用中</span>' :
            `<button class="btn ghost sm" data-email="${esc(a.email)}">使用此账号</button><button class="btn danger sm" data-delete="${esc(a.email)}">删除</button>`}
        </div>
      </div>`).join('');
    saved.querySelectorAll('button[data-email]').forEach(b => b.onclick = () => useSaved(b.dataset.email));
    saved.querySelectorAll('button[data-delete]').forEach(b => b.onclick = () => deleteAccount(b.dataset.delete));
  }

  const rEl = $('#rounds');
  if(!st.rounds.recent.length) rEl.innerHTML = '<div class="hint">暂无轮次</div>';
  else rEl.innerHTML = st.rounds.recent.map(r => `
    <div class="row">
      <span class="rnd">#${esc(r.round)}</span>
      <span class="mail">${esc(r.email || '-')}${r.account_id?'<div class="small">ID '+esc(r.account_id)+'</div>':''}</span>
      <span class="badge ${badgeClass(r.status)}">${esc(statusText(r.status))}</span>
    </div>`).join('');

  $('#log').innerHTML = (st.log_tail || ['暂无日志']).map(l => {
    let x = esc(l);
    x = x.replace(/(第 \d+ 轮)/g, '<span class="hi">$1</span>');
    x = x.replace(/(收到验证码 \d+)/g, '<span style="color:#6ee7b7">$1</span>');
    x = x.replace(/(成功|success)/g, '<span style="color:#6ee7b7">$1</span>');
    return '<div>' + x + '</div>';
  }).join('');
}

async function refresh(){
  try { render(await api('/api/state')); } catch(e) { $('#queueTxt').textContent = '连接中断，重试中…'; }
}

async function post(path, body){
  return await api(path, {method:'POST', body: JSON.stringify(body||{})});
}

$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  if(busy) return;
  const email = $('#email').value.trim();
  const password = $('#password').value;
  if(!email || !password) return;
  $('#loginBtn').textContent = '正在登录…';
  try {
    const r = await post('/api/switch', {email, password});
    if(!r.ok){ alert(r.message || '当前有任务进行中'); }
    else { $('#password').value = ''; }
  } catch(e){ alert('请求失败：' + e.message); }
  $('#loginBtn').textContent = '登录并切换账号';
  refresh();
});

async function useSaved(email){
  if(busy) return;
  if(!confirm('确定切换到 ' + email + ' ？')) return;
  try {
    const r = await post('/api/use', {email});
    if(!r.ok) alert(r.message || '当前有任务进行中');
  } catch(e){ alert('请求失败：' + e.message); }
  refresh();
}

async function deleteAccount(email){
  if(busy) return;
  if(!confirm('确定删除已保存的邮箱 ' + email + ' 吗？\n删除后需要重新登录才能再次使用。')) return;
  try {
    const r = await post('/api/delete_account', {email});
    if(!r.ok){ alert(r.message || '删除失败'); return; }
    alert(r.message || ('已删除 ' + email));
  } catch(e){ alert('请求失败：' + e.message); }
  refresh();
}

$('#copyAllSuccess').addEventListener('click', async () => {
  const list = (lastState && lastState.rounds.new_success_list) || [];
  if(!list.length){ alert('暂无新增成功账号'); return; }
  const text = list.map(successLine).join('\n');
  const btn = $('#copyAllSuccess');
  const ok = await copyText(text);
  if(!ok){ alert('复制失败，请手动长按复制'); return; }
  const old = btn.textContent;
  btn.textContent = '已复制 ✓';
  setTimeout(() => { btn.textContent = old; }, 1600);
});

$('#successList').addEventListener('click', async e => {
  const b = e.target.closest('button[data-copy-success]');
  if(!b || !lastState) return;
  const idx = Number(b.dataset.copySuccess);
  const s = (lastState.rounds.new_success_list || [])[idx];
  if(!s) return;
  const ok = await copyText(successLine(s));
  if(!ok){ alert('复制失败，请手动长按复制'); return; }
  const old = b.textContent;
  b.textContent = '已复制 ✓';
  setTimeout(() => { b.textContent = old; }, 1500);
});

$('#stopQueueBtn').addEventListener('click', async () => {
  if(!confirm('确定停止排队注册队列吗？停止后不再继续注册，可随时点“启动队列”恢复。')) return;
  try {
    const r = await post('/api/stop_queue', {});
    if(!r.ok) alert(r.message || '停止失败');
  } catch(e){ alert('请求失败：' + e.message); }
  refresh();
});

$('#startQueueBtn').addEventListener('click', async () => {
  if(busy) return;
  try {
    const r = await post('/api/start_queue', {});
    if(!r.ok) alert(r.message || '启动失败');
  } catch(e){ alert('请求失败：' + e.message); }
  refresh();
});

$('#eye').onclick = () => {
  const p = $('#password');
  if(p.type === 'password'){ p.type = 'text'; $('#eye').textContent = '隐藏'; }
  else { p.type = 'password'; $('#eye').textContent = '显示'; }
};

refresh();
setInterval(refresh, 3000);
</script>
</body>
</html>'''


class Handler(BaseHTTPRequestHandler):
    server_version = 'MuseConsole/1.0'

    def log_message(self, fmt, *args):
        pass

    def _authed(self):
        c = cookies.SimpleCookie(self.headers.get('Cookie') or '')
        if c.get('muse_console') and c.get('muse_console').value == CONSOLE_KEY:
            return True
        return self.headers.get('X-Console-Key') == CONSOLE_KEY

    def _send(self, code, body, ctype='application/json; charset=utf-8', extra_headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        elif isinstance(body, str):
            body = body.encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        for k, v in (extra_headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path == '/' or u.path == '/index.html':
            key = (qs.get('key') or [''])[0]
            if key and key == CONSOLE_KEY:
                self._send(200, PAGE, 'text/html; charset=utf-8',
                           {'Set-Cookie': f'muse_console={CONSOLE_KEY}; Path=/; HttpOnly; SameSite=Lax'})
                return
            if self._authed():
                self._send(200, PAGE, 'text/html; charset=utf-8')
                return
            self._send(403, '<meta charset="utf-8"><body style="background:#070b1a;color:#e8edff;font-family:sans-serif;padding:40px">需要控制台入口链接（带 key）访问。</body>',
                       'text/html; charset=utf-8')
            return
        if u.path == '/api/state':
            if not self._authed():
                return self._send(403, {'ok': False, 'message': '未授权'})
            return self._send(200, build_state())
        if u.path == '/api/diag_otp':
            if not self._authed():
                return self._send(403, {'ok': False, 'message': '未授权'})
            cfg = sw.load_config()
            env = dict(os.environ)
            env['PROTON_PROXY'] = cfg.get('proxy', 'direct') or 'direct'
            env['PROTON_SESSION'] = cfg.get('session', '')
            try:
                p = subprocess.run(
                    ['node', '--conditions=browser', '--import', 'tsx', 'read_otp.mts', '__diag__', '0', '3'],
                    cwd=str(sw.PROTON_DIR), env=env, stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT, timeout=25)
                out = (p.stdout or b'').decode('utf-8', 'replace')[-3000:]
                return self._send(200, {'ok': True, 'code': p.returncode, 'output': out})
            except Exception as e:
                return self._send(200, {'ok': False, 'error': repr(e)})
        if u.path == '/health':
            return self._send(200, {'ok': True})
        self._send(404, {'ok': False, 'message': 'not found'})

    def do_POST(self):
        if not self._authed():
            return self._send(403, {'ok': False, 'message': '未授权'})
        u = urlparse(self.path)
        try:
            length = int(self.headers.get('Content-Length') or 0)
            raw = self.rfile.read(length) if length else b'{}'
            data = json.loads(raw.decode('utf-8') or '{}')
        except Exception:
            data = {}
        if u.path == '/api/switch':
            email = str(data.get('email', '')).strip()
            password = str(data.get('password', ''))
            if '@' not in email or not password:
                return self._send(400, {'ok': False, 'message': '请填写正确的邮箱和密码'})
            if TASK.get('status') == 'running':
                return self._send(409, {'ok': False, 'message': '上一个换号任务还在进行中'})
            run_task('login', email=email, password=password)
            return self._send(200, {'ok': True})
        if u.path == '/api/use':
            email = str(data.get('email', '')).strip()
            s = sw.find_saved(email)
            if not s:
                return self._send(404, {'ok': False, 'message': '没找到该账号的已保存会话'})
            if TASK.get('status') == 'running':
                return self._send(409, {'ok': False, 'message': '上一个换号任务还在进行中'})
            run_task('use', email=s['email'], session_path=s['session'])
            return self._send(200, {'ok': True})
        if u.path == '/api/stop_queue':
            sw.stop_queue()
            return self._send(200, {'ok': True, 'message': '队列已停止'})
        if u.path == '/api/start_queue':
            try:
                sw.STOP_PATH.unlink()
            except FileNotFoundError:
                pass
            return self._send(200, {'ok': True, 'message': '队列已恢复运行'})
        if u.path == '/api/delete_account':
            email = str(data.get('email', '')).strip()
            if '@' not in email:
                return self._send(400, {'ok': False, 'message': '邮箱格式不对'})
            if TASK.get('status') == 'running':
                return self._send(409, {'ok': False, 'message': '换号任务进行中，请稍后再删'})
            cfg = sw.load_config()
            if email.lower() == str(cfg.get('email', '')).lower():
                return self._send(400, {'ok': False, 'message': '当前使用中的主账号不能删除，请先切换到其他账号'})
            deleted = []
            for p in sw.PROTON_DIR.glob('session*.json'):
                try:
                    d = json.loads(p.read_text(encoding='utf-8'))
                    if str(d.get('email', '')).lower() == email.lower():
                        p.unlink()
                        deleted.append(p.name)
                except Exception:
                    pass
            if not deleted:
                return self._send(404, {'ok': False, 'message': '没找到该邮箱的已保存会话'})
            return self._send(200, {'ok': True, 'deleted': len(deleted), 'message': f'已删除邮箱 {email}'})
        self._send(404, {'ok': False, 'message': 'not found'})


def keepalive_loop(url, interval=240):
    """容器内定时访问自身公网 /health，避免平台判定长时间无流量而休眠。"""
    time.sleep(20)
    while True:
        try:
            urllib.request.urlopen(url, timeout=15).read()
        except Exception:
            pass
        time.sleep(max(60, interval))


def main():
    server = ThreadingHTTPServer(('0.0.0.0', PORT), Handler)
    keepalive_url = (os.environ.get('KEEPALIVE_URL') or '').strip()
    if keepalive_url:
        try:
            interval = int(os.environ.get('KEEPALIVE_INTERVAL', '240'))
        except Exception:
            interval = 240
        threading.Thread(target=keepalive_loop, args=(keepalive_url, interval), daemon=True).start()
        print(f'keepalive enabled -> {keepalive_url} every {interval}s', flush=True)
    print(f'console listening on 0.0.0.0:{PORT}', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()