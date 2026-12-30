import { setupProxy } from './src/config.ts';
import { ProtonClient } from './src/client.ts';
import { loadSession } from './src/session.ts';

const alias = (process.argv[2] || '').toLowerCase();
const afterSec = Number(process.argv[3] || Math.floor(Date.now() / 1000) - 60);
const timeoutSec = Number(process.argv[4] || 120);
const strictAfter = process.env.PROTON_OTP_STRICT === '1';
const afterSkew = strictAfter ? 3 : 60;
const sessPath = process.env.PROTON_SESSION || './session.json';

setupProxy(process.env.PROTON_PROXY || 'http://127.0.0.1:17890');
const session = loadSession(sessPath);
const client = new ProtonClient(session, { sessionPath: sessPath });

const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const deadline = Date.now() + timeoutSec * 1000;
let lastErr = '';
while (Date.now() < deadline) {
  try {
    const convs = await client.listConversations(20);
    for (const c of convs) {
      if (c.Time && Number(c.Time) + 180 < afterSec) continue;
      const quick = JSON.stringify(c.Recipients || []) + String(c.Subject || '') + JSON.stringify(c.Senders || []);
      if (!quick.toLowerCase().includes(alias) && !/meta|facebook|instagram/i.test(quick)) continue;
      let msgs: any[] = [];
      try { msgs = await client.readConversation(c.ID); } catch (e: any) { lastErr = String(e?.message || e); continue; }
      for (const m of msgs) {
        const recip = [...(m.toList || []), ...(m.recipients || [])]
          .map((x: any) => String(x?.Address || x?.Email || x || '').toLowerCase());
        const blob = (recip.join(',') + ' ' + JSON.stringify(m.sender || '') + ' ' + String(m.subject || '')).toLowerCase();
        if (!recip.some((a: string) => a.includes(alias))) continue;
        if (m.time && Number(m.time) + afterSkew < afterSec) continue;
        let text = String(m.text || '');
        if (!text.trim() && m.id) {
          try {
            const full: any = await client.getMessage(m.id);
            const b = full?.Body || '';
            if (b) text = await client.decryptBody(b);
          } catch {}
        }
        text = text.replace(/<[^>]+>/g, ' ');
        const mm = text.match(/(?:code|コード|验证码|認証コード|security code)[^0-9]{0,60}(\d{6})/i)
          || text.match(/(?<!\d)(\d{6})(?!\d)/);
        if (mm) {
          console.log(JSON.stringify({ ok: true, otp: mm[1], subject: m.subject || '' }));
          process.exit(0);
        }
      }
    }
    lastErr = '';
  } catch (e: any) {
    lastErr = String(e?.message || e);
    try { await client.refresh(); } catch {}
  }
  await sleep(2500);
}
console.log(JSON.stringify({ ok: false, error: lastErr || 'timeout wait otp' }));
process.exit(2);