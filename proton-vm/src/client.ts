import '@protontech/crypto/polyfill';
import { CryptoProxy } from '@protontech/crypto';
import { Api as CryptoApi } from '@protontech/crypto/proxy/endpoint/api.ts';
import { computeKeyPassword, getSrp } from '@protontech/crypto/srp';
import { decryptData, encryptData, importKey, generateKey } from '@protontech/crypto/subtle/aesGcm.ts';
import { utf8StringToUint8Array, uint8ArrayToUtf8String } from '@protontech/crypto/utils';
import crypto from 'node:crypto';
import fs from 'node:fs';
import {
  ACCOUNT_BASE, MAIL_BASE, PASS_BASE, CHALLENGE_URL,
  APP_ACCOUNT, APP_MAIL, APP_PASS, ACCEPT_API, USER_AGENT, BROWSER_HEADERS,
} from './config.ts';
import { extractChallengeKey, extractChallengeId, buildFingerprint, encryptFingerprint } from './challenge.ts';
import { ProtonSession, saveSession } from './session.ts';

CryptoApi.init({});
CryptoProxy.setEndpoint(new CryptoApi());

export class ProtonApiError extends Error {
  status: number;
  code: any;
  details: any;
  constructor(status: number, code: any, message: string, details?: any) {
    super(message);
    this.status = status;
    this.code = code;
    this.details = details;
  }
}

function parseSetCookies(resp: any, jar: Record<string, string>): boolean {
  let changed = false;
  const sc: string[] = (resp.headers as any).getSetCookie?.() || [];
  for (const c of sc) {
    const pair = c.split(';')[0];
    const i = pair.indexOf('=');
    if (i <= 0) continue;
    const k = pair.slice(0, i).trim();
    const v = pair.slice(i + 1).trim();
    if (jar[k] !== v) { jar[k] = v; changed = true; }
  }
  return changed;
}

function cookieHeader(jar: Record<string, string>): string {
  return Object.entries(jar).map(([k, v]) => `${k}=${v}`).join('; ');
}

function stripHtml(html: string): string {
  return html
    .replace(/<style[\s\S]*?<\/style>/gi, '')
    .replace(/<script[\s\S]*?<\/script>/gi, '')
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/(div|p|li|tr|h[1-6])>/gi, '\n')
    .replace(/<[^>]+>/g, '')
    .replace(/&nbsp;/g, ' ')
    .replace(/&amp;/g, '&')
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/\n{3,}/g, '\n\n')
    .trim();
}

function encodeVarint(n: number): Buffer {
  const out: number[] = [];
  while (n > 127) { out.push((n & 0x7f) | 0x80); n >>>= 7; }
  out.push(n);
  return Buffer.from(out);
}
function protoField(fn: number, data: Uint8Array) {
  return Buffer.concat([encodeVarint((fn << 3) | 2), encodeVarint(data.length), Buffer.from(data)]);
}
function readVarint(buf: Uint8Array, pos: { i: number }): number {
  let x = 0, s = 0;
  while (true) {
    const b = buf[pos.i++];
    x |= (b & 0x7f) << s;
    if (!(b & 0x80)) break;
    s += 7;
  }
  return x >>> 0;
}
function parseProto(buf: Uint8Array): { fn: number; wt: number; val?: Uint8Array }[] {
  const fields: { fn: number; wt: number; val?: Uint8Array }[] = [];
  const pos = { i: 0 };
  while (pos.i < buf.length) {
    const tag = readVarint(buf, pos);
    const fn = tag >> 3, wt = tag & 7;
    if (wt === 0) fields.push({ fn, wt, val: encodeVarint(readVarint(buf, pos)) });
    else if (wt === 2) {
      const len = readVarint(buf, pos);
      fields.push({ fn, wt, val: buf.slice(pos.i, pos.i + len) });
      pos.i += len;
    } else if (wt === 5) { pos.i += 4; fields.push({ fn, wt }); }
    else if (wt === 1) { pos.i += 8; fields.push({ fn, wt }); }
    else throw new Error('unsupported protobuf wire type ' + wt);
  }
  return fields;
}
function decodeAliasItemContent(buf: Uint8Array) {
  const out: any = { name: '', note: '', itemUuid: '', isAlias: false, contentField: 0 };
  for (const f of parseProto(buf)) {
    if (f.fn === 1 && f.wt === 2 && f.val) {
      for (const mf of parseProto(f.val)) {
        if (mf.wt !== 2 || !mf.val) continue;
        if (mf.fn === 1) out.name = uint8ArrayToUtf8String(mf.val);
        if (mf.fn === 2) out.note = uint8ArrayToUtf8String(mf.val);
        if (mf.fn === 3) out.itemUuid = uint8ArrayToUtf8String(mf.val);
      }
    }
    if (f.fn === 2 && f.wt === 2 && f.val) {
      const cfs = parseProto(f.val);
      for (const cf of cfs) {
        out.contentField = cf.fn;
        if (cf.fn === 4) out.isAlias = true;
      }
    }
  }
  return out;
}

