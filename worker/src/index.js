// Free always-on front door for the meme bot (Cloudflare Workers free plan).
//
//  POST /telegram  Telegram webhook: answers button taps instantly, stores them, wakes GitHub
//  GET  /inbox     the GitHub run reads stored taps/commands (bearer secret)
//  POST /ack       the GitHub run deletes the ones it processed
//  cron            every 10 minutes: wakes GitHub so batches and post slots run on time
//
// Secrets (set by the "Deploy Cloudflare worker" workflow): TELEGRAM_BOT_TOKEN,
// TELEGRAM_MODERATOR_USER_ID, GH_DISPATCH_TOKEN. Shared secrets are derived from the bot token.

const LABELS = {
  a: ['Approved ✅ added to the queue', '✅ Approved · queued'],
  r: ['Rejected ❌ a replacement is coming', '❌ Rejected · replacement coming'],
  c: ['Writing a new caption ✍️', '✍️ Writing a new caption…'],
  n: ['Posting now ⚡', '⚡ Posting now…'],
  approve: ['Approved ✅', '✅ Approved · queued'],
  reject: ['Rejected ❌ a replacement is coming', '❌ Rejected · replacement coming'],
};

async function sha256(text) {
  const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return [...new Uint8Array(digest)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

async function telegram(env, method, body) {
  const response = await fetch(`https://api.telegram.org/bot${env.TELEGRAM_BOT_TOKEN}/${method}`, {
    method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify(body),
  });
  return response.json().catch(() => ({}));
}

async function dispatch(env, task, update) {
  const inputs = { task };
  if (update) inputs.update = JSON.stringify(update);
  const response = await fetch(`https://api.github.com/repos/${env.GITHUB_REPO}/actions/workflows/${env.WORKFLOW_FILE}/dispatches`, {
    method: 'POST',
    headers: {
      authorization: `Bearer ${env.GH_DISPATCH_TOKEN}`,
      accept: 'application/vnd.github+json',
      'user-agent': 'indian-meme-bot-worker',
      'x-github-api-version': '2022-11-28',
    },
    body: JSON.stringify({ ref: 'main', inputs }),
  });
  if (!response.ok) console.log('GitHub dispatch failed', response.status, await response.text());
  return response.ok;
}

async function authorized(request, env) {
  const expected = await sha256(`inbox:${env.TELEGRAM_BOT_TOKEN}`);
  return request.headers.get('authorization') === `Bearer ${expected}`;
}

async function handleTelegram(request, env, ctx) {
  const expected = await sha256(`webhook:${env.TELEGRAM_BOT_TOKEN}`);
  if (request.headers.get('x-telegram-bot-api-secret-token') !== expected) return new Response('forbidden', { status: 403 });
  const update = await request.json();
  const cb = update.callback_query;
  const msg = update.message;
  const from = String((cb || msg || {}).from?.id || '');
  if (cb && cb.data === 'x') {
    ctx.waitUntil(telegram(env, 'answerCallbackQuery', { callback_query_id: cb.id, text: 'Already handled' }));
    return new Response('ok');
  }
  if (from !== String(env.TELEGRAM_MODERATOR_USER_ID)) {
    if (cb) ctx.waitUntil(telegram(env, 'answerCallbackQuery', { callback_query_id: cb.id, text: 'Only the moderator can decide' }));
    return new Response('ok');
  }
  await env.INBOX.put(`u:${String(update.update_id).padStart(12, '0')}`, JSON.stringify(update), { expirationTtl: 7 * 86400 });
  if (cb) {
    const [code] = String(cb.data || '').split(':');
    const [toast, label] = LABELS[code] || ['Got it', '…'];
    ctx.waitUntil(telegram(env, 'answerCallbackQuery', { callback_query_id: cb.id, text: toast }));
    ctx.waitUntil(telegram(env, 'editMessageReplyMarkup', {
      chat_id: cb.message.chat.id, message_id: cb.message.message_id,
      reply_markup: { inline_keyboard: [[{ text: label, callback_data: 'x' }]] },
    }));
  } else if (msg && msg.text && msg.text.startsWith('/')) {
    ctx.waitUntil(telegram(env, 'sendChatAction', { chat_id: msg.chat.id, action: 'typing' }));
  }
  ctx.waitUntil(dispatch(env, 'run', update));
  return new Response('ok');
}

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    if (url.pathname === '/telegram' && request.method === 'POST') return handleTelegram(request, env, ctx);
    if (url.pathname === '/health') return Response.json({ ok: true, repo: env.GITHUB_REPO });
    if (url.pathname === '/inbox' && request.method === 'GET') {
      if (!(await authorized(request, env))) return new Response('forbidden', { status: 403 });
      const listed = await env.INBOX.list({ prefix: 'u:' });
      const keys = listed.keys.map((k) => k.name);
      const updates = (await Promise.all(keys.map((k) => env.INBOX.get(k, 'json')))).filter(Boolean);
      return Response.json({ keys, updates });
    }
    if (url.pathname === '/ack' && request.method === 'POST') {
      if (!(await authorized(request, env))) return new Response('forbidden', { status: 403 });
      const { keys = [] } = await request.json();
      await Promise.all(keys.filter((k) => k.startsWith('u:')).map((k) => env.INBOX.delete(k)));
      return Response.json({ deleted: keys.length });
    }
    return new Response('not found', { status: 404 });
  },

  async scheduled(event, env, ctx) {
    ctx.waitUntil(dispatch(env, 'run'));
  },
};
