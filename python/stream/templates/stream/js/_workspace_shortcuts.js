function isPaletteCommandActive(name){
  if(name==='view-lock')return typeof window.isWorkspaceViewLocked==='function'&&window.isWorkspaceViewLocked();
  if(name==='select')return editorTool==='select';
  if(name==='pan')return editorTool==='pan';
  if(name==='annotate')return editorTool==='annotate';
  if(name==='ruler')return editorTool==='ruler';
  if(name==='grid')return !!($('ext_grid')&&$('ext_grid').checked);
  if(name==='crosshair')return !!($('ext_crosshair')&&$('ext_crosshair').checked);
  if(name==='overlays')return !!($('ext_overlays')&&$('ext_overlays').checked);
  if(name==='profile')return !!($('ext_editor_panel')&&$('ext_editor_panel').open&&document.activeElement===$('ext_profile_name'));
  if(name==='preset')return !!($('ext_config_panel')&&$('ext_config_panel').open&&document.activeElement===$('ext_preset_name'));
  return false;
}
function isEditableKeyboardTarget(target){
  return !!(target&&(
    target.isContentEditable||
    ['INPUT','TEXTAREA','SELECT'].includes(target.tagName)||
    target.closest&&target.closest('[contenteditable="true"]')
  ));
}
function toggleSettingsPanels(){
  const button=$('toggle_dock_btn');
  if(button)button.click();
}
function focusPanelNavigation(){
  const container=document.querySelector('.container');
  if(typeof window.ensureStreamDockVisible==='function')window.ensureStreamDockVisible();
  else if(container&&(container.classList.contains('dock-hidden')||(window.matchMedia('(max-width: 1020px)').matches&&!container.classList.contains('show-dock'))))toggleSettingsPanels();
  window.requestAnimationFrame(function(){
    const first=document.querySelector('.right-panel details.dock-panel > summary');
    if(first)first.focus();
    else showToast('Settings panel navigation is unavailable.');
  });
}
function adjustSettingsPanelWidth(direction){
  if(window.innerWidth<1021)return;
  const container=document.querySelector('.container');
  const panel=document.querySelector('.right-panel');
  if(!container||!panel||container.classList.contains('dock-hidden'))return;
  const current=parseFloat(getComputedStyle(container).getPropertyValue('--right-pane-width'))||panel.getBoundingClientRect().width||315;
  const minimum=250,maximum=Math.max(minimum,Math.min(700,window.innerWidth-360));
  const width=Math.round(Math.max(minimum,Math.min(maximum,current+(direction>0?24:-24))));
  container.style.setProperty('--right-pane-width',width+'px');
  const handle=$('panel_resize_handle');
  if(handle){
    handle.setAttribute('aria-valuenow',String(width));
    handle.setAttribute('aria-valuetext',width+' pixels wide');
  }
  if(typeof scheduleWorkspaceSave==='function')scheduleWorkspaceSave();
}
function consoleResizeLimits(){
  const mobile=window.matchMedia('(max-width: 720px)').matches;
  const landscape=window.matchMedia('(orientation: landscape) and (max-height: 820px)').matches;
  const shortLandscape=window.matchMedia('(orientation: landscape) and (max-height: 620px)').matches;
  const minimum=shortLandscape?72:(landscape?84:(mobile?84:96));
  const viewportHeight=Math.max(1,window.innerHeight||document.documentElement.clientHeight||1);
  const reservedHeight=(landscape||mobile)?80:120;
  const workspaceMain=dock.parentElement;
  const verticalToolbar=window.matchMedia('(orientation: landscape) and (hover: none) and (max-height: 1100px), (orientation: landscape) and (max-width: 1366px) and (min-height: 681px) and (max-height: 820px) and (hover: hover)').matches
    && !window.matchMedia('(min-width: 721px) and (max-height: 680px) and (hover: hover)').matches;
  const bottomGap=parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--landscape-console-height'))||(shortLandscape?34:38);
  const workspaceLimit=verticalToolbar&&workspaceMain?workspaceMain.clientHeight-40-bottomGap-8:Number.POSITIVE_INFINITY;
  const maximum=Math.max(minimum,Math.min(viewportHeight*(2/3),viewportHeight-reservedHeight,workspaceLimit));
  return {minimum:minimum,maximum:maximum};
}
function changeConsoleHeight(direction){
  const dock=$('bottom_console'),toggle=$('console_toggle_btn'),handle=$('console_resize_handle');
  if(!dock||!toggle)return;
  const bounds=consoleResizeLimits(),isOpen=dock.classList.contains('console-open');
  let current=parseFloat(dock.style.getPropertyValue('--console-resize-height'));
  if(!Number.isFinite(current))current=isOpen?(dock.getBoundingClientRect().height||178):178;
  if(direction>0){
    if(!isOpen){
      const height=Math.max(bounds.minimum,Math.min(bounds.maximum,178));
      dock.style.setProperty('--console-resize-height',height+'px');
      toggle.click();
      if(handle){handle.setAttribute('aria-valuenow',String(height));handle.setAttribute('aria-valuetext',height+' pixels tall');}
    }else{
      const height=Math.max(bounds.minimum,Math.min(bounds.maximum,current+24));
      dock.style.setProperty('--console-resize-height',height+'px');
      if(handle){handle.setAttribute('aria-valuenow',String(height));handle.setAttribute('aria-valuetext',height+' pixels tall');}
    }
  }else if(isOpen){
    if(current<=bounds.minimum+24){
      toggle.click();
      if(handle)handle.setAttribute('aria-valuetext','Closed. Drag upward to open and downward to close.');
    }else{
      const height=Math.max(bounds.minimum,current-24);
      dock.style.setProperty('--console-resize-height',height+'px');
      if(handle){handle.setAttribute('aria-valuenow',String(height));handle.setAttribute('aria-valuetext',height+' pixels tall');}
    }
  }
  if(typeof scheduleWorkspaceSave==='function')scheduleWorkspaceSave();
}
function openTopMenu(menuId){
  const menu=document.querySelector('.app-menubar .menu-group[data-menu-id="'+menuId+'"]');
  if(!menu)return;
  document.querySelectorAll('.app-menubar .menu-group').forEach(function(item){item.open=item===menu;});
  window.requestAnimationFrame(function(){
    const dropdown=menu.__streamMenuDropdown||menu.querySelector(':scope > .menu-dropdown');
    const first=dropdown&&dropdown.querySelector('button:not(:disabled)');
    const summary=menu.querySelector(':scope > summary');
    if(first)first.focus();else if(summary)summary.focus();
  });
}
function installWorkspaceKeyboardShortcuts(){
  const menuKeyMap={KeyF:'file',KeyE:'edit',KeyV:'view',KeyT:'tools',KeyH:'help'};
  function isAltGraph(event){return !!(event.getModifierState&&event.getModifierState('AltGraph'));}
  function syncMnemonicHints(event){
    const bar=document.querySelector('.app-menubar');
    if(bar)bar.classList.toggle('shortcuts-visible',!!(event&&event.ctrlKey&&event.altKey&&!event.metaKey&&!isAltGraph(event)));
  }
  document.addEventListener('keydown',function(event){
    syncMnemonicHints(event);
    const target=event.target;
    const menuItem=target&&target.closest?target.closest('.menu-dropdown button'):null;
    if(menuItem&&menuItem.closest('.menu-group[open]')){
      const menu=menuItem.closest('.menu-group[open]');
      const items=Array.from(menu.querySelectorAll('.menu-dropdown button:not(:disabled)'));
      const index=items.indexOf(menuItem);
      if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){
        event.preventDefault();
        let next=index;
        if(event.key==='ArrowDown')next=(index+1)%items.length;
        else if(event.key==='ArrowUp')next=(index-1+items.length)%items.length;
        else if(event.key==='Home')next=0;
        else next=items.length-1;
        if(items[next])items[next].focus();
        return;
      }
      if(event.key==='Escape'){
        event.preventDefault();event.stopPropagation();
        const owner=menu.classList.contains('stream-menu-portal')
          ?document.querySelector('.app-menubar .menu-group[data-menu-id="'+menu.dataset.menuId+'"]')
          :menu;
        if(owner)owner.open=false;
        const summary=owner&&owner.querySelector(':scope > summary');
        if(summary)summary.focus();
        return;
      }
    }
    if(target&&target.matches&&target.matches('.right-panel .dock-panel > summary')){
      const summaries=Array.from(document.querySelectorAll('.right-panel .dock-panel > summary'));
      const index=summaries.indexOf(target);
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){
        event.preventDefault();
        const delta=event.key==='ArrowDown'?1:-1;
        const next=(index+delta+summaries.length)%summaries.length;
        if(summaries[next])summaries[next].focus();
        return;
      }
      if(event.key==='Home'||event.key==='End'){
        event.preventDefault();
        const next=event.key==='Home'?summaries[0]:summaries[summaries.length-1];
        if(next)next.focus();
        return;
      }
      // Space and Enter keep native <summary> toggle behaviour.
    }
    const palette=$('ext_command_palette');
    if(palette&&palette.style.display==='flex')return;
    if(!(event.ctrlKey&&event.altKey&&!event.metaKey)||isAltGraph(event))return;
    const menuId=menuKeyMap[event.code];
    if(event.repeat&&(menuId||['KeyP','KeyC','KeyR'].includes(event.code)))return;
    if(menuId){
      if(isEditableKeyboardTarget(target))return;
      event.preventDefault();event.stopPropagation();
      openTopMenu(menuId);
      return;
    }
    if(isEditableKeyboardTarget(target))return;
    switch(event.code){
      case 'KeyP':
        event.preventDefault();event.stopPropagation();
        if(event.shiftKey)focusPanelNavigation();
        else toggleSettingsPanels();
        return;
      case 'KeyC':
        event.preventDefault();event.stopPropagation();
        if($('console_toggle_btn'))$('console_toggle_btn').click();
        return;
      case 'KeyW':
        event.preventDefault();event.stopPropagation();changeConsoleHeight(1);return;
      case 'KeyS':
        event.preventDefault();event.stopPropagation();changeConsoleHeight(-1);return;
      case 'KeyA':
        event.preventDefault();event.stopPropagation();adjustSettingsPanelWidth(1);return;
      case 'KeyD':
        event.preventDefault();event.stopPropagation();adjustSettingsPanelWidth(-1);return;
      case 'KeyR':
        event.preventDefault();event.stopPropagation();
        if($('refresh_vals'))$('refresh_vals').click();
        else showToast('Configuration refresh control is unavailable.');
        return;
    }
  },true);
  document.addEventListener('keyup',syncMnemonicHints,true);
  window.addEventListener('blur',function(){
    const bar=document.querySelector('.app-menubar');if(bar)bar.classList.remove('shortcuts-visible');
  });
  document.addEventListener('visibilitychange',function(){
    if(document.hidden){const bar=document.querySelector('.app-menubar');if(bar)bar.classList.remove('shortcuts-visible');}
  });
}