export interface ProtonClientOptions {
  sessionPath?: string;
}

export class ProtonClient {
  session: ProtonSession;
  sessionPath?: string;
  private userKey: any = null;
  private userPub: any = null;
  private addressKey: any = null;
  private addressPub: any = null;
  private address: any = null;
  private user: any = null;
  private shareId: string | null = null;
  private shareKey: any = null;
  private serverOffsetMs = 0;

  constructor(session: ProtonSession, opts: ProtonClientOptions = {}) {
    this.session = session;
    this.sessionPath = opts.sessionPath;
  }

  private persist() {
    saveSession(this.session, this.sessionPath);
  }

  private absorb(resp: any) {
    const changed = parseSetCookies(resp, this.session.cookies);
    if (changed) this.persist();
  }

  private baseHeaders(appversion: string): Record<string, string> {
    return {
      'accept': ACCEPT_API,
      'user-agent': USER_AGENT,
      'x-pm-uid': this.session.uid,
      'x-pm-appversion': appversion,
      'x-pm-locale': 'en_US',
      'authorization': `Bearer ${this.session.accessToken}`,
      'cookie': cookieHeader(this.session.cookies),
    };
  }

  private async parseResponse(resp: any) {
    const text = await resp.text();
    let json: any;
    try { json = JSON.parse(text); } catch { json = { Code: resp.status, Error: text.slice(0, 300) }; }
    return { resp, json };
  }

  private async api(base: string, reqPath: string, init: any = {}, appversion = APP_MAIL, retried = false): Promise<any> {
    const headers: Record<string, string> = { ...this.baseHeaders(appversion), ...(init.headers || {}) };
    const opts: any = { method: init.method || 'GET', headers };
    if (init.body !== undefined) {
      if (typeof init.body === 'string' || init.body instanceof Uint8Array) {
        if (!headers['content-type']) headers['content-type'] = 'application/json';
        opts.body = init.body;
      } else {
        opts.body = init.body; // FormData / URLSearchParams
      }
    }
    const resp = await fetch(base + reqPath, opts);
    // Keep local clock offset in sync with Proton's HTTP Date header (second precision).
    // Proton rejects encrypted/signed submissions whose signature timestamp is in the future,
    // so signatures must be dated with the server clock, not the workstation clock.
    const dateHeader = resp.headers.get('date');
    if (dateHeader) {
      const serverMs = Date.parse(dateHeader);
      if (!Number.isNaN(serverMs)) this.serverOffsetMs = serverMs - Date.now();
    }
    this.absorb(resp);
    let { json } = await this.parseResponse(resp);
    if (resp.status === 401 && !retried) {
      await this.refresh();
      return await this.api(base, reqPath, init, appversion, true);
    }
    if (!resp.ok || (json && json.Code !== undefined && json.Code !== 1000)) {
      const msg = json?.Error || json?.Message || `HTTP ${resp.status}`;
      throw new ProtonApiError(resp.status, json?.Code, `${msg}${json?.Details ? ' ' + JSON.stringify(json.Details).slice(0, 300) : ''}`, json?.Details);
    }
    return json;
  }

