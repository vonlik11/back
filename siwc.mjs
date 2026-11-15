import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { spawnSync } from "node:child_process";
import http from "node:http";
import { fileURLToPath } from "node:url";
import { createRemoteJWKSet, jwtVerify, customFetch } from "jose";

const directory = path.dirname(fileURLToPath(import.meta.url));
const command = process.argv[2];
const telegramId = process.argv[3];
if ((telegramId !== undefined && !/^[1-9][0-9]{0,15}$/.test(telegramId)) || (["login-telegram", "login-telegram-new"].includes(command) && !telegramId)) {
  console.error("Укажите корректный Telegram ID.");
  process.exit(2);
}
const authRoot = path.join(directory, ".auth");
const authDir = telegramId ? path.join(authRoot, "telegram", telegramId) : authRoot;
const apiMasterFile = path.join(authRoot, "master.key");
const credFile = path.join(authDir, "chatgpt.enc");
const apiKeyFile = path.join(authDir, "api-key.enc");
const providerFile = path.join(authDir, "provider");
const providerConfigFile = path.join(authDir, "provider.json");
const hostFile = path.join(authDir, "host.json");
const registrationFile = path.join(authDir, "registration.json");
const resource = "https://api.openai.com/v1";
const issuer = "https://auth.openai.com";
const tokenEndpoint = `${issuer}/api/accounts/oauth/token`;
async function oauthFetch(url, options) {
  const response = await fetch(url, options);
  if (!response.ok) {
    const error = new Error(`OpenAI HTTP ${response.status}`);
    error.code = `HTTP_${response.status}`;
    error.httpStatus = response.status;
    await response.body?.cancel();
    throw error;
  }
  return response;
}
const jwks = createRemoteJWKSet(new URL(`${issuer}/.well-known/jwks.json`), { [customFetch]: oauthFetch });
const loginStatusFile = path.join(authDir, "login-status.json");
function loginStatus(state, stage, error) {
  const rawCode = error?.code || error?.cause?.code || error?.name || "UNKNOWN";
  const code = /^[A-Za-z0-9_]{1,80}$/.test(rawCode) ? rawCode : "UNKNOWN";
  const status = { state, stage, updated_at: new Date().toISOString() };
  if (error) Object.assign(status, { code, http_status: error.httpStatus || null,
    provider_code: error.providerCode || null, request_id: error.requestId || null });
  writePrivateFile(loginStatusFile, JSON.stringify(status));
  return status;
}
function callbackErrorText(stage, status) {
  const stages = { client_validation: "проверка регистрации", token_exchange: "обмен кода на токен", permission_check: "разрешение использования плана", id_token_validation: "проверка подписи токена", credential_storage: "сохранение сессии" };
  const message = status.http_status === 403 ? "OpenAI отклонил серверный запрос (HTTP 403). Проверьте доступ сервера к OpenAI; повторное открытие старой ссылки не поможет."
    : stage === "permission_check" ? "Не получено разрешение на использование плана ChatGPT."
    : "Подключение не завершено. В Mark сохранён безопасный диагностический код.";
  return `${message}<br>Этап: ${stages[stage] || "подключение"}. Код: ${status.provider_code || status.code}.${status.request_id ? ` Request ID: ${status.request_id}.` : ""}`;
}

function stableHostId() {
  fs.mkdirSync(authDir, { recursive: true });
  if (fs.existsSync(hostFile)) return JSON.parse(fs.readFileSync(hostFile, "utf8")).id;
  const id = `urn:uuid:${crypto.randomUUID()}`;
  fs.writeFileSync(hostFile, JSON.stringify({ id }, null, 2), { mode: 0o600 });
  return id;
}

