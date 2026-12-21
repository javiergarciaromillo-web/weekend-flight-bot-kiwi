const root = 'https://api.github.com/repos/javiergarciaromillo-web/weekend-flight-bot-kiwi/actions/workflows/';
export function slot(timestamp) {
  const local = new Intl.DateTimeFormat('sv-SE', {
    timeZone:'Europe/Madrid',hourCycle:'h23',hour:'2-digit',minute:'2-digit'
  }).format(new Date(timestamp));
  return ['13:00','15:00'].includes(local);
}
export async function dispatch(token, send = fetch) {
  if (!token) throw new Error('Missing GitHub credential');
  const response = await send(root+'daily_report.yml/dispatches', {
    method:'POST', redirect:'error',
    headers:{Authorization:'Bearer '+token,'User-Agent':'kairos-clock',Accept:'application/vnd.github+json','Content-Type':'application/json'},
    body:JSON.stringify({ref:'main',inputs:{force:false}})
  });
  if (!response.ok) throw new Error('GitHub dispatch failed: '+response.status);
}
export default {
  async scheduled(event,env) {
    if (slot(event.scheduledTime)) await dispatch(env.GITHUB_DISPATCH_TOKEN);
  }
};
