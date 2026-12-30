import fs from 'node:fs';
import path from 'node:path';
import { setupProxy } from './config.ts';
import { ProtonClient } from './client.ts';
import { loadSession, defaultSessionPath } from './session.ts';

function usage() {
  console.log(`proton-pure — Proton Mail + Pass 别名 纯协议客户端

用法:
  proton login <邮箱> <密码>               纯协议登录并保存会话
  proton whoami                            查看当前账号信息
  proton inbox [limit] [--keyword 词]      查看收件箱/最近会话（默认 20 条）
  proton read <序号|会话ID>                读取并解密会话内容
  proton send --to <邮箱> --subject <主题> --body <正文> [--html] [--file 正文文件]
  proton alias create [--prefix 前缀] [--name 标题]   创建 Pass 别名
  proton alias list                       列出 Pass 别名
  proton alias disable <itemID>           禁用别名
  proton alias enable <itemID>            启用别名
  proton alias trash <itemID>             移入回收站
  proton alias purge <itemID>             永久删除别名
  proton alias delete <itemID> [--permanent]  删除（默认回收站，--permanent 永久删除）

全局选项:
  --session <路径>   指定会话文件（默认 ${defaultSessionPath()}）
  --proxy <URL>      指定代理（默认 PROTON_PROXY / HTTPS_PROXY，否则 http://127.0.0.1:7897）
  --json             以 JSON 输出
`);
}

function parseArgs(argv: string[]) {
  const flags: Record<string, any> = {};
  const pos: string[] = [];
  const booleanFlags = new Set(['json', 'html', 'permanent', 'help', 'h']);
  for (let i = 0; i < argv.length; i++) {
    const a = argv[i];
    if (a === '-h') { flags.help = true; continue; }
    if (a.startsWith('--')) {
      const key = a.slice(2);
      if (booleanFlags.has(key)) { flags[key] = true; continue; }
      const next = argv[i + 1];
      if (next !== undefined && !next.startsWith('--')) { flags[key] = next; i++; }
      else flags[key] = true;
      continue;
    }
    pos.push(a);
  }
  return { flags, pos };
}

function fmtTime(t: any): string {
  const n = Number(t);
  if (!n) return '-';
  try { return new Date(n * 1000).toLocaleString('zh-CN', { hour12: false }); } catch { return String(t); }
}
function addrOf(x: any): string {
  if (!x) return '';
  if (typeof x === 'string') return x;
  return x.Address || x.Email || x.Name || '';
}
function senderOf(c: any): string {
  const s = c.Senders?.[0] || c.Sender || c.From;
  if (s) return addrOf(s);
  return '';
}
function recipientsOf(m: any): string[] {
  const rec = (m.Recipients || []).map((r: any) => addrOf(r) + (r.IsSimpleLogin ? '[别名]' : ''));
  if (rec.length) return rec;
  const list = (m.ToList || []).map(addrOf);
  return list;
}

function makeClient(flags: any): ProtonClient {
  const session = loadSession(flags.session);
  return new ProtonClient(session, { sessionPath: flags.session });
}