function windowsDpapi(operation, data) {
  const script = [
    "$ErrorActionPreference = 'Stop'",
    "Add-Type -AssemblyName System.Security",
    "$inputBytes = [Convert]::FromBase64String([Console]::In.ReadToEnd())",
    `$outputBytes = [System.Security.Cryptography.ProtectedData]::${operation}($inputBytes, $null, [System.Security.Cryptography.DataProtectionScope]::CurrentUser)`,
    "[Console]::Write([Convert]::ToBase64String($outputBytes))",
  ].join("; ");
  const result = spawnSync("powershell.exe", ["-NoProfile", "-NonInteractive", "-Command", script], {
    input: data,
    encoding: "utf8",
    windowsHide: true,
    timeout: 15_000,
  });
  const output = result.stdout?.trim();
  if (result.error || result.status !== 0 || !output || !/^[A-Za-z0-9+/]+={0,2}$/.test(output)) {
    const action = operation === "Protect" ? "сохранить" : "прочитать";
    const detail = result.error?.code || (result.status !== 0 ? `код выхода ${result.status}` : "пустой или неверный результат");
    throw new Error(`Windows DPAPI не смог ${action} сессию ChatGPT (${detail}).`);
  }
  return output;
}

function protect(value) {
  const b64 = Buffer.from(value, "utf8").toString("base64");
  if (process.platform === "win32") {
    try { return JSON.stringify({ version: 1, platform: "win32-dpapi", data: windowsDpapi("Protect", b64) }); }
    catch {}
  }
  if (process.platform === "linux" || process.platform === "darwin" || process.platform === "win32") {
    const iv = crypto.randomBytes(12);
    const cipher = crypto.createCipheriv("aes-256-gcm", localMasterKey(), iv);
    const encrypted = Buffer.concat([cipher.update(value, "utf8"), cipher.final()]);
    return JSON.stringify({ version: 2, platform: "local-aes-256-gcm", iv: iv.toString("base64"), tag: cipher.getAuthTag().toString("base64"), data: encrypted.toString("base64") });
  }
  throw new Error("Для этой операционной системы нет защищённого хранилища токена.");
}

function unprotect(envelope) {
  const parsed = JSON.parse(envelope);
  if (parsed.platform === "win32-dpapi" && process.platform === "win32") {
    return Buffer.from(windowsDpapi("Unprotect", parsed.data), "base64").toString("utf8");
  }
  if (parsed.platform === "local-aes-256-gcm") {
    const decipher = crypto.createDecipheriv("aes-256-gcm", localMasterKey(), Buffer.from(parsed.iv, "base64"));
    decipher.setAuthTag(Buffer.from(parsed.tag, "base64"));
    return Buffer.concat([decipher.update(Buffer.from(parsed.data, "base64")), decipher.final()]).toString("utf8");
  }
  if (parsed.platform === "file-permissions" && process.platform !== "win32") return Buffer.from(parsed.data, "base64").toString("utf8");
  throw new Error("Хранилище ChatGPT создано на другой платформе. Не переносите этот файл; выполните вход заново.");
}

function localMasterKey() {
  fs.mkdirSync(authRoot, { recursive: true });
  try {
    const fd = fs.openSync(apiMasterFile, "wx", 0o600);
    try { fs.writeSync(fd, crypto.randomBytes(32)); }
    finally { fs.closeSync(fd); }
  } catch (error) {
    if (error.code !== "EEXIST") throw error;
  }
  const key = fs.readFileSync(apiMasterFile);
  if (key.length !== 32) throw new Error("Повреждён локальный ключ хранилища.");
  return key;
}

function saveCredentials(credentials) {
  writePrivateFile(credFile, protect(JSON.stringify(credentials)));
}

function writePrivateFile(file, contents) {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const tmp = `${file}.${crypto.randomUUID()}.tmp`;
  fs.writeFileSync(tmp, contents, { mode: 0o600 });
  try {
    fs.renameSync(tmp, file);
  } finally {
    fs.rmSync(tmp, { force: true });
  }
}

function loadCredentials() {
  if (!fs.existsSync(credFile)) throw new Error("ChatGPT ещё не подключён. Выполните `npm run login` в папке bot.");
  return JSON.parse(unprotect(fs.readFileSync(credFile, "utf8")));
}

function b64url(buffer) { return Buffer.from(buffer).toString("base64url"); }
async function verifyIdToken(idToken, clientId, nonce) {
  const { payload } = await jwtVerify(idToken, jwks, { issuer, audience: clientId, algorithms: ["RS256"] });
  if (nonce && payload.nonce !== nonce) throw new Error("ID token не прошёл проверку nonce.");
  if (typeof payload.sub !== "string") throw new Error("В проверенном ID token нет subject.");
  return payload;
}

