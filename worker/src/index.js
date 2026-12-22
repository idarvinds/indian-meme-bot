// Free always-on front door for the meme bot (Cloudflare Workers free plan).
//
//  POST /telegram  Telegram webhook: answers button taps instantly, stores them, wakes GitHub
//  GET  /inbox     the GitHub run reads stored taps/commands (bearer secret)
//  POST /ack       the GitHub run deletes the ones it processed
//  POST /setup     the "Connect Cloudflare worker" GitHub workflow delivers the bot secrets,
//                  authenticated with GitHub's signed OIDC token (no shared password needed)
//  GET  /health    is it up, and has it been connected?
//  cron            every 10 minutes: wakes GitHub so batches and post slots run on time
//
// Secrets live in the KV namespace under "config" (TELEGRAM_BOT_TOKEN,
// TELEGRAM_MODERATOR_USER_ID, GH_DISPATCH_TOKEN). The inbox and webhook secrets are derived
// from the bot token, so GitHub and the worker agree on them without extra configuration.

const OIDC_ISSUER = 'https://token.actions.githubusercontent.com';
const OIDC_AUDIENCE = 'indian-meme-bot-worker';
const LABELS = {
  a: ['Approved ✅ added to the queue', '✅ Approved · queued'],
  r: ['Rejected ❌ a replacement is coming', '❌ Rejected · replacement coming'],
  c: ['Writing a new caption ✍️', '✍️ Writing a new caption…'],
  n: ['Posting now ⚡', '⚡ Posting now…'],
  approve: ['Approved ✅', '✅ Approved · queued'],
  reject: ['Rejected ❌ a replacement is coming', '❌ Rejected · replacement coming'],
};

let cachedConfig = null;
async function config(env) {
  if (!cachedConfig) cachedConfig = await env.INBOX.get('config', 'json');
  return cachedConfig;
}

async function sha256(text) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

function b64url(segment) {
  const s = segment.replace(/-/g, '+').replace(/_/g, '/');
  return Uint8Array.from(atob(s + '='.repeat((4 - (s.length % 4)) % 4)), (c) => c.charCodeAt(0));
}

// Returns the verified claims, or throws an Error whose message says why (no secrets in it).
export async function checkGithubOidc(jwt, repo, fetchImpl = fetch, now = Date.now() / 1000) {
  const parts = String(jwt || '').split('.');
  if (parts.length !== 3) throw new Error('not a JWT');
  const [h, p, s] = parts;
  const header = JSON.parse(new TextDecoder().decode(b64url(h)));
  const claims = JSON.parse(new TextDecoder().decode(b64url(p)));
  if (header.alg !== 'RS256') throw new Error('unexpected alg');
  const response = await fetchImpl(`${OIDC_ISSUER}/.well-known/jwks`, { headers: { 'user-agent': 'indian-meme-bot-worker', accept: 'application/json' } });
  if (!response.ok) throw new Error(`jwks fetch HTTP ${response.status}`);
  const jwks = await response.json();
  const jwk = (jwks.keys || []).find((k) => k.kid === header.kid);
  if (!jwk) throw new Error('signing key not found');
  const key = await crypto.subtle.importKey('jwk', { kty: jwk.kty, n: jwk.n, e: jwk.e, alg: 'RS256', ext: true },
    { name: 'RSASSA-PKCS1-v1_5', hash: 'SHA-256' }, false, ['verify']);
  if (!(await crypto.subtle.verify('RSASSA-PKCS1-v1_5', key, b64url(s), new TextEncoder().encode(`${h}.${p}`)))) throw new Error('bad signature');
  const checks = {
    issuer: claims.iss === OIDC_ISSUER,
    audience: claims.aud === OIDC_AUDIENCE,
    repository: claims.repository === repo,
    branch: claims.ref === 'refs/heads/main',
    expiry: claims.exp > now && (claims.nbf || 0) <= now + 60,
    workflow: String(claims.workflow_ref || '').includes('/.github/workflows/connect-worker.yml@'),
  };
  const failed = Object.keys(checks).filter((k) => !checks[k]);
  if (failed.length) throw new Error(`claim mismatch: ${failed.join(', ')}`);
  return claims;
}

export async function verifyGithubOidc(jwt, repo, fetchImpl = fetch, now = Date.now() / 1000) {
  try {
    return await checkGithubOidc(jwt, repo, fetchImpl, now);
  } catch {
    return null;
  }
}

async function telegram(cfg, method, body) {
  const response = await fetch(`https://api.telegram.org/bot${cfg.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  return response.json().catch(() => ({}));
}

async function dispatch(env, cfg, task, update) {
  const inputs = { task };
  if (update) inputs.update = JSON.stringify(update).slice(0, 60000);
  const response = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW_FILE}/dispatches`, {
    method: 'POST',
    headers: {
      authorization: `Bearer ${cfg.GH_DISPATCH_TOKEN}`,
      accept: 'application/vnd.github+json',
      'user-agent': 'indian-meme-bot-worker',
      'x-github-api-version': '2022-11-28',
    },
    body: JSON.stringify({ ref: 'main', inputs }),
  });
  if (!response.ok) console.log('GitHub dispatch failed', response.status, await response.text());
  return response.ok;
}

async function inboxAuthorized(request, cfg) {
  return request.headers.get('authorization') === `Bearer ${await sha256(`inbox:${cfg.TELEGRAM_BOT_TOKEN}`)}`;
}

