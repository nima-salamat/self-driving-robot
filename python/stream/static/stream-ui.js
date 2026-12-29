(function(global){
  'use strict';
  const document=global.document;
  const stack=[];
  let toastTimer=null;
  let activeConfirmFinish=null;
  const focusableSelector='button:not([disabled]),a[href],input:not([disabled]),select:not([disabled]),textarea:not([disabled]),[tabindex]:not([tabindex="-1"])';
  function elementFrom(reference){if(typeof reference==='string')return document.getElementById(reference);return reference&&reference.nodeType===1?reference:null;}
  function topDialog(){while(stack.length&&!stack[stack.length-1].classList.contains('is-open'))stack.pop();return stack.length?stack[stack.length-1]:null;}
  function updateScrollLock(){
    const managed=stack.some(item=>item.classList.contains('is-open'));
    const settingsCenter=document.querySelector('#stream_settings_center.is-open');
    document.body.classList.toggle('stream-dialog-open',managed||!!settingsCenter);
  }
  function focusElement(element){if(!element||typeof element.focus!=='function')return;try{element.focus({preventScroll:true});}catch(_error){element.focus();}}
  function focusables(dialog){return Array.from(dialog.querySelectorAll(focusableSelector)).filter(item=>!item.hidden&&item.getAttribute('aria-hidden')!=='true'&&item.getClientRects().length>0);}
  function setOpen(reference,open,options){
    const dialog=elementFrom(reference);if(!dialog)return false;
    options=options||{};
    const shouldOpen=!!open,currentlyOpen=dialog.classList.contains('is-open');
    if(shouldOpen===currentlyOpen)return true;
    if(shouldOpen){
      dialog.__streamPreviousFocus=document.activeElement;
      const previousIndex=stack.indexOf(dialog);if(previousIndex>=0)stack.splice(previousIndex,1);
      stack.push(dialog);dialog.classList.add('is-open');dialog.setAttribute('aria-hidden','false');
      dialog.style.zIndex=String(100000+(stack.length-1)*2);updateScrollLock();
      const explicit=typeof options.initialFocus==='string'?dialog.querySelector(options.initialFocus):options.initialFocus;
      const target=explicit||dialog.querySelector('[autofocus]')||focusables(dialog)[0]||dialog.querySelector('[role="dialog"]');
      if(target&&target===dialog.querySelector('[role="dialog"]')&&!target.hasAttribute('tabindex'))target.setAttribute('tabindex','-1');
      const schedule=typeof global.requestAnimationFrame==='function'?global.requestAnimationFrame.bind(global):fn=>global.setTimeout(fn,0);
      schedule(()=>{if(dialog.classList.contains('is-open'))focusElement(target);});
      dialog.dispatchEvent(new global.CustomEvent('stream:dialog-open'));
      return true;
    }
    const index=stack.indexOf(dialog);if(index>=0)stack.splice(index,1);
    dialog.classList.remove('is-open');dialog.setAttribute('aria-hidden','true');dialog.style.zIndex='';
    updateScrollLock();dialog.dispatchEvent(new global.CustomEvent('stream:dialog-close'));
    if(options.restoreFocus!==false){
      const previous=dialog.__streamPreviousFocus;
      if(previous&&previous.isConnected&&!dialog.contains(previous))focusElement(previous);
      dialog.__streamPreviousFocus=null;
    }
    return true;
  }
  function open(reference,options){return setOpen(reference,true,options);}
  function close(reference,options){return setOpen(reference,false,options);}
  function closeTop(){const dialog=topDialog();return dialog?close(dialog):false;}
  document.addEventListener('keydown',function(event){
    const dialog=topDialog();if(!dialog)return;
    if(event.key==='Escape'){
      if(dialog.dataset.escapeClose==='false')return;
      event.preventDefault();event.stopImmediatePropagation();close(dialog);return;
    }
    if(event.key!=='Tab')return;
    const items=focusables(dialog);
    if(!items.length){const target=dialog.querySelector('[role="dialog"]');if(target){event.preventDefault();focusElement(target);}return;}
    const first=items[0],last=items[items.length-1];
    if(event.shiftKey&&(document.activeElement===first||!dialog.contains(document.activeElement))){event.preventDefault();focusElement(last);}
    else if(!event.shiftKey&&(document.activeElement===last||!dialog.contains(document.activeElement))){event.preventDefault();focusElement(first);}
  },true);
  document.addEventListener('click',function(event){
    const dialog=topDialog();if(dialog&&event.target===dialog&&dialog.dataset.backdropClose!=='false')close(dialog);
  },true);
  function toast(message,options){
    options=options||{};const host=document.getElementById('toast');if(!host)return false;
    const value=String(message==null?'':message);
    const tone=['success','warning','error'].includes(options.tone)?options.tone:'info';
    const iconName=tone==='success'?'check':tone==='warning'?'alert':tone==='error'?'alert':'activity';
    if(toastTimer!==null)global.clearTimeout(toastTimer);
    host.replaceChildren();
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('class','ui-icon toast-icon');svg.setAttribute('aria-hidden','true');
    const use=document.createElementNS('http://www.w3.org/2000/svg','use');use.setAttribute('href','#stream-icon-'+iconName);svg.appendChild(use);
    const label=document.createElement('span');label.className='toast-message';label.textContent=value;
    host.appendChild(svg);host.appendChild(label);host.dataset.tone=tone;host.dataset.visible='true';
    host.setAttribute('aria-hidden','false');host.style.display='flex';
    const duration=Number.isFinite(Number(options.duration))?Math.max(800,Number(options.duration)):2500;
    toastTimer=global.setTimeout(function(){host.dataset.visible='false';host.setAttribute('aria-hidden','true');host.style.display='none';toastTimer=null;},duration);
    return true;
  }
  function confirm(options){
    options=options||{};
    const modal=document.getElementById('stream_confirm_dialog');
    if(!modal)return Promise.resolve(global.confirm(String(options.message||'Are you sure?')));
    if(activeConfirmFinish)activeConfirmFinish(false);
    return new Promise(function(resolve){
      const title=document.getElementById('stream_confirm_title'),message=document.getElementById('stream_confirm_message');
      const iconHost=document.getElementById('stream_confirm_icon'),accept=document.getElementById('stream_confirm_accept');
      const cancel=document.getElementById('stream_confirm_cancel');let settled=false;
      function finish(result){
        if(settled)return;settled=true;if(activeConfirmFinish===finish)activeConfirmFinish=null;
        accept.onclick=null;cancel.onclick=null;if(modal.classList.contains('is-open'))close(modal);resolve(!!result);
      }
      function closed(){if(settled)return;settled=true;if(activeConfirmFinish===finish)activeConfirmFinish=null;resolve(false);}
      const compactWatch=typeof global.matchMedia==='function'
        &&global.matchMedia('(max-width: 480px) and (max-height: 560px)').matches;
      modal.dataset.compactWatch=compactWatch?'true':'false';
      title.textContent=String((compactWatch&&options.watchTitle)||options.title||'Confirm action');
      message.textContent=String((compactWatch&&options.watchMessage)||options.message||'Are you sure you want to continue?');
      const acceptLabel=String(options.confirmLabel||'Continue');
      const cancelLabel=String(options.cancelLabel||'Cancel');
      const acceptLabelNode=accept.querySelector('.stream-confirm-action-label');
      const cancelLabelNode=cancel.querySelector('.stream-confirm-action-label');
      if(acceptLabelNode)acceptLabelNode.textContent=acceptLabel;else accept.textContent=acceptLabel;
      if(cancelLabelNode)cancelLabelNode.textContent=cancelLabel;else cancel.textContent=cancelLabel;
      [accept,cancel].forEach(function(button,labelIndex){
        const label=labelIndex===0?acceptLabel:cancelLabel;
        button.setAttribute('aria-label',label);
        button.title=label;
      });
      const tone=['warning','danger'].includes(options.tone)?options.tone:'info';
      modal.dataset.tone=tone;accept.classList.toggle('stream-confirm-danger',tone==='danger');
      iconHost.replaceChildren();
      const icon=document.createElementNS('http://www.w3.org/2000/svg','svg');icon.setAttribute('class','ui-icon');icon.setAttribute('aria-hidden','true');
      const use=document.createElementNS('http://www.w3.org/2000/svg','use');use.setAttribute('href','#stream-icon-'+(tone==='info'?'help':'alert'));
      icon.appendChild(use);iconHost.appendChild(icon);
      modal.addEventListener('stream:dialog-close',closed,{once:true});
      accept.onclick=()=>finish(true);cancel.onclick=()=>finish(false);
      activeConfirmFinish=finish;open(modal,{initialFocus:accept});
    });
  }
  global.StreamUI={dialog:{open,close,setOpen,closeTop,getTop:topDialog},toast,confirm};
})(window);