async function postForm(data) {
  const response = await fetch(tokenEndpoint, { method: "POST", headers: { "content-type": "application/x-www-form-urlencoded" }, body: new URLSearchParams(data), signal: AbortSignal.timeout(30_000) });
  const rawBody = await response.text();
  let body = null;
  try { body = JSON.parse(rawBody); } catch {}
  if (!response.ok) {
    const error = new Error(`OpenAI HTTP ${response.status}`);
    error.httpStatus = response.status;
    const providerCode = body?.error?.code || body?.error || body?.code || body?.error_code;
    error.providerCode = typeof providerCode === "string" && /^[A-Za-z0-9_.-]{1,100}$/.test(providerCode) ? providerCode : `HTTP_${response.status}`;
    const requestId = response.headers.get("x-request-id") || response.headers.get("openai-request-id");
    error.requestId = requestId && /^[A-Za-z0-9_.:-]{1,120}$/.test(requestId) ? requestId : "";
    throw error;
  }
  if (!body) { const error = new Error("OpenAI returned invalid JSON"); error.code = "INVALID_JSON"; throw error; }
  return body;
}

async function login(forceNewRegistration = false, telegram = false) {
  if (forceNewRegistration && fs.existsSync(credFile)) throw new Error("Уже есть подключённый ChatGPT-аккаунт. Сначала используйте обычный `npm run login`, чтобы не перезаписать его.");
  if (forceNewRegistration && fs.existsSync(registrationFile)) {
    writePrivateFile(path.join(authDir, `registration-backup-${crypto.randomUUID()}.json`), fs.readFileSync(registrationFile, "utf8"));
  }
  if (!telegram && fs.existsSync(credFile)) console.log("Существующее подключение будет заменено после успешной повторной авторизации.");
  const state = crypto.randomBytes(32).toString("base64url");
  const nonce = crypto.randomBytes(32).toString("base64url");
  const verifier = crypto.randomBytes(48).toString("base64url");
  const challenge = b64url(crypto.createHash("sha256").update(verifier).digest());
  const hostId = stableHostId();
  const existing = !forceNewRegistration && fs.existsSync(credFile) ? loadCredentials() : null;
  const pendingRegistration = !forceNewRegistration && fs.existsSync(registrationFile) ? JSON.parse(fs.readFileSync(registrationFile, "utf8")) : null;
  const clientId = existing?.clientId || pendingRegistration?.clientId || "dynamic_agent_client";
  let callback;
  let consumed = false;
  loginStatus("pending", "browser_authorization");
  const server = http.createServer(async (req, res) => {
    res.setHeader("Cache-Control", "no-store");
    res.setHeader("Referrer-Policy", "no-referrer");
    const url = new URL(req.url, callback);
    if (req.method !== "GET" || url.pathname !== "/auth/callback") { res.writeHead(404).end("Not found"); return; }
    if (consumed || url.searchParams.get("state") !== state) { res.writeHead(400).end("State validation failed"); return; }
    consumed = true;
    if (url.searchParams.get("error")) { res.writeHead(400, { "content-type": "text/html; charset=utf-8" }).end("<h2>Вход не завершён. Закройте вкладку и повторите подключение.</h2>"); process.exitCode = 1; server.close(); return; }
    const code = url.searchParams.get("code");
    const returnedClientId = url.searchParams.get("client_id") || pendingRegistration?.clientId || existing?.clientId;
    if (!code || !returnedClientId || returnedClientId === "dynamic_agent_client") { res.writeHead(400).end("OpenAI не вернул данные для подключения."); process.exitCode = 1; server.close(); return; }
    let stage = "client_validation";
    try {
      if (clientId !== "dynamic_agent_client" && returnedClientId !== clientId) throw new Error("OpenAI вернул другой client_id, чем сохранённая регистрация.");
      fs.mkdirSync(authDir, { recursive: true });
      fs.writeFileSync(registrationFile, JSON.stringify({ clientId: returnedClientId, hostId }, null, 2), { mode: 0o600 });
      stage = "token_exchange";
      const tokens = await postForm({ grant_type: "authorization_code", client_id: returnedClientId, code, code_verifier: verifier, redirect_uri: callback, resource });
      stage = "permission_check";
      const scopes = String(tokens.scope || "").split(/\s+/).filter(Boolean);
      if (!scopes.includes("chatgpt.tokens.use.direct")) throw new Error("ChatGPT-план не разрешён. В браузере нужно согласиться на использование плана.");
      stage = "id_token_validation";
      const identity = await verifyIdToken(tokens.id_token, returnedClientId, nonce);
      if (existing && identity.sub !== existing.subject) throw new Error("Аккаунт изменился. Отключите прежний аккаунт перед сменой.");
      const credentials = { clientId: returnedClientId, hostId, subject: identity.sub, email: identity.email || "", idToken: tokens.id_token, accessToken: tokens.access_token, refreshToken: tokens.refresh_token, expiresAt: Date.now() + Number(tokens.expires_in || 3600) * 1000, scopes };
      stage = "credential_storage";
      saveCredentials(credentials);
      if (telegram) writePrivateFile(providerFile, "chatgpt");
      fs.rmSync(registrationFile, { force: true });
      loginStatus("success", "complete");
      res.writeHead(200, { "content-type": "text/html; charset=utf-8" }).end("<meta charset='utf-8'><h2>ChatGPT подключён ✅</h2><p>Можно закрыть эту вкладку и вернуться в Telegram.</p>");
      if (!telegram) console.log("ChatGPT подключён. Разрешение на использование плана получено.");
    } catch (error) {
      const status = loginStatus("error", stage, error);
      res.writeHead(400, { "content-type": "text/html; charset=utf-8" }).end(`<meta charset='utf-8'><script>history.replaceState(null,'','/auth/callback')</script><h2>Не удалось завершить подключение</h2><p>${callbackErrorText(stage, status)}</p><p>Вернитесь в Mark.</p>`);
      if (!telegram) console.error(JSON.stringify(status));
      process.exitCode = 1;
    } finally { server.close(); }
  });
  await new Promise((resolve, reject) => server.once("error", reject).listen(telegram ? 0 : 1455, "127.0.0.1", resolve));
  callback = `http://127.0.0.1:${server.address().port}/auth/callback`;
  const closed = new Promise((resolve) => server.once("close", resolve));
  const expiry = setTimeout(() => {
    if (consumed) return;
    process.exitCode = 1;
    server.close();
  }, 10 * 60 * 1000);
  const params = new URLSearchParams({ client_id: clientId, ext_agent_host_id: hostId, response_type: "code", redirect_uri: callback, scope: "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct", resource, state, nonce, code_challenge_method: "S256", code_challenge: challenge });
  if (clientId === "dynamic_agent_client") params.set("agent_name_hint", "Mark");
  else if (!telegram && existing?.idToken) params.set("id_token_hint", existing.idToken);
  else if (!telegram && existing?.email) params.set("login_hint", existing.email);
  const authUrl = `${issuer}/api/accounts/authorize?${params}`;
  if (telegram) console.log(JSON.stringify({ url: authUrl }));
  else {
    console.log("Откройте страницу входа OpenAI в браузере. Не копируйте её адрес: он содержит временные параметры OAuth.");
    if (process.platform === "win32") spawnSync("rundll32.exe", ["url.dll,FileProtocolHandler", authUrl], { windowsHide: true, stdio: "ignore" });
    else if (process.platform === "darwin") spawnSync("open", [authUrl], { stdio: "ignore" });
    else spawnSync("xdg-open", [authUrl], { stdio: "ignore" });
  }
  await closed;
  clearTimeout(expiry);
}