(function initializeResponsiveEditorToolbar(){
  const toolbar=document.getElementById('editor_toolbar_overflow');
  if(!toolbar)return;
  const compact=window.matchMedia('(max-width: 1180px), (orientation: landscape) and (hover: none) and (max-height: 1100px), (orientation: landscape) and (max-width: 1366px) and (min-height: 681px) and (max-height: 820px) and (hover: hover)');
  function sync(){
    toolbar.open=!compact.matches;
  }
  sync();
  if(typeof compact.addEventListener==='function')compact.addEventListener('change',sync);
  else if(typeof compact.addListener==='function')compact.addListener(sync);
})();

(function initializeApplicationFullscreen(){
  const button=document.getElementById('ext_toggle_fullscreen');
  if(!button)return;
  const root=document.documentElement;
  function active(){
    return document.fullscreenElement===root||document.webkitFullscreenElement===root;
  }
  function sync(){
    const enabled=active();
    button.classList.toggle('is-fullscreen',enabled);
    button.setAttribute('aria-pressed',String(enabled));
    button.setAttribute('aria-label',enabled?'Exit application fullscreen':'Enter application fullscreen');
    button.title=enabled?'Exit application fullscreen':'Enter application fullscreen';
  }
  button.addEventListener('click',async function(){
    try{
      if(active()){
        if(document.exitFullscreen)await document.exitFullscreen();
        else if(document.webkitExitFullscreen)document.webkitExitFullscreen();
        return;
      }
      if(root.requestFullscreen)await root.requestFullscreen({navigationUI:'hide'});
      else if(root.webkitRequestFullscreen)root.webkitRequestFullscreen();
      else if(typeof showToast==='function')showToast('Application fullscreen is not supported by this browser.');
    }catch(error){
      if(typeof showToast==='function')showToast('Could not change application fullscreen: '+(error&&error.message?error.message:'request denied'));
    }
    sync();
  });
  document.addEventListener('fullscreenchange',sync);
  document.addEventListener('webkitfullscreenchange',sync);
  sync();
})();