  async refresh() {
    const headers: Record<string, string> = {
      'accept': ACCEPT_API,
      'content-type': 'application/json',
      'user-agent': USER_AGENT,
      'x-pm-uid': this.session.uid,
      'x-pm-appversion': APP_ACCOUNT,
      'x-pm-locale': 'en_US',
      'cookie': cookieHeader(this.session.cookies),
    };
    const body = JSON.stringify({
      ResponseType: 'token',
      GrantType: 'refresh_token',
      RefreshToken: this.session.refreshToken,
      RedirectURI: 'https://protonmail.com',
    });
    const resp = await fetch(ACCOUNT_BASE + '/auth/refresh', { method: 'POST', headers, body });
    this.absorb(resp);
    let { json } = await this.parseResponse(resp);
    if (!resp.ok || json.Code !== 1000) {
      throw new ProtonApiError(resp.status, json?.Code, '登录态刷新失败，请重新 login: ' + (json?.Error || resp.status), json?.Details);
    }
    this.session.accessToken = json.AccessToken;
    if (json.RefreshToken) this.session.refreshToken = json.RefreshToken;
    if (json.UID) this.session.uid = json.UID;
    if (json.Scopes) this.session.scopes = json.Scopes;
    this.persist();
    return this.session;
  }

  static async login(email: string, password: string, opts: ProtonClientOptions = {}): Promise<ProtonClient> {
    const jar: Record<string, string> = {};
    const chHeaders: Record<string, string> = {
      ...BROWSER_HEADERS,
      'accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
      'x-pm-appversion': APP_ACCOUNT,
    };
    let resp = await fetch(CHALLENGE_URL, { headers: chHeaders });
    parseSetCookies(resp, jar);
    const html = await resp.text();
    if (!resp.ok || html.length < 5000) throw new Error(`获取 challenge 失败: HTTP ${resp.status}`);
    const key = extractChallengeKey(html);
    const challengeId = extractChallengeId(html);
    const fp = buildFingerprint(email);
    const fpEnc = encryptFingerprint(fp, key);

    // 1. create unauthenticated session
    let r = await fetch(ACCOUNT_BASE + '/auth/v4/sessions', {
      method: 'POST',
      headers: {
        ...BROWSER_HEADERS,
        'x-pm-appversion': APP_ACCOUNT,
        'x-enforce-unauthsession': 'true',
        'cookie': cookieHeader(jar),
      },
    });
    parseSetCookies(r, jar);
    let j = await r.json();
    if (!r.ok || j.Code !== 1000) throw new Error(`创建会话失败: HTTP ${r.status} ${j.Error || ''}`);
    const uid = j.UID, accessToken = j.AccessToken;

    // 2. auth info + SRP
    r = await fetch(ACCOUNT_BASE + '/auth/v4/info', {
      method: 'POST',
      headers: {
        ...BROWSER_HEADERS,
        'x-pm-appversion': APP_ACCOUNT,
        'content-type': 'application/json',
        'x-pm-uid': uid,
        'authorization': `Bearer ${accessToken}`,
        'cookie': cookieHeader(jar),
      },
      body: JSON.stringify({ Username: email, Intent: 'Auto' }),
    });
    parseSetCookies(r, jar);
    const info: any = await r.json();
    if (!r.ok || info.Code !== 1000) throw new Error(`获取登录参数失败: HTTP ${r.status} ${info.Error || ''}`);
    const srp: any = await getSrp(info, { username: email, password }, info.Version);

    // 3. auth with challenge payload
    r = await fetch(ACCOUNT_BASE + '/core/v4/auth', {
      method: 'POST',
      headers: {
        ...BROWSER_HEADERS,
        'x-pm-appversion': APP_ACCOUNT,
        'content-type': 'application/json',
        'x-pm-uid': uid,
        'authorization': `Bearer ${accessToken}`,
        'cookie': cookieHeader(jar),
      },
      body: JSON.stringify({
        ClientProof: srp.clientProof,
        ClientEphemeral: srp.clientEphemeral,
        SRPSession: info.SRPSession,
        Username: email,
        PersistentCookies: 1,
        Payload: { [challengeId]: fpEnc },
      }),
    });
    parseSetCookies(r, jar);
    const auth: any = await r.json();
    if (!r.ok || auth.Code !== 1000) {
      throw new Error(`登录失败: HTTP ${r.status} ${auth.Code || ''} ${auth.Error || ''}${auth.Details ? ' ' + JSON.stringify(auth.Details) : ''}`);
    }

    const session: ProtonSession = {
      version: 1,
      email,
      uid: auth.UID || uid,
      userId: auth.UserID,
      accessToken: auth.AccessToken,
      refreshToken: auth.RefreshToken,
      cookies: { ...jar },
      scopes: auth.Scopes,
      updatedAt: new Date().toISOString(),
    };
    const client = new ProtonClient(session, opts);
    await client.computeAndStoreKeyPassword(password);
    client.persist();
    return client;
  }