async function getAccessToken() {
  const c = loadCredentials();
  if (!c.scopes.includes("chatgpt.tokens.use.direct")) throw new Error("ChatGPT-план не разрешён. Подключите ChatGPT заново.");
  if (c.expiresAt > Date.now() + 60_000) return c;
  const next = await postForm({ grant_type: "refresh_token", client_id: c.clientId, refresh_token: c.refreshToken, resource });
  const scopes = String(next.scope || c.scopes.join(" ")).split(/\s+/).filter(Boolean);
  if (!scopes.includes("chatgpt.tokens.use.direct")) throw new Error("Обновлённая ChatGPT-сессия не разрешает использование плана.");
  const idToken = next.id_token || c.idToken;
  if (next.id_token) {
    const identity = await verifyIdToken(idToken, c.clientId);
    if (identity.sub !== c.subject) throw new Error("Аккаунт ChatGPT изменился; остановлен запрос токена.");
  }
  const updated = { ...c, idToken, accessToken: next.access_token, refreshToken: next.refresh_token || c.refreshToken, expiresAt: Date.now() + Number(next.expires_in || 3600) * 1000, scopes };
  saveCredentials(updated);
  return updated;
}

const chatgptModel = process.env.CHATGPT_MODEL || "gpt-6.1-sol";
const apiModel = process.env.OPENAI_API_MODEL || "gpt-5.4-mini";

