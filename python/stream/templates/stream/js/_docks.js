function initializeResize(){
  const container=document.querySelector('.container'),panel=document.querySelector('.right-panel'),handle=$('panel_resize_handle');
  if(!container||!panel||!handle)return;
  let active=false,startX=0,startWidth=315;
  function limits(){
    const minimum=250;
    const maximum=Math.max(minimum,Math.min(700,window.innerWidth-360));
    return {minimum:minimum,maximum:maximum};
  }
  function announceWidth(width){
    const bounds=limits();
    handle.setAttribute('aria-valuemin',String(bounds.minimum));
    handle.setAttribute('aria-valuemax',String(bounds.maximum));
    handle.setAttribute('aria-valuenow',String(Math.round(width)));
    handle.setAttribute('aria-valuetext',Math.round(width)+' pixels wide');
  }
  function setWidth(requested){
    const bounds=limits();
    const width=Math.round(Math.min(bounds.maximum,Math.max(bounds.minimum,Number(requested)||315)));
    container.style.setProperty('--right-pane-width',width+'px');
    announceWidth(width);
  }
  function finishResize(){
    if(!active)return;
    active=false;
    container.classList.remove('panel-resizing');
    scheduleWorkspaceSave();
  }
  handle.addEventListener('pointerdown',function(event){
    if(window.innerWidth<1021||(event.button!==0&&event.pointerType!=='touch'))return;
    active=true;
    startX=event.clientX;
    startWidth=parseFloat(getComputedStyle(container).getPropertyValue('--right-pane-width'))||panel.getBoundingClientRect().width;
    container.classList.add('panel-resizing');
    handle.setPointerCapture(event.pointerId);
    event.preventDefault();
  });
  handle.addEventListener('pointermove',function(event){
    if(!active)return;
    setWidth(startWidth-(event.clientX-startX));
  });
  handle.addEventListener('pointerup',finishResize);
  handle.addEventListener('pointercancel',finishResize);
  handle.addEventListener('keydown',function(event){
    if(window.innerWidth<1021)return;
    const bounds=limits();
    const current=parseFloat(getComputedStyle(container).getPropertyValue('--right-pane-width'))||panel.getBoundingClientRect().width;
    if(event.key==='ArrowLeft'){event.preventDefault();setWidth(current+24);scheduleWorkspaceSave();}
    else if(event.key==='ArrowRight'){event.preventDefault();setWidth(current-24);scheduleWorkspaceSave();}
    else if(event.key==='Home'){event.preventDefault();setWidth(bounds.minimum);scheduleWorkspaceSave();}
    else if(event.key==='End'){event.preventDefault();setWidth(bounds.maximum);scheduleWorkspaceSave();}
  });
  window.addEventListener('resize',function(){
    if(window.innerWidth<1021)return;
    const saved=parseFloat(getComputedStyle(container).getPropertyValue('--right-pane-width'));
    if(Number.isFinite(saved))setWidth(saved);
    else announceWidth(panel.getBoundingClientRect().width);
  });
  announceWidth(parseFloat(getComputedStyle(container).getPropertyValue('--right-pane-width'))||panel.getBoundingClientRect().width);
}
function initializeConsoleResize(){
  const consoleDock=$('bottom_console'),handle=$('console_resize_handle'),toggle=$('console_toggle_btn');
  if(!consoleDock||!handle||!toggle)return;
  let active=false,startY=0,startHeight=178,lastExpandedHeight=178;
  function limits(){
    const mobile=window.matchMedia('(max-width: 720px)').matches;
    const landscape=window.matchMedia('(orientation: landscape) and (max-height: 820px)').matches;
    const shortLandscape=window.matchMedia('(orientation: landscape) and (max-height: 620px)').matches;
    const minimum=shortLandscape?72:(landscape?84:(mobile?84:96));
    const viewportHeight=Math.max(1,window.innerHeight||document.documentElement.clientHeight||1);
    const reservedHeight=(landscape||mobile)?80:120;
    /* Let the console use roughly two thirds of the available viewport.
       Keep the small-screen reserve for the workspace controls/status area. */
    const verticalToolbar=landscapeToolbarLayout.matches&&!compactHorizontalToolbar.matches;
    const rootStyle=getComputedStyle(document.documentElement);
    const bottomGap=parseFloat(rootStyle.getPropertyValue('--landscape-console-height'))||(shortLandscape?34:38);
    const workspaceLimit=verticalToolbar&&workspaceMain
      ?workspaceMain.clientHeight-40-bottomGap-8
      :Number.POSITIVE_INFINITY;
    const maximum=Math.max(minimum,Math.min(viewportHeight*(2/3),viewportHeight-reservedHeight,workspaceLimit));
    return {minimum:minimum,maximum:maximum,mobile:mobile,landscape:landscape,shortLandscape:shortLandscape};
  }
  function closedHeight(bounds){return bounds.shortLandscape?34:(bounds.landscape?38:(bounds.mobile?56:52));}
  function isOpen(){return consoleDock.classList.contains('console-open');}
  const workspaceMain=consoleDock.parentElement;
  const quickToolbar=workspaceMain&&workspaceMain.querySelector(':scope > .left-toolbar');
  const landscapeToolbarLayout=window.matchMedia('(orientation: landscape) and (hover: none) and (max-height: 1100px), (orientation: landscape) and (max-width: 1366px) and (min-height: 681px) and (max-height: 820px) and (hover: hover)');
  const compactHorizontalToolbar=window.matchMedia('(min-width: 721px) and (max-height: 680px) and (hover: hover)');
  function syncQuickToolbarHeight(){
    if(!quickToolbar)return;
    const verticalToolbar=getComputedStyle(quickToolbar).flexDirection==='column';
    const consoleOverlaysWorkspace=getComputedStyle(consoleDock).position==='absolute';
    if(!verticalToolbar||!consoleOverlaysWorkspace||!isOpen()){
      quickToolbar.style.removeProperty('--quick-toolbar-available-height');
      return;
    }
    const bounds=limits();
    const panelHeight=consoleDock.getBoundingClientRect().height||parseFloat(consoleDock.style.getPropertyValue('--console-resize-height'))||bounds.minimum;
    const rootStyle=getComputedStyle(document.documentElement);
    const bottomGap=parseFloat(rootStyle.getPropertyValue('--landscape-console-height'))||(bounds.shortLandscape?34:38);
    const available=Math.max(36,workspaceMain.clientHeight-panelHeight-bottomGap-4);
    quickToolbar.style.setProperty('--quick-toolbar-available-height',Math.round(available)+'px');
  }
  if(quickToolbar){
    const resizeObserver=new MutationObserver(syncQuickToolbarHeight);
    resizeObserver.observe(consoleDock,{attributes:true,attributeFilter:['class','style']});
    window.addEventListener('resize',syncQuickToolbarHeight,{passive:true});
    syncQuickToolbarHeight();
  }
  function toggleOpen(open){
    if(isOpen()!==open)toggle.click();
  }
  function announceSize(height){
    const bounds=limits(),closed=closedHeight(bounds),open=isOpen();
    handle.setAttribute('aria-valuemin',String(closed));
    handle.setAttribute('aria-valuemax',String(Math.round(bounds.maximum)));
    handle.setAttribute('aria-valuenow',String(Math.round(open?Math.max(closed,Math.min(bounds.maximum,height)):closed)));
    handle.setAttribute('aria-valuetext',open?Math.round(height)+' pixels tall':'Closed. Drag upward to open and downward to close.');
  }
  function setHeight(requested,allowCollapsedRange){
    const bounds=limits(),closed=closedHeight(bounds);
    const minimum=allowCollapsedRange?closed:bounds.minimum;
    const numeric=Number(requested);
    const finite=Number.isFinite(numeric)?numeric:bounds.minimum;
    const height=Math.round(Math.min(bounds.maximum,Math.max(minimum,finite)));
    consoleDock.style.setProperty('--console-resize-height',height+'px');
    if(height>=bounds.minimum)lastExpandedHeight=height;
    announceSize(height);
    return height;
  }
  function finishResize(){
    if(!active)return;
    const bounds=limits(),height=consoleDock.getBoundingClientRect().height;
    if(isOpen()&&height<bounds.minimum){
      /* Closing by drag shouldn't poison the remembered expanded height. */
      consoleDock.style.setProperty('--console-resize-height',Math.max(bounds.minimum,lastExpandedHeight)+'px');
      toggleOpen(false);
    }else if(isOpen()){
      setHeight(height,false);
    }else{
      consoleDock.style.setProperty('--console-resize-height',Math.max(bounds.minimum,lastExpandedHeight)+'px');
    }
    active=false;
    consoleDock.classList.remove('console-resizing');
    announceSize(consoleDock.getBoundingClientRect().height);
  }
  handle.addEventListener('pointerdown',function(event){
    if(event.button!==0&&event.pointerType!=='touch')return;
    const bounds=limits();
    active=true;
    startY=event.clientY;
    startHeight=consoleDock.getBoundingClientRect().height;
    lastExpandedHeight=isOpen()?Math.max(bounds.minimum,startHeight):Math.max(bounds.minimum,parseFloat(consoleDock.style.getPropertyValue('--console-resize-height'))||178);
    consoleDock.classList.add('console-resizing');
    try{handle.setPointerCapture(event.pointerId);}catch(_error){}
    event.preventDefault();
  });
  handle.addEventListener('pointermove',function(event){
    if(!active)return;
    const bounds=limits(),closed=closedHeight(bounds);
    const requested=startHeight-(event.clientY-startY);
    if(requested<=closed){
      /* Dragging down past the collapsed height closes the console. */
      consoleDock.style.setProperty('--console-resize-height',Math.max(bounds.minimum,lastExpandedHeight)+'px');
      toggleOpen(false);
      announceSize(closed);
      return;
    }
    /* The same grip expands upward and collapses downward, continuously. */
    const height=setHeight(requested,true);
    toggleOpen(true);
    if(height>=bounds.minimum)lastExpandedHeight=height;
    announceSize(height);
  });
  handle.addEventListener('pointerup',finishResize);
  handle.addEventListener('pointercancel',finishResize);
  handle.addEventListener('keydown',function(event){
    const bounds=limits(),closed=closedHeight(bounds),current=consoleDock.getBoundingClientRect().height;
    if(event.key==='ArrowUp'){
      event.preventDefault();
      if(!isOpen()){setHeight(bounds.minimum,false);toggleOpen(true);}
      else setHeight(current+24,false);
    }else if(event.key==='ArrowDown'){
      event.preventDefault();
      if(isOpen()&&current<=bounds.minimum+24){
        consoleDock.style.setProperty('--console-resize-height',Math.max(bounds.minimum,lastExpandedHeight)+'px');
        toggleOpen(false);
      }else if(isOpen())setHeight(current-24,false);
    }else if(event.key==='Home'){
      event.preventDefault();
      if(isOpen())setHeight(bounds.minimum,false);
      else announceSize(closed);
    }else if(event.key==='End'){
      event.preventDefault();
      setHeight(bounds.maximum,false);
      toggleOpen(true);
    }
  });
  window.addEventListener('resize',function(){
    const bounds=limits();
    if(!isOpen()){announceSize(closedHeight(bounds));return;}
    const saved=parseFloat(consoleDock.style.getPropertyValue('--console-resize-height'));
    if(Number.isFinite(saved))setHeight(saved,false);
    else announceSize(consoleDock.getBoundingClientRect().height);
  });
  const saved=parseFloat(consoleDock.style.getPropertyValue('--console-resize-height'));
  if(Number.isFinite(saved)&&saved>=limits().minimum)lastExpandedHeight=saved;
  announceSize(consoleDock.getBoundingClientRect().height);
}
function installCoordinatePairPaste(){
  ['prop_left','prop_top','prop_right','prop_bottom','prop_point_x','prop_point_y'].forEach(function(id){
    const field=$(id);if(!field)return;
    field.addEventListener('paste',function(event){
      const transfer=event.clipboardData||window.clipboardData;
      const text=transfer&&transfer.getData?transfer.getData('text'):'';
      const match=String(text||'').match(/^\s*(-?(?:\d+\.?\d*|\.\d+))\s*[,;\s]\s*(-?(?:\d+\.?\d*|\.\d+))\s*$/);
      if(!match)return;
      const a=Number(match[1]),b=Number(match[2]);if(!Number.isFinite(a)||!Number.isFinite(b))return;
      const target=$('prop_target')?$('prop_target').value:'NONE';
      let ids=[];
      if(['RL','LL','CW','ST','OBJ'].includes(target)){
        if(a<0||a>1||b<0||b>1){showToast('ROI coordinates must be between 0 and 1.');event.preventDefault();return;}
        if(['prop_left','prop_top'].includes(id))ids=['prop_left','prop_top'];
        else if(['prop_right','prop_bottom'].includes(id))ids=['prop_right','prop_bottom'];
        else return;
      }else if(target.startsWith('BEV_')&&['prop_point_x','prop_point_y'].includes(id)){
        if(a< -5||a>5||b< -5||b>5){showToast('BEV coordinates must be between -5 and 5.');event.preventDefault();return;}
        ids=['prop_point_x','prop_point_y'];
      }else return;
      event.preventDefault();
      $(ids[0]).value=a.toFixed(3);$(ids[1]).value=b.toFixed(3);
      const hint=$('prop_hint');if(hint)hint.textContent='Point pasted as U/X='+a.toFixed(3)+', V/Y='+b.toFixed(3)+'. Click Apply to save this ROI corner.';
      updateEditorStatus('Coordinate pair pasted into '+ids.join(' and ')+'. Click Apply to save.');
      showToast('Pasted coordinate pair into '+(ids[0]==='prop_left'?'ROI first corner':ids[0]==='prop_right'?'ROI second corner':'BEV point')+'. Click Apply.');
    });
  });
}