async function main() {
  const argv = process.argv.slice(2);
  const { flags, pos } = parseArgs(argv);
  setupProxy(flags.proxy);
  if (!pos.length || flags.help || pos[0] === 'help') { usage(); return; }

  const cmd = pos[0];

  if (cmd === 'login') {
    const email = pos[1], password = pos[2];
    if (!email || !password) throw new Error('用法: proton login <邮箱> <密码>');
    console.error('正在纯协议登录（challenge v5 + SRP）...');
    const client = await ProtonClient.login(email, password, { sessionPath: flags.session });
    const prof = await client.getProfile();
    const output: any = {
      ok: true,
      email,
      uid: client.session.uid,
      userId: client.session.userId,
      name: prof.User?.Name,
      scopes: client.session.scopes,
      sessionPath: flags.session || defaultSessionPath(),
    };
    if (flags.json) console.log(JSON.stringify(output, null, 2));
    else {
      console.log(`登录成功: ${email}`);
      console.log(`UID: ${output.uid}`);
      console.log(`用户名: ${output.name || '-'}`);
      console.log(`会话已保存: ${output.sessionPath}`);
    }
    return;
  }

  if (cmd === 'whoami') {
    const client = makeClient(flags);
    const prof = await client.getProfile();
    const addrs = await (client as any).api('https://account.proton.me/api', '/core/v4/addresses', {}, 'web-account@5.9.0');
    const out = {
      email: client.session.email,
      uid: client.session.uid,
      userId: client.session.userId,
      name: prof.User?.Name,
      addresses: (addrs.Addresses || []).map((a: any) => ({ email: a.Email, id: a.ID, status: a.Status })),
      scopes: client.session.scopes,
      sessionPath: flags.session || defaultSessionPath(),
    };
    if (flags.json) console.log(JSON.stringify(out, null, 2));
    else {
      console.log(`邮箱: ${out.email}`);
      console.log(`用户名: ${out.name || '-'}`);
      console.log(`UID: ${out.uid}`);
      console.log(`地址: ${out.addresses.map((a: any) => a.email).join(', ')}`);
      console.log(`Scopes: ${(out.scopes || []).join(', ')}`);
    }
    return;
  }

  if (cmd === 'inbox' || cmd === 'list') {
    const client = makeClient(flags);
    const limit = Number(pos[1] || flags.limit || 20);
    const convs = await client.listConversations(limit);
    if (flags.json) { console.log(JSON.stringify(convs, null, 2)); return; }
    if (!convs.length) { console.log('（没有会话）'); return; }
    console.log(`共 ${convs.length} 个会话（最近 ${limit} 条内）：`);
    convs.forEach((c: any, i: number) => {
      const unread = c.Unread || c.NumUnread ? '● ' : '  ';
      const count = (c.NumMessages && c.NumMessages > 1) ? ` (${c.NumMessages})` : '';
      console.log(`${String(i + 1).padStart(2, ' ')}. ${unread}${fmtTime(c.Time)}  ${senderOf(c)}  ${c.Subject || '(无主题)'}${count}`);
      console.log(`    id: ${c.ID}`);
    });
    return;
  }

  if (cmd === 'read') {
    const key = pos[1] || flags.id;
    if (!key) throw new Error('用法: proton read <序号|会话ID>');
    const client = makeClient(flags);
    let convID = key;
    if (/^\d+$/.test(String(key))) {
      const convs = await client.listConversations(50);
      const idx = Number(key) - 1;
      if (!convs[idx]) throw new Error(`序号超出范围（1-${convs.length}）`);
      convID = convs[idx].ID;
    }
    const messages = await client.readConversation(convID);
    if (flags.json) { console.log(JSON.stringify(messages, null, 2)); return; }
    console.log(`会话 ${convID}，共 ${messages.length} 封邮件\n`);
    for (const m of messages) {
      console.log(`=== ${m.subject || '(无主题)'} ===`);
      console.log(`发件人: ${addrOf(m.sender)}`);
      console.log(`收件人: ${recipientsOf(m).join(', ') || '-'}`);
      console.log(`时间: ${fmtTime(m.time)}`);
      console.log('--- 正文 ---');
      console.log(m.text || '(空)');
      console.log('');
    }
    return;
  }

  if (cmd === 'send') {
    const to = flags.to || pos[1];
    let body = flags.body ?? pos[3] ?? '';
    if (flags.file) body = fs.readFileSync(path.resolve(flags.file), 'utf8');
    const subject = flags.subject ?? pos[2] ?? '';
    if (!to) throw new Error('用法: proton send --to <邮箱> --subject <主题> --body <正文>');
    const client = makeClient(flags);
    const res = await client.sendMail({ to, subject, body, html: !!flags.html, delaySeconds: flags.delay ? Number(flags.delay) : 10 });
    if (flags.json) console.log(JSON.stringify(res, null, 2));
    else console.log(`已发送: ${res.draftID}${res.deliveryTime ? '，投递时间 ' + fmtTime(res.deliveryTime) : ''}`);
    return;
  }

  if (cmd === 'alias') {
    const sub = pos[1];
    const client = makeClient(flags);
    if (sub === 'create') {
      const res = await client.createAlias({ prefix: flags.prefix, name: flags.name });
      if (flags.json) console.log(JSON.stringify(res, null, 2));
      else {
        console.log(`别名已创建: ${res.aliasEmail}`);
        console.log(`ItemID: ${res.itemID}`);
        console.log(`名称: ${res.name}`);
      }
      return;
    }
    if (sub === 'list') {
      const list = await client.listAliasItems(!flags['no-decrypt']);
      if (flags.json) { console.log(JSON.stringify(list, null, 2)); return; }
      if (!list.length) { console.log('（没有别名）'); return; }
      list.forEach((it, i) => {
        const flagsStr = `state=${it.state} flags=${it.flags}`;
        console.log(`${i + 1}. ${it.aliasEmail || '(未知邮箱)'}  ${it.name || ''}  ${flagsStr}`);
        console.log(`   itemID: ${it.itemID}`);
      });
      return;
    }
    const itemArg = pos[2] || flags.id;
    if (sub === 'disable' || sub === 'enable') {
      if (!itemArg) throw new Error(`用法: proton alias ${sub} <itemID>`);
      const item = await client.setAliasStatus(itemArg, sub === 'enable');
      if (flags.json) console.log(JSON.stringify(item, null, 2));
      else console.log(`${sub === 'enable' ? '已启用' : '已禁用'}: ${itemArg}`);
      return;
    }
    if (sub === 'trash' || sub === 'delete') {
      if (!itemArg) throw new Error(`用法: proton alias ${sub} <itemID>`);
      if (sub === 'delete' && flags.permanent) {
        await client.trashAlias(itemArg);
        await client.purgeAlias(itemArg);
        if (flags.json) console.log(JSON.stringify({ ok: true, itemID: itemArg, permanent: true }, null, 2));
        else console.log(`已永久删除: ${itemArg}`);
      } else {
        const res = await client.trashAlias(itemArg);
        if (flags.json) console.log(JSON.stringify(res, null, 2));
        else console.log(`已移入回收站: ${itemArg}`);
      }
      return;
    }
    if (sub === 'purge') {
      if (!itemArg) throw new Error('用法: proton alias purge <itemID>');
      await client.purgeAlias(itemArg);
      if (flags.json) console.log(JSON.stringify({ ok: true, itemID: itemArg }, null, 2));
      else console.log(`已永久删除: ${itemArg}`);
      return;
    }
    throw new Error('未知 alias 子命令，使用 proton help 查看帮助');
  }

  throw new Error('未知命令: ' + cmd + '，使用 proton help 查看帮助');
}

main().catch((e: any) => {
  console.error('错误:', e?.message || e);
  if (process.env.PROTON_DEBUG) console.error(e?.stack || e);
  process.exit(1);
});