async function connectApiKey(apiKey, providerConfig = {}) {
  if (!telegramId || typeof apiKey !== "string" || apiKey.length < 12 || apiKey.length > 500 || /[\s\r\n]/.test(apiKey)) {
    throw new Error("invalid_key");
  }
  if (!providerConfig || !["openai", "routerai", "openrouter", "custom"].includes(providerConfig.provider)
      || typeof providerConfig.base_url !== "string" || typeof providerConfig.model !== "string") throw new Error("invalid_key");
  const endpoint = new URL(providerConfig.base_url);
  if (endpoint.protocol !== "https:" || endpoint.username || endpoint.password || endpoint.search || endpoint.hash) throw new Error("invalid_key");
  const check = await fetch(`${endpoint.href.replace(/\/$/, "")}/chat/completions`, {
    method: "POST",
    headers: { authorization: `Bearer ${apiKey}`, "content-type": "application/json" },
    body: JSON.stringify({ model: providerConfig.model, messages: [{ role: "user", content: "Reply OK" }], stream: false }),
    signal: AbortSignal.timeout(45000), redirect: "error",
  });
  if (!check.ok) { await check.body?.cancel(); throw new Error(`api_http_${check.status}`); }
  const checked = await check.json();
  if (!checked.choices?.[0]?.message?.content) throw new Error("api_unavailable");
  writePrivateFile(apiKeyFile, protect(apiKey));
  writePrivateFile(providerFile, "api");
  writePrivateFile(providerConfigFile, JSON.stringify(providerConfig));
}

async function infer(payload, useApiKey = false) {
  const token = useApiKey
    ? (fs.existsSync(apiKeyFile) ? unprotect(fs.readFileSync(apiKeyFile, "utf8")) : (process.env.OPENAI_API_KEY || ""))
    : (await getAccessToken()).accessToken;
  const input = [];
  for (const item of payload.history || []) input.push({ role: item.role === "assistant" ? "assistant" : "user", content: item.text });
  input.push({ role: "user", content: payload.prompt });
  const response = await fetch("https://api.openai.com/v1/responses", { method: "POST", headers: { authorization: `Bearer ${token}`, "content-type": "application/json" }, body: JSON.stringify({ model: useApiKey ? apiModel : chatgptModel, ...(useApiKey && apiModel.startsWith("gpt-5") ? { reasoning: { effort: "low" } } : {}), instructions: payload.instructions, input, store: false, stream: true }), redirect: "error" });
  if (!response.ok) {
    if (useApiKey) {
      await response.body?.cancel();
      throw new Error(`api_http_${response.status}`);
    }
    const details = await response.text();
    throw new Error(`ChatGPT plan request: ${response.status} ${details.slice(0, 350)}`);
  }
  let buffer = "", text = "", completed = false;
  for await (const chunk of response.body.pipeThrough(new TextDecoderStream())) {
    buffer += chunk;
    const blocks = buffer.replace(/\r\n/g, "\n").split("\n\n"); buffer = blocks.pop() || "";
    for (const block of blocks) {
      const data = block.split("\n").find(line => line.startsWith("data: "))?.slice(6);
      if (!data || data === "[DONE]") continue;
      let event; try { event = JSON.parse(data); } catch { continue; }
      if (event.type === "response.output_text.delta") text += event.delta || "";
      else if (event.type === "response.failed") throw new Error(`ChatGPT response failed: ${event.response?.error?.code || "unknown_error"}`);
      else if (event.type === "response.completed") completed = true;
    }
  }
  if (!completed || !text.trim()) throw new Error("ChatGPT stream ended before response.completed.");
  process.stdout.write(JSON.stringify({ text }));
}