  async computeAndStoreKeyPassword(password: string) {
    const users = await this.api(ACCOUNT_BASE, '/core/v4/users', {}, APP_ACCOUNT);
    const user = users.User;
    const salts = await this.api(ACCOUNT_BASE, '/core/v4/keys/salts', {}, APP_ACCOUNT);
    const userKeyID = user.Keys?.[0]?.ID;
    const saltEntry = (salts.KeySalts || []).find((x: any) => x.ID === userKeyID) || (salts.KeySalts || [])[0];
    if (!saltEntry?.KeySalt) throw new Error('未能获取用户密钥盐');
    const kp = await computeKeyPassword(password, saltEntry.KeySalt);
    this.session.keySalt = saltEntry.KeySalt;
    this.session.keyPassword = kp;
    this.persist();
  }

  async getProfile(): Promise<any> {
    return await this.api(ACCOUNT_BASE, '/core/v4/users', {}, APP_ACCOUNT);
  }

  async unlock() {
    if (this.userKey && this.addressKey) return;
    if (!this.session.keyPassword) throw new Error('缺少 keyPassword，请重新执行 proton login');
    const users = await this.api(ACCOUNT_BASE, '/core/v4/users', {}, APP_ACCOUNT);
    const u = users.User;
    const addrs = await this.api(ACCOUNT_BASE, '/core/v4/addresses', {}, APP_ACCOUNT);
    const address = (addrs.Addresses || []).find((a: any) => a.Email?.toLowerCase() === this.session.email.toLowerCase())
      || (addrs.Addresses || []).find((a: any) => a.Order === 1)
      || (addrs.Addresses || [])[0];
    if (!address) throw new Error('未找到邮箱地址');
    const uk = u.Keys?.[0];
    if (!uk?.PrivateKey) throw new Error('未找到用户私钥');
    const userKey = await CryptoProxy.importPrivateKey({ armoredKey: uk.PrivateKey, passphrase: this.session.keyPassword });
    const userPub = await CryptoProxy.importPublicKey({ armoredKey: uk.PrivateKey });
    const ak = address.Keys?.[0];
    if (!ak?.PrivateKey) throw new Error('未找到地址私钥');
    let addressKey: any = null;
    if (ak.Token && ak.Signature) {
      try {
        const dec = await CryptoProxy.decryptMessage({
          armoredMessage: ak.Token,
          armoredSignature: ak.Signature,
          decryptionKeys: [userKey],
          verificationKeys: [userPub],
        });
        addressKey = await CryptoProxy.importPrivateKey({ armoredKey: ak.PrivateKey, passphrase: dec.data });
      } catch (e) {
        // fall through to keyPassword
      }
    }
    if (!addressKey) {
      addressKey = await CryptoProxy.importPrivateKey({ armoredKey: ak.PrivateKey, passphrase: this.session.keyPassword });
    }
    const addressPub = await CryptoProxy.importPublicKey({ armoredKey: ak.PublicKey });
    this.user = u;
    this.address = address;
    this.userKey = userKey;
    this.userPub = userPub;
    this.addressKey = addressKey;
    this.addressPub = addressPub;
  }

  // ---------------- Mail ----------------

  async listConversations(limit = 20): Promise<any[]> {
    const q = `/mail/v4/conversations?Page=0&PageSize=${limit}&Limit=${limit}&LabelID[]=0&LabelID[]=5&LabelID[]=24&Sort=SnoozeTime&Desc=1`;
    const j = await this.api(MAIL_BASE, q, {}, APP_MAIL);
    return j.Conversations || [];
  }

  async getConversationMessages(conversationID: string): Promise<any[]> {
    const j = await this.api(MAIL_BASE, '/mail/v4/conversations/' + encodeURIComponent(conversationID), {}, APP_MAIL);
    return j.Messages || [];
  }

  async getMessage(messageID: string): Promise<any> {
    const j = await this.api(MAIL_BASE, '/mail/v4/messages/' + encodeURIComponent(messageID), {}, APP_MAIL);
    return j.Message;
  }

  async decryptBody(armoredBody: string): Promise<string> {
    await this.unlock();
    if (!armoredBody) return '';
    try {
      const dec = await CryptoProxy.decryptMessage({
        armoredMessage: armoredBody,
        decryptionKeys: [this.addressKey, this.userKey],
      });
      return dec.data || '';
    } catch (e1: any) {
      try {
        const dec = await CryptoProxy.decryptMessage({ armoredMessage: armoredBody, decryptionKeys: [this.userKey] });
        return dec.data || '';
      } catch (e2: any) {
        return `[解密失败: ${e1?.message || e1}]`;
      }
    }
  }

