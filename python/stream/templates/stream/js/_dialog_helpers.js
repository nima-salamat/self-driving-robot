function setConfigDialogOpen(id,open){
  const modal=$(id);if(!modal)return;
  modal.classList.toggle('is-open',!!open);
  modal.setAttribute('aria-hidden',open?'false':'true');
  if(open){
    modal.querySelectorAll('input,textarea,select').forEach(function(control){
      if(control.id==='pid_auto_update_kp'){control.disabled=true;return;}
      control.disabled=!STREAM_CONTROL_ALLOWED;
    });
    const apply=modal.querySelector('button[id$="_apply"]');if(apply)apply.disabled=!STREAM_CONTROL_ALLOWED;
  }
}

