function setConfigDialogOpen(id,open){
  const modal=$(id);if(!modal)return;
  if(window.StreamUI&&window.StreamUI.dialog){
    window.StreamUI.dialog.setOpen(modal,open);
  }else{
    modal.classList.toggle('is-open',!!open);
    modal.setAttribute('aria-hidden',open?'false':'true');
  }
  if(open){
    if(typeof window.syncStreamSettingsDialogUrl==='function')window.syncStreamSettingsDialogUrl(id,true);
    modal.querySelectorAll('input,textarea,select').forEach(function(control){
      if(control.id==='pid_auto_update_kp'){control.disabled=true;return;}
      control.disabled=!STREAM_CONTROL_ALLOWED;
    });
    const apply=modal.querySelector('button[id$="_apply"]');if(apply)apply.disabled=!STREAM_CONTROL_ALLOWED;
  }else if(typeof window.syncStreamSettingsDialogUrl==='function'){
    window.syncStreamSettingsDialogUrl(id,false);
  }
}

