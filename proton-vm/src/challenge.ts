import crypto from 'node:crypto';
import fpTemplate from './fp-template.json' with { type: 'json' };

let cachedTemplate: any | null = null;
function loadTemplate() {
  if (!cachedTemplate) cachedTemplate = fpTemplate;
  return JSON.parse(JSON.stringify(cachedTemplate));
}

/**
 * Extract the per-response AES-128 key from the obfuscated challenge v5 bundle.
 * The key expression is built from literal string decoding arithmetic and is safe
 * to evaluate in isolation.
 */
export function extractChallengeKey(html: string): string {
  let m: RegExpExecArray | null;
  const re = /new Uint8Array\((\w+)\[/g;
  let last: RegExpExecArray | null = null;
  while ((m = re.exec(html))) last = m;
  if (!last) throw new Error('Challenge parse error: key array not found');
  const name = last[1];
  let vi = html.lastIndexOf('var ' + name + '=', last.index);
  if (vi < 0) vi = html.lastIndexOf(',' + name + '=', last.index);
  if (vi < 0) throw new Error('Challenge parse error: key assignment not found');
  const marker = html[vi] === ',' ? ',' + name + '=' : 'var ' + name + '=';
  const start = vi + marker.length;
  let i = start;
  let depth = 0;
  let quote: string | null = null;
  let esc = false;
  for (; i < html.length; i++) {
    const ch = html[i];
    if (quote) {
      if (esc) esc = false;
      else if (ch === '\\') esc = true;
      else if (ch === quote) quote = null;
      continue;
    }
    if (ch === "'" || ch === '"') { quote = ch; continue; }
    if ('([{'.includes(ch)) depth++;
    else if (')]}'.includes(ch)) depth--;
    else if (ch === ',' && depth === 0) break;
  }
  const expr = html.slice(start, i);
  let key: any;
  try {
    key = (new Function('return (' + expr + ')'))();
  } catch (e: any) {
    throw new Error('Challenge parse error: key eval failed: ' + e?.message);
  }
  if (typeof key !== 'string' || key.length !== 16) {
    throw new Error('Challenge parse error: bad key length ' + (key?.length ?? typeof key));
  }
  return key;
}

export function extractChallengeId(html: string): string {
  const idx = html.indexOf('child.message.data');
  if (idx >= 0) {
    const region = html.slice(idx, idx + 600);
    const m = region.match(/id:'([^']+)'/);
    if (m) return m[1];
  }
  const all = [...html.matchAll(/id:'([A-Za-z0-9_.-]{8,})'/g)].map((x) => x[1]);
  if (all.length) return all[all.length - 1];
  throw new Error('Challenge parse error: challenge id not found');
}

export function buildFingerprint(email: string) {
  const fp = loadTemplate();
  fp.visitorId = crypto.randomBytes(16).toString('hex');
  fp.frame = { name: 'login' };
  fp.ancestorOrigin = 'https://account.proton.me';
  fp.keydown = email.split('');
  const clickMs = 1800 + Math.floor(Math.random() * 2600);
  fp.click = { [String(clickMs)]: [0, 0] };
  fp.duration = [];
  return fp;
}

export function encryptFingerprint(obj: any, key: string): string {
  const txt = JSON.stringify(obj);
  const cipher = crypto.createCipheriv('aes-128-cbc', Buffer.from(key, 'ascii'), Buffer.alloc(16, 0));
  return Buffer.concat([cipher.update(Buffer.from(txt, 'utf8')), cipher.final()]).toString('base64');
}