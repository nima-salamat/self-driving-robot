/* Unified Stream select controls.
   Keep the native <select> as the source of truth for application code and form
   semantics, while presenting a fully styled, touch-friendly popup listbox. */
(function installStreamSelectControls(global){
  'use strict';
  const document=global.document;
  if(!document||!global.HTMLSelectElement)return;

  const SELECTOR='select:not([multiple]):not([size])';
  const valueDescriptor=Object.getOwnPropertyDescriptor(global.HTMLSelectElement.prototype,'value');
  const indexDescriptor=Object.getOwnPropertyDescriptor(global.HTMLSelectElement.prototype,'selectedIndex');
  const states=new WeakMap();
  let activeState=null;
  let nextId=0;

  function nativeValue(select){
    return valueDescriptor&&valueDescriptor.get?valueDescriptor.get.call(select):select.value;
  }
  function nativeSetValue(select,value){
    if(valueDescriptor&&valueDescriptor.set)valueDescriptor.set.call(select,value);
    else select.value=value;
  }
  function nativeIndex(select){
    return indexDescriptor&&indexDescriptor.get?indexDescriptor.get.call(select):select.selectedIndex;
  }
  function nativeSetIndex(select,value){
    if(indexDescriptor&&indexDescriptor.set)indexDescriptor.set.call(select,value);
    else select.selectedIndex=value;
  }
  function optionText(option){
    return String(option.label||option.textContent||option.value||'').trim();
  }
  function getLabel(select){
    if(select.getAttribute('aria-label'))return select.getAttribute('aria-label').trim();
    const labels=select.labels?Array.from(select.labels):[];
    if(labels.length){
      const clone=labels[0].cloneNode(true);
      clone.querySelectorAll('.stream-select-shell,select').forEach(node=>node.remove());
      const text=clone.textContent.replace(/\s+/g,' ').trim();
      if(text)return text;
    }
    return String(select.name||select.id||'Choose an option').replace(/[_-]+/g,' ').trim();
  }
  function setIfPresent(target,name,value){
    if(value!==null&&value!==undefined&&String(value).trim())target.setAttribute(name,String(value));
    else target.removeAttribute(name);
  }
  function makeArrow(){
    const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
    svg.setAttribute('viewBox','0 0 24 24');
    svg.setAttribute('class','stream-select-arrow');
    svg.setAttribute('aria-hidden','true');
    const path=document.createElementNS('http://www.w3.org/2000/svg','path');
    path.setAttribute('d','m6 9 6 6 6-6');
    svg.appendChild(path);
    return svg;
  }
  function enabledOptionButtons(state){
    return Array.from(state.list.querySelectorAll('.stream-select-option:not(:disabled)'));
  }
  function updateSelectedOptions(state){
    if(!state.popup)return;
    const selected=nativeIndex(state.select);
    state.popup.querySelectorAll('.stream-select-option').forEach(button=>{
      const active=Number(button.dataset.optionIndex)===selected;
      button.classList.toggle('is-selected',active);
      button.setAttribute('aria-selected',String(active));
    });
  }
  function syncTrigger(state){
    const select=state.select;
    const selected=select.options&&select.selectedIndex>=0?select.options[select.selectedIndex]:null;
    state.value.textContent=selected?optionText(selected):'Choose an option';
    state.button.disabled=!!select.disabled;
    state.shell.hidden=!!select.hidden;
    state.shell.classList.toggle('is-disabled',!!select.disabled);
    state.shell.classList.toggle('is-required',!!select.required);
    state.button.setAttribute('aria-expanded',String(!!(activeState===state&&state.popup)));
    state.button.setAttribute('aria-disabled',String(!!select.disabled));
    state.button.setAttribute('aria-required',String(!!select.required));
    const selectedOption=select.options&&select.selectedIndex>=0?select.options[select.selectedIndex]:null;
    state.button.setAttribute('aria-valuetext',selectedOption?optionText(selectedOption):'Choose an option');
    setIfPresent(state.button,'title',select.title||null);
    const label=getLabel(select);
    state.button.setAttribute('aria-label',label+': '+(selected?optionText(selected):'Choose an option'));
    if(state.popup)setIfPresent(state.popup,'aria-label',label+' options');
    if((select.disabled||select.hidden)&&activeState===state)closePopup(false);
    updateSelectedOptions(state);
  }
  function optionGroups(select){
    const result=[];
    Array.from(select.children).forEach(child=>{
      if(child.tagName==='OPTGROUP'){
        result.push({
          label:child.label||'',
          disabled:child.disabled,
          options:Array.from(child.children).filter(node=>node.tagName==='OPTION')
        });
      }else if(child.tagName==='OPTION'){
        result.push({label:'',disabled:false,options:[child]});
      }
    });
    return result;
  }
  function addPopupHeader(popup,state,total){
    const header=document.createElement('div');
    header.className='stream-select-popup-header';
    const copy=document.createElement('div');
    copy.className='stream-select-popup-heading';
    const eyebrow=document.createElement('small');
    eyebrow.textContent='SELECT OPTION';
    const title=document.createElement('strong');
    title.textContent=getLabel(state.select);
    copy.append(eyebrow,title);
    const count=document.createElement('span');
    count.className='stream-select-popup-count';
    count.textContent=String(total);
    header.append(copy,count);
    popup.appendChild(header);
    state.count=count;
  }
  function appendOption(state,option,index,groupDisabled,filter){
    const label=optionText(option);
    const groupLabel=option.parentElement&&option.parentElement.tagName==='OPTGROUP'
      ?option.parentElement.label:'';
    if(filter&&!label.toLocaleLowerCase().includes(filter)&&!String(groupLabel||'').toLocaleLowerCase().includes(filter))return false;
    const button=document.createElement('button');
    button.type='button';
    button.className='stream-select-option';
    button.setAttribute('role','option');
    button.setAttribute('aria-selected',String(index===nativeIndex(state.select)));
    button.dataset.optionIndex=String(index);
    button.id=state.id+'-option-'+index;
    button.disabled=!!(option.disabled||groupDisabled);
    if(option.title)button.title=option.title;
    const text=document.createElement('span');
    text.className='stream-select-option-label';
    text.textContent=label||'—';
    const check=document.createElement('span');
    check.className='stream-select-option-check';
    check.setAttribute('aria-hidden','true');
    check.textContent='✓';
    button.append(text,check);
    button.addEventListener('click',()=>chooseOption(state,index));
    state.list.appendChild(button);
    return true;
  }
  function renderOptions(state,filterValue){
    const filter=String(filterValue||'').trim().toLocaleLowerCase();
    state.list.replaceChildren();
    const groups=optionGroups(state.select);
    let shown=0;
    groups.forEach(group=>{
      const matching=group.options.filter(option=>{
        if(!filter)return true;
        return optionText(option).toLocaleLowerCase().includes(filter)
          ||String(group.label||'').toLocaleLowerCase().includes(filter);
      });
      if(!matching.length)return;
      if(group.label){
        const heading=document.createElement('div');
        heading.className='stream-select-optgroup';
        heading.setAttribute('role','presentation');
        heading.textContent=group.label;
        state.list.appendChild(heading);
      }
      group.options.forEach(option=>{
        const index=Array.prototype.indexOf.call(state.select.options,option);
        if(appendOption(state,option,index,group.disabled,filter))shown+=1;
      });
    });
    state.count.textContent=filter?shown+'/'+state.select.options.length:String(state.select.options.length);
    if(!shown){
      const empty=document.createElement('div');
      empty.className='stream-select-empty';
      empty.textContent=filter?'No matching options':'No options available';
      state.list.appendChild(empty);
    }
    updateSelectedOptions(state);
  }
  function positionPopup(state){
    if(!state.popup||!state.button.isConnected)return;
    const rect=state.button.getBoundingClientRect();
    const vv=global.visualViewport;
    const viewportWidth=Math.max(240,Math.round(vv?vv.width:document.documentElement.clientWidth||global.innerWidth));
    const viewportHeight=Math.max(160,Math.round(vv?vv.height:global.innerHeight));
    const offsetLeft=vv?vv.offsetLeft:0;
    const offsetTop=vv?vv.offsetTop:0;
    const margin=10;
    const width=Math.min(Math.max(rect.width,250),viewportWidth-margin*2);
    const left=offsetLeft+Math.max(margin,Math.min(rect.left-offsetLeft,viewportWidth-width-margin));
    const availableBelow=Math.max(0,offsetTop+viewportHeight-rect.bottom-margin-7);
    const availableAbove=Math.max(0,rect.top-offsetTop-margin-7);
    const preferred=Math.min(380,Math.max(150,viewportHeight*.62));
    const placeAbove=availableBelow<Math.min(preferred,210)&&availableAbove>availableBelow;
    const available=placeAbove?availableAbove:availableBelow;
    const maxHeight=Math.max(120,Math.min(preferred,available||preferred));
    const top=placeAbove
      ?Math.max(offsetTop+margin,rect.top-maxHeight-7)
      :rect.bottom+7;
    state.popup.style.left=Math.round(left)+'px';
    state.popup.style.top=Math.round(top)+'px';
    state.popup.style.width=Math.round(width)+'px';
    state.popup.style.maxHeight=Math.round(maxHeight)+'px';
  }
  function focusInitialOption(state,preferLast){
    const buttons=enabledOptionButtons(state);
    if(!buttons.length)return;
    let target=buttons.find(button=>Number(button.dataset.optionIndex)===nativeIndex(state.select));
    if(!target)target=preferLast?buttons[buttons.length-1]:buttons[0];
    target.focus({preventScroll:true});
    target.scrollIntoView({block:'nearest'});
  }
  function buildPopup(state){
    const popup=document.createElement('div');
    popup.className='stream-select-popup';
    popup.id=state.id+'-popup';
    addPopupHeader(popup,state,state.select.options.length);
    const optionCount=state.select.options.length;
    if(optionCount>7){
      const searchWrap=document.createElement('label');
      searchWrap.className='stream-select-search';
      const search=document.createElement('input');
      search.type='search';
      search.autocomplete='off';
      search.spellcheck=false;
      search.placeholder='Filter options…';
      search.setAttribute('aria-label','Filter '+getLabel(state.select)+' options');
      searchWrap.appendChild(search);
      popup.appendChild(searchWrap);
      state.search=search;
      search.addEventListener('input',()=>renderOptions(state,search.value));
      search.addEventListener('keydown',event=>{
        if(event.key==='ArrowDown'){
          event.preventDefault();
          focusInitialOption(state,false);
        }else if(event.key==='ArrowUp'){
          event.preventDefault();
          focusInitialOption(state,true);
        }else if(event.key==='Escape'){
          event.preventDefault();
          closePopup(true);
        }else if(event.key==='Enter'){
          const buttons=enabledOptionButtons(state);
          if(buttons.length===1){event.preventDefault();buttons[0].click();}
        }
      });
    }else{
      state.search=null;
    }
    const list=document.createElement('div');
    list.className='stream-select-options';
    list.id=state.id+'-listbox';
    list.setAttribute('role','listbox');
    list.setAttribute('aria-label',getLabel(state.select)+' options');
    popup.appendChild(list);
    state.list=list;
    renderOptions(state,state.search?state.search.value:'');
    popup.addEventListener('keydown',event=>handlePopupKeydown(state,event));
    return popup;
  }
  function openPopup(state,preferLast){
    if(!state||state.select.disabled||state.select.hidden)return;
    if(activeState&&activeState!==state)closePopup(false);
    if(state.popup){positionPopup(state);focusInitialOption(state,preferLast);return;}
    state.popup=buildPopup(state);
    document.body.appendChild(state.popup);
    activeState=state;
    state.button.setAttribute('aria-expanded','true');
    state.button.classList.add('is-open');
    positionPopup(state);
    if(state.search){
      state.search.focus({preventScroll:true});
      const selected=state.list.querySelector('.stream-select-option.is-selected');
      if(selected)selected.scrollIntoView({block:'nearest'});
    }else{
      focusInitialOption(state,preferLast);
    }
  }
  function closePopup(restoreFocus){
    const state=activeState;
    if(!state)return;
    if(state.popup)state.popup.remove();
    state.popup=null;
    state.list=null;
    state.search=null;
    state.count=null;
    state.button.setAttribute('aria-expanded','false');
    state.button.classList.remove('is-open');
    activeState=null;
    if(restoreFocus&&state.button.isConnected&&!state.button.disabled)state.button.focus({preventScroll:true});
  }
  function chooseOption(state,index){
    const option=state.select.options[index];
    if(!option||option.disabled||state.select.disabled)return;
    const changed=nativeIndex(state.select)!==index;
    nativeSetIndex(state.select,index);
    syncTrigger(state);
    if(changed){
      state.select.dispatchEvent(new global.Event('input',{bubbles:true}));
      state.select.dispatchEvent(new global.Event('change',{bubbles:true}));
    }
    closePopup(true);
  }
  function handlePopupKeydown(state,event){
    if(event.key==='Escape'){
      event.preventDefault();
      event.stopPropagation();
      closePopup(true);
      return;
    }
    if(event.key==='Tab'){
      closePopup(true);
      return;
    }
    if(event.target===state.search)return;
    const buttons=enabledOptionButtons(state);
    if(!buttons.length)return;
    const current=buttons.indexOf(document.activeElement);
    let next=current;
    if(event.key==='ArrowDown')next=(current+1+buttons.length)%buttons.length;
    else if(event.key==='ArrowUp')next=(current-1+buttons.length)%buttons.length;
    else if(event.key==='Home')next=0;
    else if(event.key==='End')next=buttons.length-1;
    else if(event.key==='Enter'||event.key===' '){
      const item=document.activeElement;
      if(item&&item.matches('.stream-select-option')){event.preventDefault();item.click();}
      return;
    }else return;
    event.preventDefault();
    buttons[next].focus();
    buttons[next].scrollIntoView({block:'nearest'});
  }
  function syncOptions(state){
    if(state.popup&&state.list){
      const searchValue=state.search?state.search.value:'';
      renderOptions(state,searchValue);
      positionPopup(state);
    }
    syncTrigger(state);
  }
  function measureShell(select,shell){
    const style=global.getComputedStyle(select);
    const inlineWidth=select.style.width;
    const computedWidth=parseFloat(style.width);
    const parentWidth=select.parentElement?select.parentElement.clientWidth:0;
    if(inlineWidth){
      shell.style.width=inlineWidth;
    }else if(select.closest('.robot-settings-field')){
      // File > Settings is hidden when this script first enhances its selects.
      // Its layout width is therefore unavailable here; bind the generated
      // trigger to the field width instead of freezing an intrinsic text width.
      shell.style.width='100%';
    }else if(parentWidth>0&&Number.isFinite(computedWidth)&&Math.abs(parentWidth-computedWidth)<3){
      shell.style.width='100%';
    }else if(style.flexGrow!=='0'||style.flexBasis!=='auto'){
      shell.style.width='auto';
    }else if(Number.isFinite(computedWidth)&&computedWidth>0){
      shell.style.width=Math.round(computedWidth)+'px';
    }
    const flex=select.style.flex||style.flex;
    if(flex&&flex!=='0 1 auto')shell.style.flex=flex;
    const minWidth=select.style.minWidth||style.minWidth;
    if(minWidth&&minWidth!=='auto')shell.style.minWidth=minWidth;
    const maxWidth=select.style.maxWidth||style.maxWidth;
    if(maxWidth&&maxWidth!=='none')shell.style.maxWidth=maxWidth;
    const height=select.style.height||style.height;
    if(height&&height!=='auto')shell.style.setProperty('--stream-select-height',height);
    const minHeight=select.style.minHeight||style.minHeight;
    if(minHeight&&minHeight!=='auto')shell.style.setProperty('--stream-select-min-height',minHeight);
  }
  function enhance(select){
    if(!(select instanceof global.HTMLSelectElement)||select.multiple||select.size>1||select.dataset.streamSelectEnhanced==='true')return;
    if(select.closest('.stream-select-shell'))return;
    const parent=select.parentNode;
    if(!parent)return;
    const style=global.getComputedStyle(select);
    const shell=document.createElement('span');
    shell.className='stream-select-shell';
    measureShell(select,shell);

    const button=document.createElement('button');
    button.type='button';
    button.className='stream-select-trigger';
    button.setAttribute('role','combobox');
    button.setAttribute('aria-haspopup','listbox');
    button.setAttribute('aria-controls','stream-select-'+nextId+'-listbox');
    button.setAttribute('aria-expanded','false');
    button.setAttribute('aria-autocomplete','none');
    button.id='stream-select-trigger-'+(++nextId);
    const value=document.createElement('span');
    value.className='stream-select-value';
    const arrow=makeArrow();
    button.append(value,arrow);

    const state={id:'stream-select-'+nextId,select,shell,button,value,popup:null,list:null,search:null,count:null,observer:null};
    states.set(select,state);
    select.dataset.streamSelectEnhanced='true';
    select.classList.add('stream-select-native');
    select.setAttribute('aria-hidden','true');
    select.tabIndex=-1;
    Object.defineProperty(select,'__streamSelectSync',{configurable:true,value:()=>syncOptions(state)});
    if(valueDescriptor){
      Object.defineProperty(select,'value',{
        configurable:true,
        enumerable:true,
        get(){return nativeValue(this);},
        set(next){nativeSetValue(this,next);syncOptions(state);}
      });
    }
    if(indexDescriptor){
      Object.defineProperty(select,'selectedIndex',{
        configurable:true,
        enumerable:true,
        get(){return nativeIndex(this);},
        set(next){nativeSetIndex(this,next);syncOptions(state);}
      });
    }
    Object.defineProperty(select,'focus',{configurable:true,value:options=>{
      button.focus(options);
    }});
    Object.defineProperty(select,'click',{configurable:true,value:()=>{
      button.click();
    }});
    select.addEventListener('change',()=>syncTrigger(state));
    select.addEventListener('input',()=>syncTrigger(state));
    button.addEventListener('click',()=>{
      if(activeState===state)closePopup(false);
      else openPopup(state,false);
    });
    button.addEventListener('keydown',event=>{
      if(event.key==='ArrowDown'||event.key==='Enter'||event.key===' '){
        event.preventDefault();
        openPopup(state,false);
      }else if(event.key==='ArrowUp'){
        event.preventDefault();
        openPopup(state,true);
      }else if(event.key==='Escape'&&activeState===state){
        event.preventDefault();
        closePopup(true);
      }
    });
    const labels=select.labels?Array.from(select.labels):[];
    labels.forEach(label=>{
      label.addEventListener('click',event=>{
        if(event.target.closest&&event.target.closest('.stream-select-trigger'))return;
        event.preventDefault();
        button.focus({preventScroll:true});
      });
      if(!label.id)label.id='stream-select-label-'+nextId;
    });
    const externalLabels=labels.filter(label=>!label.contains(select));
    const labelledBy=select.getAttribute('aria-labelledby')
      ||(externalLabels.length?externalLabels.map(label=>label.id).join(' '):'');
    if(labelledBy)button.setAttribute('aria-labelledby',labelledBy);
    setIfPresent(button,'aria-describedby',select.getAttribute('aria-describedby'));
    parent.insertBefore(shell,select);
    shell.append(select,button);
    syncTrigger(state);

    if(select.form&&!select.form.__streamSelectResetBound){
      Object.defineProperty(select.form,'__streamSelectResetBound',{configurable:true,value:true});
      select.form.addEventListener('reset',()=>global.setTimeout(()=>{
        document.querySelectorAll('select[data-stream-select-enhanced="true"]').forEach(item=>{
          const itemState=states.get(item);if(itemState)syncOptions(itemState);
        });
      },0));
    }
    const observer=new global.MutationObserver(()=>syncOptions(state));
    observer.observe(select,{
      attributes:true,childList:true,subtree:true,characterData:true,
      attributeFilter:['disabled','required','hidden','selected','label','value','title','multiple','size']
    });
    state.observer=observer;
    return state;
  }
  function scan(root){
    if(!root)return;
    if(root.nodeType===1&&root.matches&&root.matches(SELECTOR))enhance(root);
    if(root.querySelectorAll)root.querySelectorAll(SELECTOR).forEach(enhance);
  }

  document.addEventListener('pointerdown',event=>{
    if(!activeState)return;
    if(activeState.shell.contains(event.target))return;
    if(activeState.popup&&activeState.popup.contains(event.target))return;
    closePopup(false);
  },true);
  global.addEventListener('resize',()=>{if(activeState)positionPopup(activeState);},{passive:true});
  global.addEventListener('orientationchange',()=>{if(activeState)positionPopup(activeState);},{passive:true});
  global.addEventListener('scroll',()=>{if(activeState)positionPopup(activeState);},true);
  if(global.visualViewport){
    global.visualViewport.addEventListener('resize',()=>{if(activeState)positionPopup(activeState);},{passive:true});
    global.visualViewport.addEventListener('scroll',()=>{if(activeState)positionPopup(activeState);},{passive:true});
  }
  scan(document);
  const observer=new global.MutationObserver(records=>{
    records.forEach(record=>record.addedNodes.forEach(node=>{
      if(node.nodeType===1)scan(node);
    }));
  });
  observer.observe(document.documentElement,{childList:true,subtree:true});
})(window);
