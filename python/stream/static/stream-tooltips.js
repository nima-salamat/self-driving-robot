(function(global){
  'use strict';

  const document=global.document;
  if(!document||document.__streamTooltipSystemInstalled)return;
  document.__streamTooltipSystemInstalled=true;

  const triggerSelector='[data-stream-tooltip]';
  const excludedTitleTags=new Set(['OPTION','OPTGROUP']);
  const TOOLTIP_SHOW_DELAY_MS=1500;
  let portal=null;
  let portalText=null;
  let activeTrigger=null;
  let pendingTrigger=null;
  let hoveredTrigger=null;
  let keyboardFocusedTrigger=null;
  let lastInputModality='keyboard';
  let showTimer=null;
  let hideTimer=null;
  let touchTimer=null;
  let touchTrigger=null;
  let previousDescribedBy=null;
  let draggingTrigger=null;
  let draggingPointerId=null;
  let positionFrame=null;
  let positionObserver=null;

  function cleanText(value){
    return String(value==null?'':value).replace(/\s+/g,' ').trim();
  }

  function elementFrom(node){
    if(!node)return null;
    if(node.nodeType===1)return node;
    return node.parentElement||null;
  }

  function setTooltipText(element,value,source){
    const text=cleanText(value);
    if(!text)return;
    element.dataset.streamTooltip=text;
    if(source)element.dataset.streamTooltipSource=source;
    if(!element.hasAttribute('aria-description')
      ||element.dataset.streamTooltipAriaManaged==='true'){
      element.setAttribute('aria-description',text);
      element.dataset.streamTooltipAriaManaged='true';
    }
    if(activeTrigger===element)refreshActiveTooltip();
  }

  function syncElement(element){
    if(!element||element.nodeType!==1||excludedTitleTags.has(element.tagName))return;

    const title=element.getAttribute('title');
    if(title!==null){
      const text=cleanText(title);
      if(text&&(!element.hasAttribute('data-stream-tooltip')
        ||element.dataset.streamTooltipSource==='title')){
        setTooltipText(element,text,'title');
      }
      element.removeAttribute('title');
    }

    if(element.matches('.safety-state-tooltip')){
      const status=cleanText(element.dataset.fullStatus);
      if(status)setTooltipText(element,status,'motion-status');
    }

    if(element.matches('.tool-button')){
      const localTip=element.querySelector('.tool-tip');
      if(localTip){
        const text=cleanText(localTip.textContent);
        if(text)setTooltipText(element,text,'toolbar');
      }
    }

    if(element.matches('.tool-tip')){
      const button=element.closest('.tool-button');
      if(button){
        const text=cleanText(element.textContent);
        if(text)setTooltipText(button,text,'toolbar');
      }
    }
  }

  function syncTree(root){
    if(!root)return;
    const element=elementFrom(root);
    if(element)syncElement(element);
    if(element&&element.querySelectorAll){
      element.querySelectorAll('[title],.safety-state-tooltip,.tool-button,.tool-tip').forEach(syncElement);
    }
  }

  function ensurePortal(){
    const root=document.documentElement;
    if(!root)return null;
    portal=document.getElementById('stream_global_tooltip');
    if(portal){
      if(portal.parentElement!==root)root.appendChild(portal);
      portalText=portal.querySelector('.stream-tooltip-text');
      if(!portalText){
        portalText=document.createElement('span');
        portalText.className='stream-tooltip-text';
        portal.appendChild(portalText);
      }
      return portal;
    }
    portal=document.createElement('div');
    portal.id='stream_global_tooltip';
    portal.className='stream-global-tooltip';
    portal.setAttribute('role','tooltip');
    portal.setAttribute('aria-hidden','true');
    portal.hidden=true;
    const mark=document.createElement('span');
    mark.className='stream-tooltip-mark';
    mark.setAttribute('aria-hidden','true');
    portalText=document.createElement('span');
    portalText.className='stream-tooltip-text';
    portal.appendChild(mark);
    portal.appendChild(portalText);
    document.documentElement.appendChild(portal);
    return portal;
  }

  function tooltipText(element){
    if(!element)return '';
    if(element.matches('.safety-state-tooltip')){
      return cleanText(element.dataset.streamTooltip||element.dataset.fullStatus);
    }
    if(element.matches('.tool-button')){
      const local=element.querySelector('.tool-tip');
      if(local&&cleanText(local.textContent))return cleanText(local.textContent);
    }
    return cleanText(element.dataset.streamTooltip);
  }

  function findTrigger(target){
    const element=elementFrom(target);
    if(!element||!element.closest)return null;
    const trigger=element.closest(triggerSelector);
    return trigger&&tooltipText(trigger)?trigger:null;
  }

  function rememberDescription(element){
    previousDescribedBy={
      had:element.hasAttribute('aria-describedby'),
      value:element.getAttribute('aria-describedby')
    };
    const tokens=(previousDescribedBy.value||'').split(/\s+/).filter(Boolean);
    if(!tokens.includes('stream_global_tooltip'))tokens.push('stream_global_tooltip');
    element.setAttribute('aria-describedby',tokens.join(' '));
  }

  function restoreDescription(element){
    if(!element||!previousDescribedBy)return;
    if(previousDescribedBy.had)element.setAttribute('aria-describedby',previousDescribedBy.value||'');
    else element.removeAttribute('aria-describedby');
    previousDescribedBy=null;
  }

  function positionPortal(element){
    if(!portal||!element||!element.isConnected)return;
    const target=element.getBoundingClientRect();
    const viewportWidth=Math.max(1,global.innerWidth||document.documentElement.clientWidth||1);
    const viewportHeight=Math.max(1,global.innerHeight||document.documentElement.clientHeight||1);
    const margin=10;
    const gap=9;

    portal.style.left='0px';
    portal.style.top='0px';
    portal.style.visibility='hidden';

    // offsetWidth/offsetHeight ignore the entrance transform. Measuring the
    // transformed rect here used to shift the final popup by a few pixels.
    const popupWidth=Math.max(1,portal.offsetWidth||portal.getBoundingClientRect().width);
    const popupHeight=Math.max(1,portal.offsetHeight||portal.getBoundingClientRect().height);
    const safeWidth=Math.max(1,viewportWidth-margin*2);
    const safeHeight=Math.max(1,viewportHeight-margin*2);
    const width=Math.min(popupWidth,safeWidth);
    const height=Math.min(popupHeight,safeHeight);

    const centerX=target.left+target.width/2;
    let left=centerX-width/2;
    left=Math.max(margin,Math.min(left,viewportWidth-width-margin));

    const aboveSpace=Math.max(0,target.top-margin-gap);
    const belowSpace=Math.max(0,viewportHeight-target.bottom-margin-gap);
    const placement=(aboveSpace>=height||aboveSpace>=belowSpace)?'top':'bottom';
    let top=placement==='top'?target.top-height-gap:target.bottom+gap;
    top=Math.max(margin,Math.min(top,viewportHeight-height-margin));

    const arrowX=Math.max(12,Math.min(width-12,centerX-left));
    portal.dataset.placement=placement;
    portal.style.setProperty('--stream-tooltip-arrow-x',Math.round(arrowX)+'px');
    portal.style.left=Math.round(left)+'px';
    portal.style.top=Math.round(top)+'px';
    portal.style.visibility='';
  }

  function schedulePosition(){
    if(!activeTrigger||!activeTrigger.isConnected||!portal||portal.hidden)return;
    if(positionFrame!==null)return;
    positionFrame=global.requestAnimationFrame(function(){
      positionFrame=null;
      if(activeTrigger&&activeTrigger.isConnected&&portal&&!portal.hidden){
        positionPortal(activeTrigger);
      }
    });
  }

  function observeActiveGeometry(){
    if(typeof global.ResizeObserver!=='function'||!activeTrigger)return;
    if(!positionObserver)positionObserver=new global.ResizeObserver(schedulePosition);
    positionObserver.disconnect();
    // Splitter drags resize the workspace/console ancestors, not necessarily
    // the tiny separator itself. Observe the full anchor chain while visible.
    let node=activeTrigger;
    while(node&&node.nodeType===1){
      positionObserver.observe(node);
      if(node===document.documentElement)break;
      node=node.parentElement;
    }
    // The vertical separator is a sibling of the settings pane. Its X position
    // changes when that pane is resized, even though the outer grid may not.
    if(activeTrigger.matches('.panel-resize-handle')){
      const settingsPane=document.querySelector('.right-panel');
      if(settingsPane)positionObserver.observe(settingsPane);
    }
  }

  function finishSplitterDrag(event,cancelled){
    if(!draggingTrigger||event.pointerId!==draggingPointerId)return;
    const trigger=draggingTrigger;
    draggingTrigger=null;
    draggingPointerId=null;
    if(!cancelled&&typeof document.elementFromPoint==='function'){
      hoveredTrigger=findTrigger(document.elementFromPoint(event.clientX,event.clientY));
    }else if(hoveredTrigger===trigger){
      hoveredTrigger=null;
    }
    if(activeTrigger===trigger){
      schedulePosition();
      if(hoveredTrigger!==trigger&&keyboardFocusedTrigger!==trigger)scheduleHide(90);
    }
  }

  function refreshActiveTooltip(){
    if(!activeTrigger||!activeTrigger.isConnected)return hideNow();
    const text=tooltipText(activeTrigger);
    if(!text)return hideNow();
    const popup=ensurePortal();
    if(!popup)return;
    portalText.textContent=text;
    popup.hidden=false;
    popup.setAttribute('aria-hidden','false');
    positionPortal(activeTrigger);
    popup.classList.add('is-visible');
  }

  function cancelPendingShow(){
    if(showTimer!==null){global.clearTimeout(showTimer);showTimer=null;}
    pendingTrigger=null;
  }

  function hideNow(){
    cancelPendingShow();
    if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
    if(touchTimer!==null){global.clearTimeout(touchTimer);touchTimer=null;}
    touchTrigger=null;
    draggingTrigger=null;
    draggingPointerId=null;
    if(positionFrame!==null){
      global.cancelAnimationFrame(positionFrame);
      positionFrame=null;
    }
    if(positionObserver)positionObserver.disconnect();
    if(activeTrigger)restoreDescription(activeTrigger);
    activeTrigger=null;
    if(portal){
      portal.classList.remove('is-visible');
      portal.setAttribute('aria-hidden','true');
      portal.hidden=true;
    }
  }

  function showNow(element){
    if(!element||!element.isConnected)return;
    const text=tooltipText(element);
    if(!text)return hideNow();
    cancelPendingShow();
    if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
    if(activeTrigger&&activeTrigger!==element)restoreDescription(activeTrigger);
    if(activeTrigger!==element){
      activeTrigger=element;
      rememberDescription(element);
    }
    observeActiveGeometry();
    refreshActiveTooltip();
  }

  function scheduleShow(element,delay){
    cancelPendingShow();
    if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
    pendingTrigger=element;
    showTimer=global.setTimeout(function(){
      showTimer=null;
      if(pendingTrigger!==element)return;
      pendingTrigger=null;
      if(hoveredTrigger===element||keyboardFocusedTrigger===element)showNow(element);
    },Math.max(0,delay||0));
  }

  function scheduleHide(delay,force){
    if(hideTimer!==null)global.clearTimeout(hideTimer);
    hideTimer=global.setTimeout(function(){
      hideTimer=null;
      if(force||(activeTrigger&&hoveredTrigger!==activeTrigger
        &&keyboardFocusedTrigger!==activeTrigger))hideNow();
    },Math.max(0,delay||0));
  }

  function onPointerOver(event){
    if(event.pointerType==='touch')return;
    if(draggingTrigger)return;
    const trigger=findTrigger(event.target);
    if(!trigger)return;
    if(findTrigger(event.relatedTarget)===trigger)return;
    lastInputModality='pointer';
    if(trigger===hoveredTrigger){
      if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
      return;
    }
    hoveredTrigger=trigger;
    if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
    if(activeTrigger&&activeTrigger!==trigger)hideNow();
    if(activeTrigger===trigger){
      refreshActiveTooltip();
      return;
    }
    if(pendingTrigger===trigger)return;
    scheduleShow(trigger,TOOLTIP_SHOW_DELAY_MS);
  }

  function onPointerOut(event){
    if(event.pointerType==='touch')return;
    const trigger=findTrigger(event.target);
    if(draggingTrigger===trigger)return;
    if(!trigger||findTrigger(event.relatedTarget)===trigger)return;
    if(trigger===hoveredTrigger)hoveredTrigger=null;
    // Cancel a not-yet-visible tooltip too. Otherwise the delayed show fires
    // after the pointer has already left the button.
    if(trigger===pendingTrigger)cancelPendingShow();
    if(trigger===activeTrigger&&keyboardFocusedTrigger!==trigger)scheduleHide(70);
  }

  function onFocusIn(event){
    const trigger=findTrigger(event.target);
    if(!trigger)return;
    if(lastInputModality==='keyboard'){
      keyboardFocusedTrigger=trigger;
      showNow(trigger);
    }
  }

  function onFocusOut(event){
    const trigger=findTrigger(event.target);
    if(!trigger||findTrigger(event.relatedTarget)===trigger)return;
    if(keyboardFocusedTrigger===trigger)keyboardFocusedTrigger=null;
    if(trigger===activeTrigger&&hoveredTrigger!==trigger)scheduleHide(0);
  }

  function onPointerDown(event){
    lastInputModality='pointer';
    const trigger=findTrigger(event.target);
    if(trigger&&keyboardFocusedTrigger===trigger)keyboardFocusedTrigger=null;
    if(trigger&&trigger.matches('.panel-resize-handle,.console-resize-handle')
      &&(event.button===0||event.pointerType==='touch')){
      // Pin the splitter trigger for the whole pointer-captured resize gesture.
      // Keep the normal 1.5s hover delay even when the drag starts immediately.
      // Once visible, its anchor is recalculated after every movement.
      const wasAlreadyVisible=activeTrigger===trigger&&portal&&!portal.hidden;
      draggingTrigger=trigger;
      draggingPointerId=event.pointerId;
      hoveredTrigger=trigger;
      if(wasAlreadyVisible)refreshActiveTooltip();
      else if(pendingTrigger!==trigger)scheduleShow(trigger,TOOLTIP_SHOW_DELAY_MS);
    }
    if(event.pointerType!=='touch'||!trigger)return;
    if(touchTimer!==null)global.clearTimeout(touchTimer);
    touchTrigger=trigger;
    touchTimer=global.setTimeout(function(){
      touchTimer=null;
      showNow(trigger);
    },520);
  }

  function onPointerMove(event){
    if(draggingTrigger&&event.pointerId===draggingPointerId
      &&activeTrigger===draggingTrigger)schedulePosition();
  }

  function onPointerUp(event){
    finishSplitterDrag(event,false);
    if(event.pointerType!=='touch')return;
    if(touchTimer!==null){global.clearTimeout(touchTimer);touchTimer=null;}
    if(touchTrigger&&activeTrigger===touchTrigger)scheduleHide(1250,true);
  }

  function onPointerCancel(event){
    if(event&&event.pointerType&&event.pointerType!=='touch'
      &&(!draggingTrigger||event.pointerId!==draggingPointerId))return;
    finishSplitterDrag(event,true);
    if(touchTimer!==null){global.clearTimeout(touchTimer);touchTimer=null;}
    if(touchTrigger&&activeTrigger===touchTrigger)scheduleHide(0,true);
    else touchTrigger=null;
  }

  function onViewportChange(){
    if(draggingTrigger)schedulePosition();
    else hideNow();
  }

  function onKeyDown(event){
    if(!['Shift','Control','Alt','Meta'].includes(event.key))lastInputModality='keyboard';
    if(event.key==='Escape'&&activeTrigger)hideNow();
  }

  function onMutations(records){
    let shouldRefresh=false;
    records.forEach(function(record){
      if(record.type==='attributes'){
        const target=record.target;
        if(record.attributeName==='title'||record.attributeName==='data-full-status'){
          syncElement(target);
          if(target===activeTrigger)shouldRefresh=true;
        }
      }else{
        const target=elementFrom(record.target);
        if(target){
          const local=target.matches('.tool-tip')?target:target.closest('.tool-button .tool-tip');
          if(local)syncElement(local);
          record.addedNodes.forEach(function(node){syncTree(node);});
        }
      }
    });
    if(shouldRefresh)refreshActiveTooltip();
  }

  syncTree(document.body);
  ensurePortal();
  const observer=new global.MutationObserver(onMutations);
  observer.observe(document.body,{
    subtree:true,childList:true,characterData:true,attributes:true,
    attributeFilter:['title','data-full-status']
  });

  document.addEventListener('pointerover',onPointerOver,true);
  document.addEventListener('pointerout',onPointerOut,true);
  document.addEventListener('pointerdown',onPointerDown,true);
  document.addEventListener('pointermove',onPointerMove,true);
  document.addEventListener('pointerup',onPointerUp,true);
  document.addEventListener('pointercancel',onPointerCancel,true);
  document.addEventListener('focusin',onFocusIn,true);
  document.addEventListener('focusout',onFocusOut,true);
  document.addEventListener('keydown',onKeyDown,true);
  global.addEventListener('resize',onViewportChange,{passive:true});
  global.addEventListener('scroll',onViewportChange,true);
  global.addEventListener('blur',hideNow);
  global.StreamTooltips={
    refresh:syncTree,
    hide:hideNow,
    show:function(reference){
      const element=typeof reference==='string'?document.querySelector(reference):reference;
      if(element)showNow(element);
    }
  };
})(window);