  async readConversation(conversationID: string): Promise<any> {
    const messages = await this.getConversationMessages(conversationID);
    const out: any[] = [];
    for (const m of messages) {
      let body = '';
      if (m.Body) body = await this.decryptBody(m.Body);
      const isHtml = /^\s*</.test(body);
      out.push({
        id: m.ID,
        subject: m.Subject || '',
        sender: m.Sender || null,
        toList: m.ToList || [],
        ccList: m.CCList || [],
        bccList: m.BCCList || [],
        recipients: m.Recipients || [],
        time: m.Time,
        unread: m.Unread,
        flags: m.Flags,
        body,
        text: isHtml ? stripHtml(body) : body,
        html: isHtml,
      });
    }
    return out;
  }

  private async getRecipientPublicKeys(address: string): Promise<any[]> {
    const ownEmail = this.address?.Email?.toLowerCase();
    if (address.toLowerCase() === ownEmail || address.toLowerCase() === this.session.email.toLowerCase()) {
      return [this.addressPub];
    }
    const j = await this.api(ACCOUNT_BASE, '/core/v4/keys?Email=' + encodeURIComponent(address), {}, APP_ACCOUNT);
    const keys: any[] = [];
    for (const k of j.Keys || []) {
      try { keys.push(await CryptoProxy.importPublicKey({ armoredKey: k })); } catch {}
    }
    if (!keys.length) throw new Error(`收件人 ${address} 没有可用的 Proton 公钥（非 Proton 地址暂不支持加密发信）`);
    return keys;
  }

  private signingDate(): Date {
    // Bias slightly into the past (plus any HTTP Date clock offset) so the signature
    // timestamp is never ahead of Proton's server clock.
    return new Date(Date.now() + this.serverOffsetMs - 1500);
  }

  async sendMail(opts: { to: string | string[]; subject: string; body: string; html?: boolean; delaySeconds?: number }): Promise<any> {
    await this.unlock();
    const toList = (Array.isArray(opts.to) ? opts.to : [opts.to]).map((a) => a.trim()).filter(Boolean);
    if (!toList.length) throw new Error('缺少收件人');
    if (toList.length !== 1) throw new Error('当前纯协议发信一次仅支持单个收件人（多收件人加密包需按收件人拆分，后续可扩展）');
    const to = toList[0];
    const recipientPubs = await this.getRecipientPublicKeys(to);
    const html = opts.html ? opts.body : `<div>${opts.body.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/\n/g, '<br>')}</div>`;
    const subject = opts.subject || '';
    const address = this.address;
    const ownPub = this.addressPub;
    const cleanPublicKeys = [ownPub, ...recipientPubs];
    const sessionKey = await CryptoProxy.generateSessionKey({ recipientKeys: cleanPublicKeys });
    const { message: encryptedData } = await CryptoProxy.encryptMessage({
      textData: html,
      stripTrailingSpaces: true,
      sessionKey,
      signingKeys: [this.addressKey],
      date: this.signingDate(),
      format: 'binary',
    });
    const selfEnc = await CryptoProxy.encryptSessionKey({ ...sessionKey, encryptionKeys: ownPub, format: 'binary' });
    const merged = new Uint8Array(selfEnc.length + encryptedData.length);
    merged.set(selfEnc, 0); merged.set(encryptedData, selfEnc.length);
    const bodyArmored = await CryptoProxy.getArmoredMessage({ binaryMessage: merged });

    const msgPayload = {
      Message: {
        ToList: toList.map((addr) => ({ Name: addr, Address: addr })),
        CCList: [], BCCList: [],
        Subject: subject,
        Attachments: [],
        MIMEType: 'text/html',
        RightToLeft: 0,
        Flags: 0,
        Sender: { Name: address.Email, Address: address.Email },
        AddressID: address.ID,
        Unread: 0,
        Body: bodyArmored,
      },
    };
    const draft = await this.api(MAIL_BASE, '/mail/v4/messages', { method: 'POST', body: JSON.stringify(msgPayload) }, APP_MAIL);
    const draftID = draft.Message?.ID;
    if (!draftID) throw new Error('创建草稿失败');

    const fd = new FormData();
    fd.append('Packages[text/html][Flags]', '13');
    // own copy / package for sender address
    fd.append(`Packages[text/html][Addresses][${address.Email}][Type]`, '1');
    fd.append(`Packages[text/html][Addresses][${address.Email}][Signature]`, '1');
    fd.append(`Packages[text/html][Addresses][${address.Email}][BodyKeyPacket]`, selfEnc.toBase64());
    // recipient package
    const recipientPubsForTo = recipientPubs;
    for (let i = 0; i < recipientPubsForTo.length; i++) {
      const encKey = await CryptoProxy.encryptSessionKey({ ...sessionKey, encryptionKeys: recipientPubsForTo[i], format: 'binary' });
      const rk = `RecipKeys${i}`;
      fd.append(`Packages[text/html][Addresses][${rk}][Type]`, '1');
      fd.append(`Packages[text/html][Addresses][${rk}][Signature]`, '1');
      fd.append(`Packages[text/html][Addresses][${rk}][BodyKeyPacket]`, encKey.toBase64());
      fd.append(`Packages[text/html][Addresses][${rk}][Email]`, to);
    }
    fd.append('Packages[text/html][MIMEType]', 'text/html');
    fd.append('Packages[text/html][Body]', new Blob([encryptedData]));
    fd.append('Packages[text/html][Type]', '1');
    fd.append('DelaySeconds', String(opts.delaySeconds ?? 10));
    const res = await this.api(MAIL_BASE, '/mail/v4/messages/' + encodeURIComponent(draftID) + '?Source=composer', { method: 'POST', body: fd }, APP_MAIL);
    return { draftID, deliveryTime: res.DeliveryTime, sent: res.Sent };
  }

