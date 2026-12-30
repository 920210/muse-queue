import { ProxyAgent, setGlobalDispatcher } from 'undici';

export const ACCOUNT_BASE = 'https://api.protonmail.ch';
export const MAIL_BASE = 'https://api.protonmail.ch';
export const PASS_BASE = 'https://api.protonmail.ch';
export const CHALLENGE_URL =
  'https://api.protonmail.ch/challenge/v5/html?Type=0&Name=login&Lang=en-US';

export const APP_ACCOUNT = 'web-account@5.9.0';
export const APP_MAIL = 'web-mail@5.0.147.11';
export const APP_PASS = 'web-pass@1.0.0';
export const ACCEPT_API = 'application/vnd.protonmail.v1+json';

export const USER_AGENT =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36 Edg/149.0.0.0';

export const BROWSER_HEADERS: Record<string, string> = {
  'user-agent': USER_AGENT,
  'accept-language': 'en-US',
  'sec-ch-ua': '"Not.A/Brand";v="99", "Chromium";v="136"',
  'sec-ch-ua-mobile': '?0',
  'sec-ch-ua-platform': '"Windows"',
  'x-pm-locale': 'en_US',
  'accept': ACCEPT_API,
};

export function setupProxy(proxyArg?: string) {
  let proxy = proxyArg || process.env.PROTON_PROXY || process.env.HTTPS_PROXY || process.env.HTTP_PROXY || 'http://127.0.0.1:7897';
  if (proxy === 'direct' || proxy === 'none' || proxy === '') return;
  try {
    setGlobalDispatcher(new ProxyAgent(proxy));
    console.error(`[proxy] ${proxy}`);
  } catch (e: any) {
    console.error(`[proxy] invalid ${proxy}: ${e?.message || e}`);
  }
}