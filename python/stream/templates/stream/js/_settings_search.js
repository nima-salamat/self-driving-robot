function paletteNormalize(value){
  const raw=String(value==null?'':value);
  return (typeof raw.normalize==='function'?raw.normalize('NFKC'):raw).toLocaleLowerCase();
}
function palettePanelTrail(detail){
  const parts=[];let current=detail;
  while(current&&current.matches&&current.matches('details.dock-panel')){
    const summary=current.querySelector(':scope > summary');
    const name=summary?summary.textContent.replace(/\s+/g,' ').trim():'Panel';
    if(name)parts.push(name);
    current=current.parentElement?current.parentElement.closest('details.dock-panel'):null;
  }
  return parts.reverse().join(' › ')||'Settings';
}
function settingSearchEntries(){
  const entries=[],seen=new Set();
  function add(label,panelTitle,detail,target,focusTarget,modalId,kind,keywords,focusSelector){
    const name=String(label||'').replace(/\s+/g,' ').trim();
    if(name.length<2)return;
    const node=target||detail||focusTarget;if(!node)return;
    if(node.closest&&node.closest('#stream_settings_center'))return;
    const identity=(panelTitle+'|'+name+'|'+(modalId||'')+'|'+(node.id||node.tagName||'item')).toLocaleLowerCase();
    if(seen.has(identity))return;seen.add(identity);
    const extra=[node.id,node.title,node.dataset&&node.dataset.settingsSearchTerms,node.getAttribute&&node.getAttribute('aria-label'),focusTarget&&focusTarget.id,focusTarget&&focusTarget.placeholder,focusTarget&&focusTarget.name,focusTarget&&focusTarget.dataset&&focusTarget.dataset.settingsSearchTerms].filter(Boolean).join(' ');
    entries.push({label:name,panelTitle:panelTitle,detail:detail,target:node,focusTarget:focusTarget||node,modalId:modalId||null,kind:kind||'SETTING',
      searchable:paletteNormalize(name+' '+panelTitle+' '+extra+' '+(kind||'setting')+' '+(keywords||'')),focusSelector:focusSelector||null});
  }
  document.querySelectorAll('.right-panel details.dock-panel').forEach(function(detail){
    const summary=detail.querySelector(':scope > summary');
    const panelTitle=palettePanelTrail(detail);
    if(summary)add('Open panel: '+summary.textContent,panelTitle,detail,summary,summary,null,'PANEL');
    detail.querySelectorAll('.dock-content label,.dock-content .section-title,.dock-content h3,.dock-content button,.dock-content .small-muted,.dock-content .settings-note').forEach(function(node){
      if(node.closest('details.dock-panel')!==detail)return;
      let focus=node.control||null;
      if(node.tagName==='LABEL'){
        if(!focus&&node.htmlFor)focus=document.getElementById(node.htmlFor);
        if(!focus)focus=node.querySelector('input,select,textarea,button');
      }
      const kind=node.matches('button')?'ACTION':node.matches('label')?'SETTING':'SECTION';
      add(node.textContent,panelTitle,detail,node,focus||node,null,kind);
    });
    detail.querySelectorAll('.dock-content input,.dock-content select,.dock-content textarea').forEach(function(control){
      if(control.closest('details.dock-panel')!==detail)return;
      const labels=control.labels?Array.from(control.labels):[];
      const label=labels.map(function(x){return x.textContent;}).join(' ').trim()||control.getAttribute('aria-label')||control.title||control.placeholder||control.name||control.id;
      if(!label||labels.length)return;
      add(label,panelTitle,detail,control,control,null,'SETTING');
    });
    detail.querySelectorAll('.dock-content select').forEach(function(control){
      if(control.closest('details.dock-panel')!==detail)return;
      Array.from(control.options||[]).forEach(function(option){
        if(!option.textContent.trim())return;
        const label=(control.labels&&control.labels.length?Array.from(control.labels).map(function(x){return x.textContent;}).join(' '):control.getAttribute('aria-label')||control.id)+' · '+option.textContent.trim();
        add(label,panelTitle,detail,control,control,null,'OPTION');
      });
    });
  });
  const dialogs=[{id:'roi_settings_dialog',title:'Editor Settings'},{id:'ext_maneuver_settings_dialog',title:'Maneuvers'}];
  dialogs.forEach(function(spec){
    const dialog=$(spec.id);if(!dialog)return;
    const heading=dialog.querySelector('[role="dialog"] h2');
    const title=heading?heading.textContent.replace(/\s+/g,' ').trim():spec.title;
    if(spec.id==='ext_maneuver_settings_dialog'&&heading){
      add('Open Maneuver Sequence Editor','Maneuvers',null,heading,heading,spec.id,'DIALOG','maneuver maneuvers manuver manuever manoeuvre manoeuvres hardcode obstacle avoidance route crosswalk arduino sequence');
      const builder=dialog.querySelector('#crosswalk_chain_builder');
      [
        {label:'Route direction · Forward / Reverse',field:'direction',terms:'direction forward reverse left right route turn'},
        {label:'Route step distance · Metres',field:'distance',terms:'distance metres meter encoder pulses travel length'},
        {label:'Route step speed · PWM',field:'speed',terms:'speed pwm motor throttle power hardcode'},
        {label:'Route step steering · Servo angle',field:'servo',terms:'servo angle steering turn degrees'},
      ].forEach(function(item){
        if(!builder)return;
        add(item.label,'Maneuvers · Route builder',null,builder,builder,spec.id,'SETTING',item.terms,'[data-chain-field="'+item.field+'"]');
      });
    }
    dialog.querySelectorAll('.settings-section h3,.settings-section label,.settings-section button,.settings-section .settings-note,.settings-section .small-muted,.settings-footer button').forEach(function(node){
      let focus=node.control||null;
      if(node.tagName==='LABEL'){
        if(!focus&&node.htmlFor)focus=document.getElementById(node.htmlFor);
        if(!focus)focus=node.querySelector('input,select,textarea,button');
      }
      const kind=node.matches('button')?'ACTION':node.matches('label')?'SETTING':node.matches('h3')?'SECTION':'HELP';
      add(node.textContent,title,null,node,focus||node,spec.id,kind);
    });
    dialog.querySelectorAll('.settings-section input,.settings-section select,.settings-section textarea').forEach(function(control){
      const labels=control.labels?Array.from(control.labels):[];
      const label=labels.map(function(x){return x.textContent;}).join(' ').trim()||control.getAttribute('aria-label')||control.title||control.placeholder||control.name||control.id;
      if(!label||labels.length)return;
      add(label,title,null,control,control,spec.id,'SETTING');
    });
    dialog.querySelectorAll('.settings-section select').forEach(function(control){
      Array.from(control.options||[]).forEach(function(option){
        if(!option.textContent.trim())return;
        const label=(control.labels&&control.labels.length?Array.from(control.labels).map(function(x){return x.textContent;}).join(' '):control.getAttribute('aria-label')||control.id)+' · '+option.textContent.trim();
        add(label,title,null,control,control,spec.id,'OPTION');
      });
    });
  });
  return entries;
}
async function navigateToPaletteSetting(entry){
  closeCommandPalette();
  try{
    if(entry.modalId){
      const modal=$(entry.modalId);
      if(!modal||!modal.classList.contains('is-open')){
        if(entry.modalId==='roi_settings_dialog'){
          const opener=$('roi_settings_open');if(opener)opener.click();
        }else if(entry.modalId==='ext_maneuver_settings_dialog'){
          await openManeuverConfigDialog();
        }else if(entry.modalId==='ext_pid_settings_dialog'){
          await openPidConfigDialog();
        }
      }
      const opened=$(entry.modalId);
      if(!opened||!opened.classList.contains('is-open'))throw new Error('The selected settings dialog did not open.');
    }else if(typeof window.ensureStreamDockVisible==='function'){
      window.ensureStreamDockVisible();
    }
    if(entry.detail){
      const ancestors=[];let detail=entry.detail;
      while(detail&&detail.matches&&detail.matches('details.dock-panel')){
        ancestors.push(detail);
        detail=detail.parentElement?detail.parentElement.closest('details.dock-panel'):null;
      }
      ancestors.reverse().forEach(function(panel){panel.open=true;});
    }
    await new Promise(function(resolve){window.requestAnimationFrame(function(){window.requestAnimationFrame(resolve);});});
    const openedDialog=entry.modalId?$(entry.modalId):null;
    const resolvedTarget=entry.focusSelector&&openedDialog?openedDialog.querySelector(entry.focusSelector):null;
    const target=resolvedTarget||entry.target;
    if(!target||!target.isConnected)return;
    target.scrollIntoView({behavior:'smooth',block:'center',inline:'nearest'});
    const focus=resolvedTarget||entry.focusTarget;
    if(focus&&typeof focus.focus==='function'&&!focus.disabled){
      try{focus.focus({preventScroll:true});}catch(_){focus.focus();}
    }
    if(target.__paletteHighlightTimer)clearTimeout(target.__paletteHighlightTimer);
    target.classList.remove('palette-setting-highlight');
    void target.offsetWidth;
    target.classList.add('palette-setting-highlight');
    target.__paletteHighlightTimer=setTimeout(function(){
      target.classList.remove('palette-setting-highlight');
      target.__paletteHighlightTimer=null;
    },2100);
  }catch(error){
    showToast('Could not open setting: '+(error&&error.message?error.message:'unknown error'));
  }
}