async function generateImageWithApiKey(payload) {
  const apiKey = fs.existsSync(apiKeyFile)
    ? unprotect(fs.readFileSync(apiKeyFile, "utf8"))
    : (process.env.IMAGE_API_KEY || process.env.OPENAI_API_KEY || "");
  if (!telegramId || !apiKey) throw new Error("api_unavailable");
  const response = await fetch("https://api.openai.com/v1/images/generations", {
    method: "POST",
    headers: { authorization: `Bearer ${apiKey}`, "content-type": "application/json" },
    body: JSON.stringify({
      model: process.env.OPENAI_IMAGE_MODEL || "gpt-image-2.5-flare",
      prompt: payload.prompt,
      size: "1024x1024",
      quality: "medium",
      output_format: "jpeg",
      safety_identifier: payload.safetyIdentifier,
    }),
    signal: AbortSignal.timeout(180_000),
    redirect: "error",
  });
  if (!response.ok) {
    await response.body?.cancel();
    throw new Error(`image_http_${response.status}`);
  }
  const result = await response.json();
  const image = result.data?.[0]?.b64_json;
  if (typeof image !== "string" || !/^[A-Za-z0-9+/]+={0,2}$/.test(image)) throw new Error("api_unavailable");
  process.stdout.write(JSON.stringify({ image }));
}

if (command === "read-api-key") {
  if (!telegramId || !fs.existsSync(apiKeyFile)) throw new Error("api_unavailable");
  process.stdout.write(unprotect(fs.readFileSync(apiKeyFile, "utf8")));
}
else if (command === "save-image-key" || command === "read-image-key") {
  if (!telegramId) throw new Error("missing_account");
  const file = path.join(authDir, "speshu.enc");
  if (command === "save-image-key") {
    let input = ""; for await (const chunk of process.stdin) input += chunk;
    writePrivateFile(file, protect(JSON.parse(input).apiKey));
  } else { process.stdout.write(unprotect(fs.readFileSync(file, "utf8"))); }
}
else if (command === "login") await login();
else if (command === "login-new") await login(true);
else if (command === "login-telegram") await login(false, true);
else if (command === "login-telegram-new") await login(true, true);
else if (command === "status") {
  try { const c = loadCredentials(); console.log(JSON.stringify({ connected: Boolean(c.accessToken && c.scopes.includes("chatgpt.tokens.use.direct") && (c.expiresAt > Date.now() + 60_000 || c.refreshToken)), email: c.email })); }
  catch { console.log(JSON.stringify({ connected: false })); }
} else if (["infer", "infer-chatgpt", "infer-api", "connect-api", "image-api"].includes(command)) {
  let input = ""; for await (const chunk of process.stdin) input += chunk;
  try {
    if (command !== "infer" && !telegramId) throw new Error("missing_account");
    const payload = JSON.parse(input);
    if (command === "connect-api") await connectApiKey(payload.apiKey, payload.provider);
    else if (command === "image-api") await generateImageWithApiKey(payload);
    else await infer(payload, command === "infer-api");
  } catch (error) {
    const safeCode = /^(invalid_key|api_http_[0-9]{3}|image_http_[0-9]{3})$/.test(error.message) ? error.message : "api_unavailable";
    process.stderr.write(command === "infer" ? error.message : safeCode);
    process.exitCode = 1;
  }
} else { console.error("Use: node siwc.mjs login | status | infer | connect-api | infer-api"); process.exitCode = 2; }
