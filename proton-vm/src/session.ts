import fs from 'node:fs';
import path from 'node:path';
import os from 'node:os';

export interface ProtonSession {
  version: 1;
  email: string;
  uid: string;
  userId?: string;
  accessToken: string;
  refreshToken: string;
  cookies: Record<string, string>;
  keySalt?: string;
  keyPassword?: string;
  scopes?: string[];
  updatedAt: string;
}

export function defaultSessionPath(): string {
  return process.env.PROTON_SESSION || path.join(os.homedir(), '.proton-pure', 'session.json');
}

export function loadSession(sessionPath?: string): ProtonSession {
  const p = sessionPath || defaultSessionPath();
  if (!fs.existsSync(p)) {
    throw new Error(`未找到登录态文件: ${p}\n请先执行: proton login <邮箱> <密码>`);
  }
  const s = JSON.parse(fs.readFileSync(p, 'utf8'));
  if (!s || !s.uid || !s.accessToken || !s.refreshToken) {
    throw new Error(`登录态文件损坏: ${p}`);
  }
  return s;
}

export function saveSession(session: ProtonSession, sessionPath?: string): string {
  const p = sessionPath || defaultSessionPath();
  fs.mkdirSync(path.dirname(p), { recursive: true });
  session.updatedAt = new Date().toISOString();
  fs.writeFileSync(p, JSON.stringify(session, null, 2), { encoding: 'utf8', mode: 0o600 });
  try { fs.chmodSync(p, 0o600); } catch {}
  return p;
}