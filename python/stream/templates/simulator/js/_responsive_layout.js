(function initializeResponsiveSimulatorLayout(){
  const toggle=document.getElementById('sim-settings-toggle');
  const panel=document.getElementById('sim-secondary-stack');
  const close=document.getElementById('sim-settings-close');
  const backdrop=document.getElementById('sim-settings-backdrop');
  if(!toggle||!panel||!close||!backdrop)return;
  const breakpoint=window.matchMedia('(max-width: 1020px)');
  let open=false;
  function focusableItems(){
    return Array.from(panel.querySelectorAll('a[href],button:not([disabled]),input:not([disabled]),select:not([disabled]),textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])'))
      .filter(function(element){return element.getClientRects().length>0&&element.getAttribute('aria-hidden')!=='true';});
  }
  function setOpen(value,focusAction){
    open=Boolean(value&&breakpoint.matches);
    document.body.classList.toggle('sim-settings-open',open);
    toggle.setAttribute('aria-expanded',String(open));
    toggle.setAttribute('aria-label',open?'Close simulator controls and settings':'Open simulator controls and settings');
    backdrop.hidden=!open;
    panel.setAttribute('aria-hidden',String(breakpoint.matches&&!open));
    if(breakpoint.matches){panel.setAttribute('role','dialog');panel.setAttribute('aria-modal',open?'true':'false');}
    else{panel.setAttribute('role','complementary');panel.removeAttribute('aria-modal');}
    if(focusAction&&focusAction.focus&&open)window.requestAnimationFrame(function(){close.focus({preventScroll:true});});
    else if(focusAction&&focusAction.restore)toggle.focus({preventScroll:true});
  }
  toggle.addEventListener('click',function(){setOpen(!open,{focus:!open});});
  close.addEventListener('click',function(){setOpen(false,{restore:true});});
  backdrop.addEventListener('click',function(){setOpen(false,{restore:true});});
  document.addEventListener('keydown',function(event){
    if(!breakpoint.matches||!open)return;
    if(event.key==='Escape'){event.preventDefault();setOpen(false,{restore:true});return;}
    if(event.key!=='Tab')return;
    const items=focusableItems();
    if(!items.length){event.preventDefault();return;}
    const first=items[0],last=items[items.length-1],active=document.activeElement;
    if(event.shiftKey&&(active===first||!panel.contains(active))){event.preventDefault();last.focus();}
    else if(!event.shiftKey&&(active===last||!panel.contains(active))){event.preventDefault();first.focus();}
  });
  const onBreakpointChange=function(){setOpen(false);};
  if(typeof breakpoint.addEventListener==='function')breakpoint.addEventListener('change',onBreakpointChange);
  else if(typeof breakpoint.addListener==='function')breakpoint.addListener(onBreakpointChange);
  setOpen(false);
})();