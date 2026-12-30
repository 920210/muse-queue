#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""muse.youbangai.cv 排队注册循环（DuckMail 临时邮箱，逐轮记录结果）"""
import json, os, random, re, string, subprocess, sys, time, uuid, datetime, logging
from pathlib import Path
import requests

BASE = Path('/home/user/Doubao/chats/38461899184687618')
API_BASE = 'https://muse.youbangai.cv'
REG = API_BASE + '/reg'
LOG_PATH = BASE / 'youbangai_queue.log'
TSV_PATH = BASE / 'youbangai_queue_rounds.tsv'
JSONL_PATH = BASE / 'youbangai_queue_rounds.jsonl'
STOP_PATH = BASE / 'youbangai_queue.stop'
PROTON_BASE = os.environ.get('PROTON_EMAIL', 'ghbf@proton.me')
PROTON_DIR = BASE / 'proton-vm'
PROTON_SESSION = PROTON_DIR / 'session_active.json'
PROTON_PROXY = 'direct'

# 当前账号由 proton_account.json 管理（switch_account.py 写入）；文件不存在时沿用上面的默认值
_ACCOUNT_CFG = BASE / 'proton_account.json'
if _ACCOUNT_CFG.exists():
    try:
        _acct = json.loads(_ACCOUNT_CFG.read_text(encoding='utf-8'))
        if _acct.get('email'):
            PROTON_BASE = str(_acct['email']).strip()
        if _acct.get('session'):
            _sp = Path(_acct['session'])
            PROTON_SESSION = _sp if _sp.is_absolute() else BASE / _sp
        if _acct.get('proxy'):
            PROTON_PROXY = str(_acct['proxy']).strip()
    except Exception as _e:
        log.warning('读取 proton_account.json 失败，使用默认账号: %s', _e)

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                    handlers=[logging.StreamHandler(sys.stdout),
                              logging.FileHandler(LOG_PATH, encoding='utf-8')])
log = logging.getLogger('youbangai')

UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'


def new_session():
    s = requests.Session()
    s.trust_env = False
    s.headers.update({
        'User-Agent': UA,
        'Referer': REG + '/',
        'Origin': API_BASE,
        'Accept': 'application/json, text/plain, */*',
    })
    return s


def mail_api(path, data=None, token=None, auth_prefix='Bearer ', timeout=25, method=None):
    h = {'Content-Type': 'application/json', 'Accept': 'application/json', 'User-Agent': UA}
    if token:
        h['Authorization'] = auth_prefix + token
    r = requests.request(method or ('GET' if data is None else 'POST'), MAIL_API + path,
                         headers=h, json=data, timeout=timeout)
    r.raise_for_status()
    return r.json()


class ProtonAlias:
    """Proton 子地址别名（lumenquiet6569+xxxxx@proton.me），用纯协议客户端读取收件箱 OTP。"""
    def create(self):
        name = ''.join(random.choice(string.ascii_lowercase) for _ in range(5))
        local, domain = PROTON_BASE.split('@', 1)
        self.email = f'{local}+{name}@{domain}'
        return self.email

    def wait_otp(self, after_ts, timeout=120, strict=False):
        env = dict(os.environ)
        env['PROTON_PROXY'] = PROTON_PROXY
        env['PROTON_SESSION'] = str(PROTON_SESSION)
        env['PROTON_OTP_STRICT'] = '1' if strict else '0'
        cmd = ['node', '--conditions=browser', '--import', 'tsx', 'read_otp.mts',
               self.email, str(int(after_ts)), str(int(timeout))]
        try:
            out = subprocess.check_output(cmd, cwd=str(PROTON_DIR), env=env,
                                          stderr=subprocess.STDOUT, timeout=timeout + 25).decode('utf-8', 'replace')
        except subprocess.CalledProcessError as e:
            out = (e.output or b'').decode('utf-8', 'replace')
        lines = [l for l in out.splitlines() if l.strip().startswith('{')]
        for line in reversed(lines):
            try:
                d = json.loads(line)
                if d.get('ok') and d.get('otp'):
                    return str(d['otp']), str(d.get('subject') or '')
            except Exception:
                pass
        raise TimeoutError('Proton 收件箱未收到验证码: ' + (' | '.join(out.strip().splitlines()[-6:])[:800] if out.strip() else 'no output'))


def jpost(s, path, payload, timeout=60, retries=0, retry_sleep=4):
    for attempt in range(retries + 1):
        try:
            r = s.post(REG + path, json=payload, timeout=timeout)
            try:
                j = r.json()
            except Exception:
                j = {'_raw': r.text[:2000]}
            if (r.status_code == 429 or r.status_code >= 500) and attempt < retries:
                log.warning('%s HTTP %s，%.1fs 后重试 (%d/%d)', path, r.status_code, retry_sleep, attempt + 1, retries)
                time.sleep(retry_sleep)
                continue
            return r.status_code, j
        except Exception as e:
            if attempt < retries:
                log.warning('%s 异常 %r，%.1fs 后重试 (%d/%d)', path, e, retry_sleep, attempt + 1, retries)
                time.sleep(retry_sleep)
                continue
            return 0, {'_error': repr(e)}


