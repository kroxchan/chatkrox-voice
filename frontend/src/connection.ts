export type Connection = { backend: 'local' | 'remote' | 'ws'; backendUrl: string; accessKey: string };

export function backendBase(config: Connection): string {
  if (config.backend === 'local') return 'http://127.0.0.1:18787';
  const url = new URL(config.backendUrl.trim());
  if (url.protocol !== 'https:' || url.username || url.password || url.search || url.hash || (url.pathname !== '/' && url.pathname !== '')) {
    throw new Error('remote_backend_invalid');
  }
  return url.origin;
}

export function backendHeaders(config: Connection): Record<string,string> {
  return { 'Content-Type':'application/json', ...(config.backend !== 'local' ? { Authorization:`Bearer ${config.accessKey}` } : {}) };
}

export function validateConnection(config: Connection): string {
  if (config.backend === 'local') return '';
  try { backendBase(config); } catch { return '远程后端须填写 HTTPS 域名，不含路径、账号或查询参数。'; }
  if (config.accessKey.length < 32 || config.accessKey.length > 256 || /\s/.test(config.accessKey)) return '请输入完整的后端访问口令，至少 32 位。';
  return '';
}