async function handleTelegram(request, env, ctx, cfg) {
  if (request.headers.get('x-telegram-bot-api-secret-token') !== await sha256(`webhook:${cfg.TELEGRAM_BOT_TOKEN}`)) {
    return new Response('forbidden', { status: 403 });
  }
  const update = await request.json();
  const cb = update.callback_query;
  const post = update.channel_post;
  const msg = update.message || post;
  const from = String((cb || msg || {}).from?.id || '');
  // Only channel admins can post in a channel, so a command posted in the bot's own channel counts as the moderator's.
  const fromOwnChannel = Boolean(post && cfg.TELEGRAM_CHAT_ID && String(post.chat?.id) === String(cfg.TELEGRAM_CHAT_ID));
  if (cb && cb.data === 'x') {
    ctx.waitUntil(telegram(cfg, 'answerCallbackQuery', { callback_query_id: cb.id, text: 'Already handled' }));
    return new Response('ok');
  }
  if (from !== String(cfg.TELEGRAM_MODERATOR_USER_ID) && !fromOwnChannel) {
    if (cb) ctx.waitUntil(telegram(cfg, 'answerCallbackQuery', { callback_query_id: cb.id, text: 'Only the moderator can decide' }));
    return new Response('ok');
  }
  await env.INBOX.put(`u:${String(update.update_id).padStart(12, '0')}`, JSON.stringify(update), { expirationTtl: 7 * 86400 });
  if (cb) {
    const [code] = String(cb.data || '').split(':');
    const [toast, label] = LABELS[code] || ['Got it', '…'];
    ctx.waitUntil(telegram(cfg, 'answerCallbackQuery', { callback_query_id: cb.id, text: toast }));
    ctx.waitUntil(telegram(cfg, 'editMessageReplyMarkup', {
      chat_id: cb.message.chat.id, message_id: cb.message.message_id,
      reply_markup: { inline_keyboard: [[{ text: label, callback_data: 'x' }]] },
    }));
  } else if (msg && msg.text && msg.text.startsWith('/')) {
    ctx.waitUntil(telegram(cfg, 'sendChatAction', { chat_id: msg.chat.id, action: 'typing' }));
  }
  ctx.waitUntil(dispatch(env, cfg, 'run', update));
  return new Response('ok');
}

async function handleSetup(request, env) {
  const token = (request.headers.get('authorization') || '').replace(/^Bearer\s+/i, '');
  let claims;
  try {
    claims = await checkGithubOidc(token, env.GITHUB_REPO);
  } catch (error) {
    return new Response(`forbidden: ${error.message}`, { status: 403 });
  }
  const body = await request.json();
  const cfg = {
    TELEGRAM_BOT_TOKEN: String(body.telegram_bot_token || ''),
    TELEGRAM_MODERATOR_USER_ID: String(body.telegram_moderator_user_id || ''),
    GH_DISPATCH_TOKEN: String(body.gh_dispatch_token || ''),
    TELEGRAM_CHAT_ID: String(body.telegram_chat_id || ''),
  };
  if (!cfg.TELEGRAM_BOT_TOKEN || !/^\d+$/.test(cfg.TELEGRAM_MODERATOR_USER_ID) || !cfg.GH_DISPATCH_TOKEN) {
    return new Response('missing values', { status: 400 });
  }
  await env.INBOX.put('config', JSON.stringify(cfg));
  cachedConfig = cfg;
  return Response.json({ ok: true, run: claims.run_id });
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname === '/setup' && request.method === 'POST') return handleSetup(request, env);
    const cfg = await config(env);
    if (url.pathname === '/health') return Response.json({ ok: true, repo: env.GITHUB_REPO, connected: Boolean(cfg) });
    if (!cfg) return new Response('not connected yet', { status: 503 });
    if (url.pathname === '/telegram' && request.method === 'POST') return handleTelegram(request, env, ctx, cfg);
    if (url.pathname === '/inbox' && request.method === 'GET') {
      if (!(await inboxAuthorized(request, cfg))) return new Response('forbidden', { status: 403 });
      const listed = await env.INBOX.list({ prefix: 'u:' });
      const keys = listed.keys.map((k) => k.name);
      const updates = (await Promise.all(keys.map((k) => env.INBOX.get(k, 'json')))).filter(Boolean);
      return Response.json({ keys, updates });
    }
    if (url.pathname === '/audit' && request.method === 'POST') {
      // Private profile analytics from the audit task (the GitHub repo is public); kept 7 days.
      if (!(await inboxAuthorized(request, cfg))) return new Response('forbidden', { status: 403 });
      const body = await request.text();
      if (body.length > 2_000_000) return new Response('too large', { status: 413 });
      await env.INBOX.put('audit', body, { expirationTtl: 7 * 86400 });
      return Response.json({ stored: body.length });
    }
    if (url.pathname === '/ack' && request.method === 'POST') {
      if (!(await inboxAuthorized(request, cfg))) return new Response('forbidden', { status: 403 });
      const { keys = [] } = await request.json();
      await Promise.all(keys.filter((k) => k.startsWith('u:')).map((k) => env.INBOX.delete(k)));
      return Response.json({ deleted: keys.length });
    }
    return new Response('not found', { status: 404 });
  },

  async scheduled(event, env, ctx) {
    const cfg = await config(env);
    if (cfg) ctx.waitUntil(dispatch(env, cfg, 'run'));
  },
};
