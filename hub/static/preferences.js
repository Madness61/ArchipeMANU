(() => {
  const boot=JSON.parse(document.getElementById('ui-configuration').textContent);
  const messages=boot.messages||{},locale=boot.language==='en'?'en-GB':'de-DE';
  const patterns=(boot.patterns||[]).map(row=>({...row,regex:new RegExp(row.pattern,'s')}));
  const t=(message,values={})=>{
    const raw=String(message),key=raw.replace(/\s+/g,' ').trim(),fields={};let found=Object.hasOwn(messages,key),text=found?messages[key]:raw;
    if(!found){for(const row of patterns){const match=raw.trim().match(row.regex);if(match){found=true;text=row.text;row.fields.forEach((field,i)=>fields[field]=match[i+1]);break;}}}
    if(found)text=(raw.match(/^\s*/)?.[0]||'')+text+(raw.match(/\s*$/)?.[0]||'');
    Object.assign(fields,values);return text.replace(/\{(\w+)\}/g,(token,key)=>Object.hasOwn(fields,key)?String(fields[key]):token);
  };
  window.HUB_I18N={t,locale,language:boot.language};
  const slotColors = new Map(Object.entries(boot.playerColors || {}));
  window.HUB_UI={playerColor:name=>slotColors.get(name)||'var(--text)'};
  window.HUB_UI.setPlayerColors = values => {
    const next = new Map(values.filter(p => p.color).map(p => [p.slot, p.color]));
    const changed = JSON.stringify([...slotColors]) !== JSON.stringify([...next]);
    if (!changed) return;
    slotColors.clear(); next.forEach((color, name) => slotColors.set(name, color));
    document.querySelectorAll('[data-player-name]').forEach(node => node.style.setProperty('--player', window.HUB_UI.playerColor(node.dataset.playerName)));
    document.dispatchEvent(new Event('hub:player-colors'));
  };
  window.HUB_UI.consoleStates={connecting:t('Verbindung wird aufgebaut'),authenticating:t('Slot wird angemeldet'),connected:t('Mit Archipelago verbunden'),reconnecting:t('Verbindung wird wiederhergestellt'),temporarily_unavailable:t('Vorübergehend nicht erreichbar'),action_required:t('Erneutes Verbinden erforderlich'),disconnected:t('Nicht verbunden'),not_started:t('Aufzeichnung nicht gestartet'),error:t('Verbindung fehlgeschlagen')};
  window.HUB_UI.consoleLabel=state=>window.HUB_UI.consoleStates[state]||t('Unbekannt');
  window.HUB_UI.roomStartLabel=status=>({
    checking:t('Archipelago-Server wird geprüft …'),starting:t('Archipelago-Server wird gestartet …'),
    reachable:t('Archipelago-Server erreichbar'),error:t('Serverstart fehlgeschlagen')
  })[status?.state]||'';
  function updateBrowserColor() {
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta && document.body) meta.content = getComputedStyle(document.body).backgroundColor;
  }
  document.addEventListener('DOMContentLoaded', updateBrowserColor);
  matchMedia('(prefers-color-scheme: dark)').addEventListener('change', updateBrowserColor);
  const theme=mode=>{
    document.documentElement.dataset.theme=mode;
    updateBrowserColor();
    window.dispatchEvent(new CustomEvent('hub:theme-change'));
  };
  document.addEventListener('DOMContentLoaded',()=>document.querySelectorAll('time[data-local-date]').forEach(node=>{const date=new Date(node.dateTime);if(!Number.isNaN(date.getTime()))node.textContent=date.toLocaleString(locale,{day:'2-digit',month:'2-digit',year:'numeric',hour:'2-digit',minute:'2-digit'});}));
  document.addEventListener('change',async event=>{
    const control=event.target.closest('[data-preference]');if(!control)return;
    const form=control.closest('form'),status=form.querySelector('[role=status]');
    if(control.dataset.preference==='theme')theme(control.value);
    control.disabled=true;
    try{
      const body=new URLSearchParams();body.set('language',form.elements.language.value);body.set('theme',form.elements.theme.value);
      const response=await fetch(boot.endpoint,{method:'POST',headers:{'X-CSRF-Token':boot.csrf,'Accept':'application/json'},body,cache:'no-store'});
      const data=await response.json();if(!response.ok)throw new Error(data.error||t('Speichern fehlgeschlagen.'));
      if(status)status.textContent=t('Gespeichert.');
      boot.theme=data.theme;
      document.querySelectorAll('[data-preference]').forEach(node=>{node.value=data[node.dataset.preference];});
      if(data.language!==boot.language)location.reload();
    }catch(error){if(control.dataset.preference==='theme'){theme(boot.theme);control.value=boot.theme;}if(status)status.textContent=error.message;}
    finally{control.disabled=false;}
  });
})();
