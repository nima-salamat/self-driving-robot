(function(global){
  'use strict';

  const document=global.document;
  if(!document||document.__streamTooltipSystemInstalled)return;
  document.__streamTooltipSystemInstalled=true;

  const triggerSelector='[data-stream-tooltip]';
  const excludedTitleTags=new Set(['OPTION','OPTGROUP']);
  let portal=null;
  let portalText=null;
  let activeTrigger=null;
  let showTimer=null;
  let hideTimer=null;
  let touchTimer=null;
  let lastPointerType='mouse';
  let previousDescribedBy=null;

  function cleanText(value){
    return String(value==null?'':value).replace(/\\s+/g,' ').trim();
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
    if(portal&&portal.isConnected)return portal;
    portal=document.getElementById('stream_global_tooltip');
    if(portal){
      portalText=portal.querySelector('.stream-tooltip-text');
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
    document.body.appendChild(portal);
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
    const tokens=(previousDescribedBy.value||'').split(/\\s+/).filter(Boolean);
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
    const viewportWidth=document.documentElement.clientWidth||global.innerWidth;
    const viewportHeight=document.documentElement.clientHeight||global.innerHeight;
    const margin=10;
    const gap=9;
    portal.style.left='0px';
    portal.style.top='0px';
    portal.style.visibility='hidden';
    const bounds=portal.getBoundingClientRect();
    const width=Math.min(bounds.width,viewportWidth-margin*2);
    const height=Math.min(bounds.height,viewportHeight-margin*2);
    let left=target.left+target.width/2-width/2;
    left=Math.max(margin,Math.min(left,viewportWidth-width-margin));
    let top=target.top-height-gap;
    let placement='top';
    if(top<margin){
      top=target.bottom+gap;
      placement='bottom';
    }
    if(top+height>viewportHeight-margin){
      top=Math.max(margin,target.top-height-gap);
      placement='top';
    }
    const arrowX=Math.max(14,Math.min(width-14,target.left+target.width/2-left));
    portal.dataset.placement=placement;
    portal.style.setProperty('--stream-tooltip-arrow-x',Math.round(arrowX)+'px');
    portal.style.left=Math.round(left)+'px';
    portal.style.top=Math.round(top)+'px';
    portal.style.visibility='';
  }

  function refreshActiveTooltip(){
    if(!activeTrigger||!activeTrigger.isConnected)return hideNow();
    const text=tooltipText(activeTrigger);
    if(!text)return hideNow();
    const popup=ensurePortal();
    portalText.textContent=text;
    popup.hidden=false;
    popup.setAttribute('aria-hidden','false');
    positionPortal(activeTrigger);
    popup.classList.add('is-visible');
  }

  function hideNow(){
    if(showTimer!==null){global.clearTimeout(showTimer);showTimer=null;}
    if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
    if(touchTimer!==null){global.clearTimeout(touchTimer);touchTimer=null;}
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
    if(activeTrigger&&activeTrigger!==element)restoreDescription(activeTrigger);
    if(activeTrigger!==element){
      activeTrigger=element;
      rememberDescription(element);
    }
    refreshActiveTooltip();
  }

  function scheduleShow(element,delay){
    if(showTimer!==null)global.clearTimeout(showTimer);
    if(hideTimer!==null){global.clearTimeout(hideTimer);hideTimer=null;}
    showTimer=global.setTimeout(function(){
      showTimer=null;
      showNow(element);
    },Math.max(0,delay||0));
  }

  function scheduleHide(delay){
    if(hideTimer!==null)global.clearTimeout(hideTimer);
    hideTimer=global.setTimeout(function(){
      hideTimer=null;
      if(document.activeElement!==activeTrigger)hideNow();
    },Math.max(0,delay||0));
  }

  function onPointerOver(event){
    if(event.pointerType==='touch')return;
    lastPointerType=event.pointerType||'mouse';
    const trigger=findTrigger(event.target);
    if(!trigger)return;
    if(trigger===activeTrigger&&portal&&!portal.hidden)return;
    scheduleShow(trigger,240);
  }

  function onPointerOut(event){
    const trigger=findTrigger(event.target);
    if(!trigger||trigger!==activeTrigger)return;
    if(findTrigger(event.relatedTarget)===trigger)return;
    if(document.activeElement!==trigger)scheduleHide(90);
  }

  function onFocusIn(event){
    const trigger=findTrigger(event.target);
    if(trigger)showNow(trigger);
  }

  function onFocusOut(event){
    const trigger=findTrigger(event.target);
    if(!trigger||trigger!==activeTrigger)return;
    if(findTrigger(event.relatedTarget)===trigger)return;
    scheduleHide(90);
  }

  function onPointerDown(event){
    if(event.pointerType!=='touch')return;
    lastPointerType='touch';
    const trigger=findTrigger(event.target);
    if(!trigger)return;
    if(touchTimer!==null)global.clearTimeout(touchTimer);
    touchTimer=global.setTimeout(function(){
      touchTimer=null;
      showNow(trigger);
    },520);
  }

  function onPointerUp(event){
    if(event.pointerType!=='touch')return;
    if(touchTimer!==null){global.clearTimeout(touchTimer);touchTimer=null;}
    if(activeTrigger&&activeTrigger===findTrigger(event.target)){
      scheduleHide(1250);
    }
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
  document.addEventListener('pointerup',onPointerUp,true);
  document.addEventListener('pointercancel',function(){
    if(touchTimer!==null){global.clearTimeout(touchTimer);touchTimer=null;}
  },true);
  document.addEventListener('focusin',onFocusIn,true);
  document.addEventListener('focusout',onFocusOut,true);
  document.addEventListener('keydown',function(event){
    if(event.key==='Escape'&&activeTrigger)hideNow();
  },true);
  global.addEventListener('resize',hideNow,{passive:true});
  global.addEventListener('scroll',hideNow,true);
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