/* Run-level status tooltip portal:
   render under <body> so .card overflow and the settings drawer z-index
   cannot clip or cover the full robot-motion status. */
(function installRunLevelStatusPortal(){
  const anchor=document.getElementById('ext_safety_tooltip');
  if(!anchor||!document.body)return;
  const popup=document.createElement('div');
  popup.id='ext_safety_status_popup';
  popup.className='safety-status-portal';
  popup.setAttribute('role','tooltip');
  popup.hidden=true;
  document.body.appendChild(popup);
  anchor.setAttribute('aria-describedby',popup.id);

  let visible=false;
  let frame=0;
  function syncText(){
    const message=(anchor.getAttribute('data-full-status')||anchor.getAttribute('title')||anchor.textContent||'').trim();
    popup.textContent=message;
    if(visible)queuePosition();
  }
  function positionPopup(){
    frame=0;
    if(!visible||popup.hidden)return;
    const rect=anchor.getBoundingClientRect();
    if(!rect.width||!rect.height)return;
    const gap=8;
    const margin=10;
    const popupRect=popup.getBoundingClientRect();
    const maxLeft=Math.max(margin,window.innerWidth-popupRect.width-margin);
    const left=Math.max(margin,Math.min(rect.left,maxLeft));
    let top=rect.bottom+gap;
    if(top+popupRect.height>window.innerHeight-margin)top=rect.top-popupRect.height-gap;
    const maxTop=Math.max(margin,window.innerHeight-popupRect.height-margin);
    top=Math.max(margin,Math.min(top,maxTop));
    popup.style.left=Math.round(left)+'px';
    popup.style.top=Math.round(top)+'px';
  }
  function queuePosition(){
    if(frame)return;
    frame=window.requestAnimationFrame(positionPopup);
  }
  function show(){
    syncText();
    visible=true;
    popup.hidden=false;
    popup.classList.add('is-visible');
    queuePosition();
  }
  function hideWhenInactive(){
    if(anchor.matches(':hover')||document.activeElement===anchor)return;
    visible=false;
    popup.classList.remove('is-visible');
    popup.hidden=true;
  }

  anchor.addEventListener('mouseenter',show);
  anchor.addEventListener('mouseleave',hideWhenInactive);
  anchor.addEventListener('focus',show);
  anchor.addEventListener('blur',hideWhenInactive);
  window.addEventListener('resize',queuePosition,{passive:true});
  document.addEventListener('scroll',queuePosition,true);
  if(window.visualViewport){
    window.visualViewport.addEventListener('resize',queuePosition,{passive:true});
    window.visualViewport.addEventListener('scroll',queuePosition,{passive:true});
  }
  if(typeof MutationObserver!=='undefined'){
    const observer=new MutationObserver(syncText);
    observer.observe(anchor,{attributes:true,attributeFilter:['data-full-status','title'],childList:true,subtree:true,characterData:true});
  }
  syncText();
})();