def claim_slot(s, token, deadline_ts):
    attempt = 0
    while time.time() < deadline_ts:
        if STOP_PATH.exists():
            return None
        attempt += 1
        st, j = jpost(s, '/api/slot/claim', {'token': token}, timeout=20)
        if st == 200 and j.get('ok'):
            return j
        msg = j.get('error') or j.get('message') or j.get('_error') or j.get('_raw') or ''
        log.info('抢通道未成: HTTP %s %s (第 %d 次)', st, str(msg)[:100], attempt)
        if st == 429:
            time.sleep(10 + random.uniform(0, 3))
        elif st == 0 or st >= 500:
            time.sleep(5 + random.uniform(0, 2))
        else:
            time.sleep(4.5 + random.uniform(0, 1.5))
    return None


def cancel_slot(s, token):
    try:
        jpost(s, '/api/cancel', {'token': token}, timeout=10)
    except Exception:
        pass


def write_headers():
    if not TSV_PATH.exists():
        cols = ['round', 'start', 'end', 'email', 'slot', 'status', 'account_id', 'abra_user_id',
                'invite_code', 'note', 'error', 'raw']
        TSV_PATH.write_text('\t'.join(cols) + '\n', encoding='utf-8-sig')


def record(row):
    write_headers()
    with open(TSV_PATH, 'a', encoding='utf-8-sig') as f:
        cols = ['round', 'start', 'end', 'email', 'slot', 'status', 'account_id', 'abra_user_id',
                'invite_code', 'note', 'error', 'raw']
        vals = []
        for c in cols:
            v = str(row.get(c, ''))
            v = v.replace('\t', ' ').replace('\r', ' ').replace('\n', ' ')
            vals.append(v)
        f.write('\t'.join(vals) + '\n')
    with open(JSONL_PATH, 'a', encoding='utf-8') as f:
        f.write(json.dumps(row, ensure_ascii=False) + '\n')


def poll_verify(s, verify_id, timeout=600):
    deadline = time.time() + timeout
    last = {'ok': False, 'error': '验证超时'}
    while time.time() < deadline:
        time.sleep(2)
        try:
            r = s.get(REG + '/api/verify/status/' + str(verify_id), timeout=20)
            d = r.json()
        except Exception as e:
            last = {'ok': False, 'error': repr(e)}
            continue
        if d.get('status') == 'done':
            res = d.get('result')
            return res if isinstance(res, dict) else {'ok': False, 'error': '验证结果异常'}
        if d.get('ok') is False:
            return {'ok': False, 'error': d.get('error') or '验证任务已失效'}
        last = d
    return last if isinstance(last, dict) else {'ok': False, 'error': '验证超时'}


def send_code(s, token, email, round_no, attempt=1):
    """发送验证码并等待异步发送完成。返回 (ok, result_dict)。"""
    st, sj = jpost(s, '/api/send', {'token': token, 'email': email}, timeout=60, retries=8, retry_sleep=4)
    log.info('第 %d 轮第 %d 次 /send: HTTP %s %s', round_no, attempt, st, json.dumps(sj, ensure_ascii=False)[:300])
    if st == 200 and sj.get('ok') and sj.get('async') and sj.get('send_id'):
        sid = str(sj['send_id'])
        deadline = time.time() + 90
        while time.time() < deadline:
            time.sleep(1.5)
            try:
                rr = s.get(REG + '/api/send/status/' + sid, timeout=20)
                sd = rr.json()
            except Exception:
                continue
            if sd.get('status') == 'done':
                res = sd.get('result') if isinstance(sd.get('result'), dict) else {}
                if not res.get('ok'):
                    sj = {'ok': False, 'error': res.get('error') or '发送失败'}
                log.info('第 %d 轮第 %d 次发送完成: %s', round_no, attempt, json.dumps(res, ensure_ascii=False)[:200])
                break
            if sd.get('ok') is False:
                sj = {'ok': False, 'error': sd.get('error') or '发送任务失效'}
                break
    return bool(st == 200 and sj.get('ok')), sj


def is_retryable_verify_error(vj):
    err = str(vj.get('error') or vj.get('message') or '')
    if re.search(r'验证码错误|已过期|重新发送验证码|通道已失效|验证任务已失效', err):
        return True
    try:
        if vj.get('expires_in') and int(vj.get('expires_in')) > 0:
            return True
    except Exception:
        pass
    return False


