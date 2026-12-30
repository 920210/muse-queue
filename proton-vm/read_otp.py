#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Pure-Python Proton inbox OTP reader (compatible with read_otp.mts CLI).

Usage: python3 read_otp.py <alias> [afterSec] [timeoutSec]
Environment: PROTON_SESSION, PROTON_PROXY (direct), PROTON_OTP_STRICT
"""
import json
import os
import re
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings('ignore')

import requests
import pgpy

API_BASE = 'https://api.protonmail.ch'
APP_ACCOUNT = 'web-account@5.9.0'
APP_MAIL = 'web-mail@5.0.147.11'
ACCEPT_API = 'application/vnd.protonmail.v1+json'
USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
              '(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0')


def load_session(path):
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f'未找到登录态文件: {p}')
    s = json.loads(p.read_text(encoding='utf-8'))
    if not s or not s.get('uid') or not s.get('accessToken') or not s.get('refreshToken'):
        raise ValueError(f'登录态文件损坏: {p}')
    return s


def save_session(path, s):
    p = Path(path)
    s['updatedAt'] = time.strftime('%Y-%m-%dT%H:%M:%S.000Z', time.gmtime())
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        tmp.chmod(0o600)
    except Exception:
        pass
    tmp.replace(p)


class ProtonAPIError(RuntimeError):
    def __init__(self, status, code, message):
        super().__init__(message)
        self.status = status
        self.code = code


class ProtonClient:
    def __init__(self, session, session_path):
        self.s = session
        self.session_path = str(session_path)
        self.http = requests.Session()
        self.http.trust_env = False
        self.user_key_arm = None
        self.addr_key_arm = None
        self.addr_token = None
        self.addr_pass = None
        self._keys_loaded = False

    def _cookies(self):
        return dict(self.s.get('cookies') or {})

    def _absorb(self, resp):
        changed = False
        jar = self.s.setdefault('cookies', {})
        for k, v in resp.cookies.get_dict().items():
            if jar.get(k) != v:
                jar[k] = v
                changed = True
        return changed

    def _headers(self, appversion, extra=None):
        h = {
            'accept': ACCEPT_API,
            'user-agent': USER_AGENT,
            'x-pm-uid': self.s.get('uid', ''),
            'x-pm-appversion': appversion,
            'x-pm-locale': 'en_US',
            'authorization': 'Bearer ' + self.s.get('accessToken', ''),
            'cookie': '; '.join(f'{k}={v}' for k, v in self._cookies().items()),
        }
        if extra:
            h.update(extra)
        return h

    def refresh(self):
        h = self._headers(APP_ACCOUNT)
        h['content-type'] = 'application/json'
        body = {
            'ResponseType': 'token',
            'GrantType': 'refresh_token',
            'RefreshToken': self.s.get('refreshToken', ''),
            'RedirectURI': 'https://protonmail.com',
        }
        r = self.http.post(API_BASE + '/auth/refresh', headers=h, json=body, timeout=30)
        self._absorb(r)
        try:
            j = r.json()
        except Exception:
            j = {}
        if r.status_code != 200 or j.get('Code') != 1000:
            raise ProtonAPIError(r.status_code, j.get('Code'), '登录态刷新失败: ' + str(j.get('Error') or r.status_code))
        self.s['accessToken'] = j.get('AccessToken', self.s.get('accessToken'))
        if j.get('RefreshToken'):
            self.s['refreshToken'] = j['RefreshToken']
        if j.get('UID'):
            self.s['uid'] = j['UID']
        if j.get('Scopes'):
            self.s['scopes'] = j['Scopes']
        save_session(self.session_path, self.s)
        return self.s

    def api(self, path, appversion=APP_MAIL, method='GET', body=None, retried=False):
        h = self._headers(appversion)
        kw = {'headers': h, 'timeout': 35}
        if method != 'GET':
            kw['method'] = method
            if body is not None:
                if isinstance(body, str):
                    h['content-type'] = 'application/json'
                    kw['data'] = body
                else:
                    kw['json'] = body
        r = self.http.request(kw.pop('method', 'GET'), API_BASE + path, **kw)
        changed = self._absorb(r)
        if changed:
            save_session(self.session_path, self.s)
        try:
            j = r.json()
        except Exception:
            j = {'Code': r.status_code, 'Error': r.text[:300]}
        if r.status_code == 401 and not retried:
            self.refresh()
            return self.api(path, appversion, method, body, True)
        if r.status_code < 200 or r.status_code >= 300 or (isinstance(j, dict) and j.get('Code') not in (None, 1000)):
            msg = (j.get('Error') or j.get('Message') or f'HTTP {r.status_code}') if isinstance(j, dict) else f'HTTP {r.status_code}'
            raise ProtonAPIError(r.status_code, j.get('Code') if isinstance(j, dict) else None, str(msg))
        return j

    def _load_keys(self):
        if self._keys_loaded:
            return
        users = self.api('/core/v4/users', APP_ACCOUNT)
        u = users.get('User') or {}
        addrs = self.api('/core/v4/addresses', APP_ACCOUNT)
        email = str(self.s.get('email', '')).lower()
        al = addrs.get('Addresses') or []
        addr = next((a for a in al if str(a.get('Email', '')).lower() == email), None)
        if not addr:
            addr = next((a for a in al if a.get('Order') == 1), None) or (al[0] if al else None)
        if not addr:
            raise RuntimeError('未找到邮箱地址')
        uk = (u.get('Keys') or [{}])[0]
        if not uk.get('PrivateKey'):
            raise RuntimeError('未找到用户私钥')
        ak = (addr.get('Keys') or [{}])[0]
        if not ak.get('PrivateKey'):
            raise RuntimeError('未找到地址私钥')
        if not self.s.get('keyPassword'):
            raise RuntimeError('缺少 keyPassword，请重新登录 Proton 账号')
        self.user_key_arm = uk['PrivateKey']
        self.addr_key_arm = ak['PrivateKey']
        self.addr_token = ak.get('Token')
        self.addr_pass = None
        self._keys_loaded = True

    def _user_key(self):
        self._load_keys()
        k, _ = pgpy.PGPKey.from_blob(self.user_key_arm)
        return k

    def _addr_passphrase(self):
        if self.addr_pass:
            return self.addr_pass
        self._load_keys()
        uk = self._user_key()
        with uk.unlock(self.s['keyPassword']):
            token = pgpy.PGPMessage.from_blob(self.addr_token)
            dec = uk.decrypt(token)
            self.addr_pass = str(dec.message)
        return self.addr_pass

    def decrypt_body(self, armored):
        if not armored:
            return ''
        try:
            ap = self._addr_passphrase()
            ak, _ = pgpy.PGPKey.from_blob(self.addr_key_arm)
            msg = pgpy.PGPMessage.from_blob(armored)
            with ak.unlock(ap):
                return str(ak.decrypt(msg).message or '')
        except Exception as e1:
            try:
                uk = self._user_key()
                msg = pgpy.PGPMessage.from_blob(armored)
                with uk.unlock(self.s['keyPassword']):
                    return str(uk.decrypt(msg).message or '')
            except Exception:
                return f'[解密失败: {e1}]'

    def list_conversations(self, limit=20):
        q = (f'/mail/v4/conversations?Page=0&PageSize={int(limit)}&Limit={int(limit)}'
             '&LabelID[]=0&LabelID[]=5&LabelID[]=24&Sort=SnoozeTime&Desc=1')
        j = self.api(q)
        return j.get('Conversations') or []

    def get_conversation(self, cid):
        j = self.api('/mail/v4/conversations/' + requests.utils.quote(cid, safe=''))
        return j.get('Messages') or []

    def get_message(self, mid):
        j = self.api('/mail/v4/messages/' + requests.utils.quote(mid, safe=''))
        return j.get('Message') or {}

    def read_conversation(self, cid):
        out = []
        for m in self.get_conversation(cid):
            body = m.get('Body') or ''
            text = self.decrypt_body(body) if body else ''
            # strip HTML tags similarly to the Node client
            plain = re.sub(r'<style[\s\S]*?</style>|<script[\s\S]*?</script>', ' ', text, flags=re.I)
            plain = re.sub(r'<[^>]+>', ' ', plain)
            out.append({
                'id': m.get('ID'),
                'subject': m.get('Subject') or '',
                'sender': m.get('Sender'),
                'toList': m.get('ToList') or [],
                'recipients': m.get('Recipients') or [],
                'time': m.get('Time'),
                'unread': m.get('Unread'),
                'flags': m.get('Flags'),
                'body': text,
                'text': plain,
            })
        return out


def main():
    alias = (sys.argv[1] if len(sys.argv) > 1 else '').lower()
    after_sec = int(float(sys.argv[2])) if len(sys.argv) > 2 else int(time.time()) - 60
    timeout_sec = int(float(sys.argv[3])) if len(sys.argv) > 3 else 120
    strict = os.environ.get('PROTON_OTP_STRICT') == '1'
    skew = 3 if strict else 60
    sess_path = Path(os.environ.get('PROTON_SESSION', './session.json'))
    try:
        cfg = os.environ.get('PROTON_PROXY', 'direct').strip()
        if cfg and cfg not in ('direct', 'none'):
            proxies = {'http': cfg, 'https': cfg}
            http_proxy = proxies
        else:
            http_proxy = None
        session = load_session(sess_path)
        client = ProtonClient(session, sess_path)
        if http_proxy:
            client.http.proxies.update(http_proxy)
    except Exception as e:
        print(json.dumps({'ok': False, 'error': str(e)}, ensure_ascii=False))
        return 2

    deadline = time.time() + timeout_sec
    last_err = ''
    otp_re1 = re.compile(r'(?:code|コード|验证码|認証コード|security code)[^0-9]{0,60}(\d{6})', re.I)
    otp_re2 = re.compile(r'(?<!\d)(\d{6})(?!\d)')
    while time.time() < deadline:
        try:
            convs = client.list_conversations(20)
            for c in convs:
                try:
                    ct = float(c.get('Time') or 0)
                except Exception:
                    ct = 0
                if ct and ct + 180 < after_sec:
                    continue
                quick = json.dumps(c.get('Recipients') or []) + str(c.get('Subject') or '') + json.dumps(c.get('Senders') or [])
                ql = quick.lower()
                if alias and alias not in ql and not re.search(r'meta|facebook|instagram', ql, re.I):
                    continue
                try:
                    msgs = client.read_conversation(c.get('ID'))
                except Exception as e:
                    last_err = str(e)
                    continue
                for m in msgs:
                    recips = []
                    for x in (m.get('toList') or []) + (m.get('recipients') or []):
                        if isinstance(x, dict):
                            recips.append(str(x.get('Address') or x.get('Email') or '').lower())
                        else:
                            recips.append(str(x).lower())
                    if alias and not any(alias in a for a in recips):
                        continue
                    try:
                        mt = float(m.get('time') or 0)
                    except Exception:
                        mt = 0
                    if mt and mt + skew < after_sec:
                        continue
                    text = str(m.get('text') or '')
                    if not text.strip() and m.get('id'):
                        try:
                            full = client.get_message(m['id'])
                            b = full.get('Body') or ''
                            if b:
                                text = client.decrypt_body(b)
                        except Exception:
                            pass
                    text = re.sub(r'<[^>]+>', ' ', text or '')
                    mm = otp_re1.search(text) or otp_re2.search(text)
                    if mm:
                        print(json.dumps({'ok': True, 'otp': mm.group(1), 'subject': m.get('subject') or ''}, ensure_ascii=False))
                        return 0
            last_err = ''
        except Exception as e:
            last_err = str(e)
            try:
                client.refresh()
            except Exception:
                pass
        time.sleep(2.5)
    print(json.dumps({'ok': False, 'error': last_err or 'timeout wait otp'}, ensure_ascii=False))
    return 2


if __name__ == '__main__':
    sys.exit(main())