/* Measure the real editor-controls box. Viewport width is not a reliable
   proxy: the resizable Side Settings panel and layout mode change the space
   that the toolbar actually receives. */
function initializeEditorToolbarResponsive(){
  const toolbar=document.querySelector('.controls.editor-controls');
  const menu=$('editor_toolbar_overflow');
  const trigger=$('editor_toolbar_trigger');
  const popover=$('editor_toolbar_popover');
  if(!toolbar||!menu||!trigger||!popover)return;

  let lastLayout='';
  function measureLayout(){
    const width=toolbar.getBoundingClientRect().width;
    if(!Number.isFinite(width)||width<=0)return;
    const layout=width<=520?'overflow':width<=720?'compact':width<=980?'tight':'full';
    toolbar.dataset.toolbarLayout=layout;
    toolbar.dataset.toolbarWidth=String(Math.round(width));
    if(lastLayout&&lastLayout!==layout&&layout!=='overflow'&&menu.open)menu.open=false;
    lastLayout=layout;
    if(menu.open&&layout==='overflow')positionPopover();
  }
  function positionPopover(){
    if(!menu.open||toolbar.dataset.toolbarLayout!=='overflow')return;
    const triggerRect=trigger.getBoundingClientRect();
    const viewportWidth=Math.max(1,window.visualViewport?window.visualViewport.width:window.innerWidth);
    const viewportHeight=Math.max(1,window.visualViewport?window.visualViewport.height:window.innerHeight);
    const margin=10;
    const maxWidth=Math.max(120,Math.min(320,viewportWidth-margin*2));
    popover.style.setProperty('width',maxWidth+'px','important');
    popover.style.setProperty('max-width',maxWidth+'px','important');
    popover.style.setProperty('left',Math.max(margin,Math.min(triggerRect.left,viewportWidth-maxWidth-margin))+'px','important');
    popover.style.setProperty('right','auto','important');
    popover.style.setProperty('top',Math.max(margin,triggerRect.bottom+8)+'px','important');
    popover.style.setProperty('max-height',Math.max(150,Math.min(460,viewportHeight-triggerRect.bottom-20))+'px','important');
    const rect=popover.getBoundingClientRect();
    if(rect.bottom>viewportHeight-margin){
      const above=Math.max(margin,triggerRect.top-rect.height-8);
      if(above<triggerRect.top)popover.style.setProperty('top',above+'px','important');
    }
  }

  if(typeof ResizeObserver==='function'){
    const observer=new ResizeObserver(measureLayout);
    observer.observe(toolbar);
    toolbar.__editorToolbarResizeObserver=observer;
  }
  window.addEventListener('resize',measureLayout,{passive:true});
  if(window.visualViewport){
    window.visualViewport.addEventListener('resize',positionPopover,{passive:true});
    window.visualViewport.addEventListener('scroll',positionPopover,{passive:true});
  }
  window.addEventListener('scroll',positionPopover,true);
  menu.addEventListener('toggle',function(){
    trigger.setAttribute('aria-expanded',menu.open?'true':'false');
    if(menu.open)window.requestAnimationFrame(positionPopover);
    else{
      popover.style.removeProperty('left');
      popover.style.removeProperty('right');
      popover.style.removeProperty('top');
      popover.style.removeProperty('width');
      popover.style.removeProperty('max-width');
      popover.style.removeProperty('max-height');
    }
  });
  document.addEventListener('pointerdown',function(event){
    if(menu.open&&!menu.contains(event.target))menu.open=false;
  },true);
  popover.addEventListener('click',function(event){
    const action=event.target&&event.target.closest?event.target.closest('button,a'):null;
    if(action)window.requestAnimationFrame(function(){menu.open=false;});
  });
  popover.addEventListener('change',function(event){
    if(event.target&&event.target.matches&&event.target.matches('select,input[type="checkbox"]')){
      window.requestAnimationFrame(function(){menu.open=false;});
    }
  });
  document.addEventListener('keydown',function(event){
    if(event.key!=='Escape'||!menu.open)return;
    event.preventDefault();
    event.stopPropagation();
    menu.open=false;
    trigger.focus({preventScroll:true});
  },true);
  trigger.setAttribute('aria-expanded',menu.open?'true':'false');
  measureLayout();
}