def run_round(round_no):
    start = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    row = {'round': round_no, 'start': start, 'end': '', 'email': '', 'slot': '', 'status': '',
           'account_id': '', 'abra_user_id': '', 'invite_code': '', 'note': '', 'error': '', 'raw': ''}
    token = str(uuid.uuid4())
    s = new_session()
    mb = ProtonAlias()
    try:
        email = mb.create()
        row['email'] = email
        log.info('第 %d 轮开始，邮箱 %s', round_no, email)
    except Exception as e:
        row['status'] = 'mail_failed'; row['error'] = repr(e); row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        record(row); return row

    claim_deadline = time.time() + 600
    j = claim_slot(s, token, claim_deadline)
    if not j:
        row['status'] = 'timeout_slot' if not STOP_PATH.exists() else 'stopped'
        row['note'] = '等待通道超时'
        row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        record(row); return row
    row['slot'] = str(j.get('slot') or '')
    log.info('第 %d 轮拿到通道 #%s', round_no, row['slot'])

    max_attempts = 3
    for attempt in range(1, max_attempts + 1):
        if STOP_PATH.exists():
            row['status'] = 'stopped'
            row['note'] = '验证重试前收到停止标记'
            row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cancel_slot(s, token)
            record(row); return row

        sent_at = time.time() - 2
        ok, sj = send_code(s, token, email, round_no, attempt)
        if not ok:
            row['status'] = 'send_failed'
            row['error'] = json.dumps(sj, ensure_ascii=False)[:500]
            row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cancel_slot(s, token)
            record(row); return row

        try:
            # 严格模式只在重发后使用，并且只接受本次发送之后到达的邮件
            otp, subj = mb.wait_otp(sent_at, 120, strict=(attempt > 1))
            log.info('第 %d 轮第 %d 次收到验证码 %s（%s）', round_no, attempt, otp, subj)
            row['note'] = f'收到验证码（第{attempt}次）'
        except Exception as e:
            row['status'] = 'timeout_otp'
            row['error'] = repr(e)
            row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            cancel_slot(s, token)
            record(row); return row

        t0 = time.time()
        st, vj = jpost(s, '/api/verify', {'token': token, 'code': otp}, timeout=180, retries=2, retry_sleep=4)
        if st == 200 and vj.get('ok') and vj.get('async') and vj.get('verify_id'):
            vid = vj['verify_id']
            log.info('第 %d 轮第 %d 次验证转异步，verify_id=%s，开始轮询结果', round_no, attempt, vid)
            vj = poll_verify(s, vid, 600)
            log.info('第 %d 轮第 %d 次异步结果: %s', round_no, attempt, json.dumps(vj, ensure_ascii=False)[:600])
        elapsed = round(time.time() - t0, 1)
        log.info('第 %d 轮第 %d 次 /verify: HTTP %s (%.1fs) %s', round_no, attempt, st, elapsed, json.dumps(vj, ensure_ascii=False)[:600])

        if st == 200 and vj.get('ok'):
            row['status'] = str(vj.get('status') or 'success')
            row['account_id'] = str(vj.get('account_id') or vj.get('meta_account_id') or '')
            row['abra_user_id'] = str(vj.get('abra_user_id') or '')
            row['invite_code'] = str(((vj.get('invite_result') or {}).get('code')) or vj.get('invite_code') or '')
            row['note'] = str(vj.get('message') or f'verify耗时{elapsed}s')
            row['raw'] = json.dumps(vj, ensure_ascii=False)[:4000]
            row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
            record(row); return row

        row['status'] = str(vj.get('status') or 'verify_failed')
        row['error'] = str(vj.get('error') or vj.get('message') or vj.get('_error') or vj.get('_raw') or '')[:800]
        row['note'] = f'verify耗时{elapsed}s（第{attempt}次）'
        row['raw'] = json.dumps(vj, ensure_ascii=False)[:4000]
        row['end'] = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        if attempt < max_attempts and is_retryable_verify_error(vj) and not STOP_PATH.exists():
            log.info('第 %d 轮验证失败（%s），重新抢通道并重发验证码（第 %d/%d 次重试）',
                     round_no, row['error'][:120], attempt, max_attempts - 1)
            cancel_slot(s, token)
            time.sleep(1.5)
            j = claim_slot(s, token, time.time() + 300)
            if not j:
                log.info('第 %d 轮重新抢通道失败，结束本轮', round_no)
                break
            row['slot'] = str(j.get('slot') or '')
            log.info('第 %d 轮重新拿到通道 #%s', round_no, row['slot'])
            continue
        break

    cancel_slot(s, token)
    record(row)
    return row

def main():
    STOP_PATH.unlink(missing_ok=True)
    write_headers()
    round_no = 0
    # 续接已有轮次
    if JSONL_PATH.exists():
        try:
            round_no = sum(1 for _ in open(JSONL_PATH, encoding='utf-8'))
        except Exception:
            round_no = 0
    log.info('===== 排队注册循环启动，已有轮次 %d =====', round_no)
    while not STOP_PATH.exists():
        round_no += 1
        try:
            run_round(round_no)
        except Exception as e:
            log.exception('第 %d 轮异常: %r', round_no, e)
            try:
                record({'round': round_no, 'start': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                        'end': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
                        'status': 'exception', 'error': repr(e)[:500]})
            except Exception:
                pass
        time.sleep(1)
    log.info('===== 收到停止标记，已停止 =====')


if __name__ == '__main__':
    main()