  // ---------------- Pass aliases ----------------

  async getShareId(): Promise<string> {
    if (this.shareId) return this.shareId;
    const j = await this.api(PASS_BASE, '/pass/v1/share', {}, APP_PASS);
    const share = (j.Shares || []).find((s: any) => s.TargetType === 1) || (j.Shares || [])[0];
    if (!share?.ShareID) throw new Error('未找到 Proton Pass 主保险库');
    this.shareId = share.ShareID;
    return this.shareId;
  }

  async getShareKey(): Promise<any> {
    if (this.shareKey) return this.shareKey;
    await this.unlock();
    const shareId = await this.getShareId();
    const j = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/key?Page=0`, {}, APP_PASS);
    const keys = j.ShareKeys?.Keys || [];
    if (!keys.length) throw new Error('未找到 Pass ShareKey');
    const sk = keys[0];
    const dec = await CryptoProxy.decryptMessage({
      binaryMessage: Uint8Array.fromBase64(sk.Key),
      decryptionKeys: [this.userKey],
      verificationKeys: [this.userKey],
      format: 'binary',
    });
    if (dec.verificationStatus !== 0 && dec.verificationStatus !== undefined) {
      // some keys verify with status 0; ignore if undefined
    }
    this.shareKey = await importKey(dec.data);
    return this.shareKey;
  }

  async decryptPassItem(item: any): Promise<any> {
    const shareKey = await this.getShareKey();
    const rawKey = await decryptData(shareKey, Uint8Array.fromBase64(item.ItemKey), utf8StringToUint8Array('itemkey'));
    const ik = await importKey(rawKey);
    const content = await decryptData(ik, Uint8Array.fromBase64(item.Content), utf8StringToUint8Array('itemcontent'));
    return decodeAliasItemContent(content);
  }

  async passAliasOptions(): Promise<any> {
    const shareId = await this.getShareId();
    const j = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/alias/options`, {}, APP_PASS);
    return j.Options;
  }

  async createAlias(opts: { prefix?: string; name?: string } = {}): Promise<any> {
    await this.unlock();
    const shareKey = await this.getShareKey();
    const shareId = await this.getShareId();
    const options = await this.passAliasOptions();
    const suffixOpt = (options.Suffixes || []).find((s: any) => !s.IsPremium && !s.IsCustom) || (options.Suffixes || [])[0];
    if (!suffixOpt) throw new Error('没有可用的别名后缀');
    let prefix = (opts.prefix || '').trim().toLowerCase();
    if (!prefix) prefix = 'p' + crypto.randomBytes(4).toString('hex');
    if (!/^[a-z0-9][a-z0-9._-]{2,62}$/.test(prefix)) throw new Error('前缀只能包含小写字母/数字/._-，长度 3-63');
    const mailboxIDs = (options.Mailboxes || []).map((m: any) => m.ID);
    if (!mailboxIDs.length) throw new Error('没有可用邮箱绑定 ID');

    const title = (opts.name || `Alias ${prefix}`).trim();
    const itemUuid = crypto.randomBytes(4).toString('hex');
    const nameBytes = Buffer.from(title, 'utf8');
    const meta = Buffer.concat([protoField(1, nameBytes), protoField(3, Buffer.from(itemUuid, 'ascii'))]);
    // Item{metadata, content{alias(empty)}}
    const content = Buffer.concat([protoField(1, meta), Buffer.from([0x12, 0x02, 0x22, 0x00])]);
    const rawItemKey = generateKey();
    const itemKey = await importKey(rawItemKey);
    const encContent = await encryptData(itemKey, content, utf8StringToUint8Array('itemcontent'));
    const encItemKey = await encryptData(shareKey, rawItemKey, utf8StringToUint8Array('itemkey'));

    const reqBody = {
      Item: {
        Content: encContent.toBase64(),
        ContentFormatVersion: 8,
        ItemKey: encItemKey.toBase64(),
        KeyRotation: 1,
        FolderID: null,
      },
      Prefix: prefix,
      SignedSuffix: suffixOpt.SignedSuffix,
      MailboxIDs: mailboxIDs,
    };
    const res = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/alias/custom`, { method: 'POST', body: JSON.stringify(reqBody) }, APP_PASS);
    const item = res.Item;
    return {
      itemID: item.ItemID,
      revision: item.Revision,
      aliasEmail: item.AliasEmail || `${prefix}${suffixOpt.Suffix}`,
      prefix,
      suffix: suffixOpt.Suffix,
      name: title,
      state: item.State,
      flags: item.Flags,
      raw: item,
    };
  }

  async listAliasItems(decrypt = true): Promise<any[]> {
    const shareId = await this.getShareId();
    const j = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/item`, {}, APP_PASS);
    const items = j.Items?.RevisionsData || [];
    const out: any[] = [];
    for (const it of items) {
      let info: any = null;
      if (decrypt) {
        try { info = await this.decryptPassItem(it); } catch {}
      }
      const isAlias = !!(it.AliasEmail || info?.isAlias);
      if (!isAlias) continue;
      out.push({
        itemID: it.ItemID,
        revision: it.Revision,
        aliasEmail: it.AliasEmail || '',
        name: info?.name || '',
        note: info?.note || '',
        state: it.State,
        flags: it.Flags,
        raw: it,
      });
    }
    return out;
  }

  async findAliasItem(itemID: string): Promise<any | null> {
    const all = await this.listAliasItems(true);
    return all.find((x) => x.itemID === itemID || x.itemID.startsWith(itemID)) || null;
  }

  async setAliasStatus(itemID: string, enable: boolean): Promise<any> {
    const shareId = await this.getShareId();
    const j = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/alias/${encodeURIComponent(itemID)}/status`, {
      method: 'PUT',
      body: JSON.stringify({ Enable: enable }),
    }, APP_PASS);
    return j.Item;
  }

  async trashAlias(itemID: string): Promise<any> {
    const shareId = await this.getShareId();
    const item = await this.findAliasItem(itemID);
    if (!item) throw new Error('未找到别名项目: ' + itemID);
    if (item.state === 2) return { alreadyTrashed: true, item };
    const j = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/item/trash`, {
      method: 'POST',
      body: JSON.stringify({ Items: [{ ItemID: item.itemID, Revision: item.revision }] }),
    }, APP_PASS);
    return j;
  }

  async purgeAlias(itemID: string): Promise<any> {
    const shareId = await this.getShareId();
    let item = await this.findAliasItem(itemID);
    if (!item) throw new Error('未找到别名项目: ' + itemID);
    if (item.state !== 2) {
      await this.trashAlias(item.itemID);
      item = await this.findAliasItem(item.itemID);
      if (!item) throw new Error('移入回收站后未找到项目');
    }
    const j = await this.api(PASS_BASE, `/pass/v1/share/${encodeURIComponent(shareId)}/item`, {
      method: 'DELETE',
      body: JSON.stringify({ Items: [{ ItemID: item.itemID, Revision: item.revision }] }),
    }, APP_PASS);
    return j;
  }
}